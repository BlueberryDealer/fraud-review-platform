"""Exercise the native queue CLI with synthetic data and a real categorical model."""

from contextlib import closing
import copy
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
import xgboost as xgb

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analytics"))
sys.path.insert(0, str(ROOT / "src"))
import build_native_validation_queue as queue
import fraud_scoring as shared
import fraud_scoring_native as native
from dummy_baseline import load_verified_labels
from split_data import atomic_json, sha256_file
from train_logistic import evaluate_scores


class NativeQueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.fixture = Path(cls.temporary.name)
        raw = cls.fixture / "raw"
        raw.mkdir()
        transactions, identities = [], []
        for i in range(240):
            transactions.append({
                "TransactionID": f"{i:05d}", "TransactionDT": i * 10,
                "TransactionAmt": 10 + i % 17, "isFraud": int(i % 3 == 0),
                "code": None if i % 11 == 0 else ("001" if i % 3 == 0 else "1"),
            })
            if i % 4:
                identities.append({"TransactionID": f"{i:05d}",
                                   "DeviceType": "mobile" if i % 2 else "desktop"})
        # Only later validation codes are unseen; no vocabulary is fitted on them.
        transactions[170]["code"] = "validation-only"
        for i in range(204, 240):
            transactions[i]["code"] = "test-only"
        pd.DataFrame(transactions).to_csv(raw / "train_transaction.csv", index=False)
        pd.DataFrame(identities).to_csv(raw / "train_identity.csv", index=False)
        split = subprocess.run([
            sys.executable, str(ROOT / "analytics/split_data.py"),
            "--data-dir", str(raw), "--output", str(cls.fixture / "assignments.csv"),
            "--report", str(cls.fixture / "split.json"),
        ], capture_output=True, text=True, timeout=60)
        if split.returncode:
            raise RuntimeError(split.stdout + split.stderr)
        labels, provenance = load_verified_labels(
            raw, cls.fixture / "assignments.csv", cls.fixture / "split.json"
        )
        assignments = pd.read_csv(cls.fixture / "assignments.csv", dtype="string")
        train_ids = assignments.loc[assignments.split.eq("train"), "TransactionID"].tolist()
        val_ids = assignments.loc[assignments.split.eq("validation"), "TransactionID"].tolist()
        transformed = np.log1p(np.array([
            transactions[int(identifier)]["TransactionAmt"] for identifier in train_ids
        ], dtype=np.float64)).astype(np.float32).astype(np.float64)
        rules = {
            "schema_version": 1, "feature_set": "audited_expansion_v1",
            "encoding": "native_categorical_v1", "category_mode": "pooled",
            "source_columns": {"transaction": ["TransactionAmt", "code"],
                               "identity": ["DeviceType"]},
            "numeric_columns": ["TransactionAmt"],
            "categorical_columns": ["code", "DeviceType"],
            "medians": [float(np.median(transformed))],
            "means": [float(transformed.mean())], "scales": [float(transformed.std())],
            "missing_numeric_indices": [], "encoded_feature_count": 4,
            "feature_types": ["q", "q", "c", "c"],
            "categories": {
                "code": {"column_index": 2, "category_count": 3,
                         "values": {"001": 0, "1": 1}, "missing": 2, "unknown": None},
                "DeviceType": {"column_index": 3, "category_count": 3,
                               "values": {"desktop": 0, "mobile": 1},
                               "missing": 2, "unknown": None},
            },
        }
        schema = {"source_columns": rules["source_columns"]}
        with closing(queue.raw_validation_batches(raw, train_ids, schema)) as batches:
            training_records = [record for batch in batches for record in batch]
        encoder = native.Scorer.__new__(native.Scorer)
        encoder.rules = rules
        encoder._validate_rules()
        fit_ids, encoded = encoder.encode(training_records)
        target = np.array([transactions[int(identifier)]["isFraud"] for identifier in fit_ids])
        matrix = xgb.DMatrix(encoded, label=target, feature_types=rules["feature_types"],
                             enable_categorical=True, nthread=1)
        model = xgb.train({"objective": "binary:logistic", "tree_method": "hist",
                           "max_depth": 2, "eta": 0.3, "nthread": 1,
                           "max_cat_to_onehot": 1, "seed": 2006}, matrix,
                          num_boost_round=8)
        bundle = cls.fixture / "bundle"
        bundle.mkdir()
        model.save_model(bundle / "model.ubj")
        atomic_json(rules, bundle / "preprocessing.json")
        atomic_json([training_records[0]], bundle / "synthetic-request.json")
        files = {name: {"size_bytes": (bundle / name).stat().st_size,
                        "sha256": sha256_file(bundle / name)}
                 for name in ("model.ubj", "preprocessing.json", "synthetic-request.json")}
        parity = {"status": "PASS", "rows_checked": len(val_ids),
                  "raw_input_encoding_equal": True,
                  "saved_and_reloaded_scores_exactly_equal": True,
                  "saved_search_predictions_exactly_equal": True,
                  "maximum_absolute_score_difference": 0.0}
        runtime_hash = native.runtime_hash(native.runtime_files())
        manifest = {
            "schema_version": 1, "kind": native.KIND, "status": "PASS",
            "files": files, "runtime_files": native.runtime_files(),
            "runtime_sha256": runtime_hash,
            "runtime_environment": {p: version(p) for p in shared.RUNTIME_PACKAGES},
            "model_version": shared.bundle_version(files, runtime_hash),
            "boosting_rounds": 8, "verification": parity,
            "standalone_synthetic_scoring": "PASS",
            "selection": {"candidate": "native_pooled",
                          "categorical_report_sha256": "a" * 64,
                          "research_model_sha256": files["model.ubj"]["sha256"]},
        }
        atomic_json(manifest, bundle / "manifest.json")
        scorer = native.Scorer(bundle)
        with closing(queue.raw_validation_batches(raw, val_ids, schema)) as batches:
            results = [result for batch in batches for result in scorer.score(batch)]
        aligned = {row["TransactionID"]: row["fraud_score"] for row in results}
        scores = np.array([aligned[identifier] for identifier in val_ids], dtype=np.float32)
        metrics = evaluate_scores(queue.validation_labels(raw, val_ids), scores,
                                  np.asarray(val_ids, dtype=object))
        # Construct a controlled reference for the queue; this is not an exporter CLI test.
        reference = {
            "schema_version": 1, "kind": "native_scoring_export", "status": "PASS",
            "model_fitted": False, "fit_partition": "train",
            "evaluation_partition": "validation", "test_performance_evaluated": False,
            "provenance": provenance, "reference_compatibility": "PASS",
            "reference_metrics_match": "PASS", "alert_policy": queue.POLICY,
            "training_rows": len(labels["train"]),  # No training_fraud_rows in native export.
            "source_feature_count": 3, "encoded_feature_count": 4,
            "completed_rounds": 8, "selected_candidate": "native_pooled",
            "runtime_files": native.runtime_files(), "round_trip": parity,
            "fresh_process_synthetic_scoring": "PASS", "reference": {"sha256": "a" * 64},
            "validation": {"rows": len(val_ids), "fraud_rows": int(labels["validation"].sum()),
                           "metrics": metrics},
            "bundle": {"model_version": manifest["model_version"], "files": files,
                       "manifest_sha256": sha256_file(bundle / "manifest.json")},
        }
        atomic_json(reference, cls.fixture / "export.json")

    def setUp(self):
        self.case = tempfile.TemporaryDirectory()
        self.addCleanup(self.case.cleanup)
        self.root = Path(self.case.name) / "case"
        shutil.copytree(self.fixture, self.root)
        self.output = self.root / "queue"
        self.report = self.root / "queue.json"

    def command(self, *extra):
        return subprocess.run([
            sys.executable, str(ROOT / "analytics/build_native_validation_queue.py"),
            "--data-dir", str(self.root / "raw"),
            "--assignments", str(self.root / "assignments.csv"),
            "--split-report", str(self.root / "split.json"),
            "--export-report", str(self.root / "export.json"),
            "--bundle", str(self.root / "bundle"),
            "--output", str(self.output), "--report", str(self.report), *map(str, extra),
        ], capture_output=True, text=True, timeout=60)

    def test_full_cli_preserves_bundle_and_writes_label_free_repeatable_queue(self):
        before = {p.name: p.read_bytes() for p in (self.root / "bundle").iterdir()}
        result = self.command()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = shared.read_json(self.report)
        reference = shared.read_json(self.root / "export.json")
        self.assertEqual(report["status"], "PASS")
        self.assertFalse(report["model_fitted"])
        self.assertFalse(report["test_performance_evaluated"])
        self.assertEqual(report["validation_metrics"], reference["validation"]["metrics"])
        all_rows = pd.read_csv(self.output / "validation_scores.csv", dtype={"TransactionID": "string"})
        queue_rows = pd.read_csv(self.output / "review_queue.csv", dtype={"TransactionID": "string"})
        self.assertEqual(list(all_rows.columns), queue.COLUMNS)
        self.assertEqual(list(queue_rows.columns), queue.COLUMNS)
        self.assertEqual(len(all_rows), 36)
        self.assertEqual(len(queue_rows), 1)
        self.assertEqual(all_rows.iloc[0].TransactionID, queue_rows.iloc[0].TransactionID)
        self.assertEqual(before, {p.name: p.read_bytes() for p in (self.root / "bundle").iterdir()})
        again = self.command("--output", self.root / "queue-repeat", "--report", self.root / "repeat.json")
        self.assertEqual(again.returncode, 0, again.stderr)
        for name in ("validation_scores.csv", "review_queue.csv"):
            self.assertEqual((self.output / name).read_bytes(), (self.root / "queue-repeat" / name).read_bytes())

    def test_changed_source_replaces_stale_pass_without_output(self):
        atomic_json({"kind": queue.KIND, "status": "PASS", "stale": True}, self.report)
        with (self.root / "raw/train_transaction.csv").open("a") as stream:
            stream.write("\n")
        result = self.command()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = shared.read_json(self.report)
        self.assertEqual(report["status"], "FAIL")
        self.assertNotIn("stale", report)
        self.assertFalse(self.output.exists())

    def test_bundle_tampering_is_rejected(self):
        with (self.root / "bundle/model.ubj").open("ab") as stream:
            stream.write(b" ")
        result = self.command()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse(self.output.exists())

    def test_failed_export_wrong_kind_and_incomplete_parity_are_rejected(self):
        original = shared.read_json(self.root / "export.json")
        variants = []
        for field, value in (("status", "FAIL"), ("kind", "scoring_export")):
            changed = copy.deepcopy(original)
            changed[field] = value
            variants.append(changed)
        changed = copy.deepcopy(original)
        changed["round_trip"]["saved_search_predictions_exactly_equal"] = False
        variants.append(changed)
        for changed in variants:
            with self.subTest(reference=changed["kind"], status=changed["status"]):
                atomic_json(changed, self.root / "export.json")
                result = self.command()
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertFalse(self.output.exists())

    def test_metric_or_candidate_mismatch_is_rejected(self):
        original = shared.read_json(self.root / "export.json")
        for change in ("metric", "candidate"):
            reference = copy.deepcopy(original)
            if change == "metric":
                reference["validation"]["metrics"]["average_precision"] += 0.01
            else:
                reference["selected_candidate"] = "native_unpooled"
            atomic_json(reference, self.root / "export.json")
            result = self.command()
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertFalse(self.output.exists())

    def test_output_and_reference_paths_are_protected(self):
        original = (self.root / "export.json").read_bytes()
        result = self.command("--report", self.root / "export.json")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(original, (self.root / "export.json").read_bytes())
        result = self.command("--report", self.root / "bundle/extra.json")
        self.assertEqual(result.returncode, 2)
        self.output.mkdir()
        marker = self.output / "keep.txt"
        marker.write_text("keep")
        result = self.command()
        self.assertEqual(result.returncode, 2)
        self.assertEqual(marker.read_text(), "keep")

    def test_readers_close_when_scoring_stops_early(self):
        original = pd.read_csv
        readers = []
        def track(*args, **kwargs):
            reader = original(*args, **kwargs)
            readers.append(reader)
            return reader
        schema = {"source_columns": {"transaction": ["TransactionAmt", "code"], "identity": ["DeviceType"]}}
        with patch.object(queue.pd, "read_csv", side_effect=track):
            with self.assertRaisesRegex(ValueError, "deliberate"):
                with closing(queue.raw_validation_batches(self.root / "raw", ["00168"], schema)) as batches:
                    next(batches)
                    raise ValueError("deliberate scoring failure")
        self.assertEqual(len(readers), 2)
        self.assertTrue(all(reader.handles.handle.closed for reader in readers))


class RankingTests(unittest.TestCase):
    def test_ties_follow_existing_hash_policy_after_row_reordering(self):
        ids = ["001", "1", "a"]
        scores = np.array([0.5, 0.5, 0.9])
        actual = [ids[i] for i in queue.rank_scores(ids, scores)]
        expected = ["a"] + sorted(ids[:2], key=lambda value: (hashlib.sha256(f"2006:{value}".encode()).hexdigest(), value))
        self.assertEqual(actual, expected)
        self.assertEqual(actual, [ids[::-1][i] for i in queue.rank_scores(ids[::-1], scores[::-1])])

    def test_invalid_ranking_inputs_are_rejected(self):
        for ids, scores in (([], []), (["x", "x"], [0.2, 0.3]), (["x"], [np.nan]),
                            (["x"], [1.1]), (["x"], [[0.2]])):
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                queue.rank_scores(ids, scores)


if __name__ == "__main__":
    unittest.main()
