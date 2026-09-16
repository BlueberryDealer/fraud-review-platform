"""Offline export, raw-input parity, artifact integrity and standalone scoring checks."""

import copy
from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analytics"))
sys.path.insert(0, str(ROOT / "src"))
import export_scoring_model as export
import test_train_expanded as expanded_tests
from expanded_features import ExpandedPreprocessor, Partition, numeric_values
from fraud_scoring import Scorer, bundle_version, digest, read_json


class EncodingTests(unittest.TestCase):
    def setUp(self):
        self.schema = {"numeric": ["TransactionAmt", "V1"], "categorical": ["card1", "DeviceType"],
                       "source_columns": {"transaction": ["TransactionAmt", "V1", "card1"], "identity": ["DeviceType"]}}
        self.vocab = {"card1": {"001": 1, "1": 2, "missing:": 3, **{f"rare-{i}": i + 4 for i in range(120)}},
                      "DeviceType": {"mobile": 1, "desktop": 2}}
        cards = ["001"] * 40 + ["1"] * 40 + ["missing:"] * 40 + [f"rare-{i}" for i in range(120)]
        self.records = [{"TransactionID": str(i), "transaction": {"TransactionAmt": "0" if i % 4 else "12.3",
                        "V1": None if i % 5 else "-2.5", "card1": card},
                        "identity": {"DeviceType": "mobile" if i % 2 else "desktop"}} for i, card in enumerate(cards)]
        self.train = self.partition(self.records)
        self.pre = ExpandedPreprocessor().fit(self.train, self.schema)
        self.rules = export.export_rules(self.pre, self.vocab)
        self.scorer = Scorer.__new__(Scorer)
        self.scorer.rules = self.rules
        self.scorer._validate_rules()

    def partition(self, records):
        joined = [{**r["transaction"], **(r["identity"] or {"DeviceType": None})} for r in records]
        numeric = np.column_stack([numeric_values(pd.Series([r[c] for r in joined]), c) for c in self.schema["numeric"]])
        categorical = np.array([[0 if r[c] is None or r[c].strip() == "" else self.vocab[c].get(r[c].strip(), -1)
                                 for c in self.schema["categorical"]] for r in joined], dtype=np.int32)
        return Partition(np.array([r["TransactionID"] for r in records]), np.arange(len(records)) % 2,
                         numeric, categorical, np.array([r["identity"] is not None for r in records]))

    def test_raw_encoding_matches_fitted_encoder_for_known_rare_unknown_and_missing_values(self):
        probes = copy.deepcopy(self.records[:8])
        for i, card in enumerate(["001", "1", "missing:", "never-seen", None, "", "rare-17", " 001 "]):
            probes[i]["transaction"]["card1"] = card
        probes[2]["identity"] = None
        probes[3]["identity"]["DeviceType"] = "unknown-device"
        probes[4]["identity"]["DeviceType"] = None
        for records in [self.records, probes]:
            ids, actual = self.scorer.encode(records)
            expected = self.pre.transform(self.partition(records)).astype(np.float32).toarray()
            np.testing.assert_array_equal(actual, expected)
            self.assertEqual(ids, [r["TransactionID"] for r in records])
        self.assertNotEqual(self.rules["categories"]["card1"]["values"]["001"], self.rules["categories"]["card1"]["values"]["1"])
        self.assertEqual(self.rules["categories"]["DeviceType"]["unknown"], -1)

    def test_schema_and_bad_values_fail_instead_of_silent_imputation(self):
        bad = []
        for value in [True, [], "bad", "NaN", float("nan"), float("inf"), -1]:
            r = copy.deepcopy(self.records[0]); r["transaction"]["TransactionAmt"] = value; bad.append(r)
        r = copy.deepcopy(self.records[0]); del r["transaction"]["V1"]; bad.append(r)
        r = copy.deepcopy(self.records[0]); r["transaction"]["isFraud"] = 1; bad.append(r)
        r = copy.deepcopy(self.records[0]); r["identity"] = {}; bad.append(r)
        r = copy.deepcopy(self.records[0]); r["transaction"]["card1"] = 1; bad.append(r)
        r = copy.deepcopy(self.records[0]); r["TransactionID"] = " "; bad.append(r)
        for record in bad:
            with self.subTest(record=record), self.assertRaises(ValueError): self.scorer.encode([record])
        for records in [[], [self.records[0]] * 2, [self.records[0]] * 4097]:
            with self.assertRaises(ValueError): self.scorer.encode(records)

    def test_batch_and_row_order_do_not_change_encodings_or_fitted_rules(self):
        before = json.dumps(self.rules, sort_keys=True)
        full = self.scorer.encode(self.records)[1]
        pieces = np.vstack([self.scorer.encode(self.records[i:i + 7])[1] for i in range(0, len(self.records), 7)])
        np.testing.assert_array_equal(full, pieces)
        np.testing.assert_array_equal(full[::-1], self.scorer.encode(self.records[::-1])[1])
        self.assertEqual(before, json.dumps(self.rules, sort_keys=True))


class ExportIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Reuse the existing genuine raw-data fixture and its four reference CLIs.
        expanded_tests.ExpandedIntegrationTests.setUpClass.__func__(cls)
        args = ["--data-dir", str(cls.fixture / "raw"), "--assignments", str(cls.fixture / "assignments.csv"),
                "--split-report", str(cls.fixture / "split.json"), "--audit", str(cls.fixture / "audit.json")]
        commands = [
            [str(ROOT / "analytics/train_expanded.py"), *args, "--logistic-report", str(cls.fixture / "logistic.json"),
             "--xgboost-report", str(cls.fixture / "xgboost.json"), "--report", str(cls.fixture / "expanded.json")],
            [str(ROOT / "analytics/export_scoring_model.py"), *args, "--expanded-report", str(cls.fixture / "expanded.json"),
             "--bundle", str(cls.fixture / "bundle"), "--report", str(cls.fixture / "export.json")],
        ]
        for command in commands:
            result = subprocess.run([sys.executable, *command], capture_output=True, text=True, timeout=90)
            if result.returncode: raise AssertionError(result.stdout + result.stderr)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(); self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        shutil.copytree(self.fixture, self.root, dirs_exist_ok=True)

    def args(self):
        return ["--data-dir", str(self.root / "raw"), "--assignments", str(self.root / "assignments.csv"),
                "--split-report", str(self.root / "split.json"), "--audit", str(self.root / "audit.json"),
                "--expanded-report", str(self.root / "expanded.json"), "--bundle", str(self.root / "new-bundle"),
                "--report", str(self.root / "export.json")]

    def cli(self, *extra):
        return subprocess.run([sys.executable, str(ROOT / "analytics/export_scoring_model.py"), *self.args(), *extra],
                              capture_output=True, text=True, timeout=90)

    def test_full_export_replays_all_validation_and_standalone_runtime_needs_no_analytics(self):
        report = read_json(self.root / "export.json")
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["round_trip"]["rows_checked"], 36)
        self.assertEqual(report["round_trip"]["maximum_absolute_score_difference"], 0)
        self.assertEqual(report["reference_metrics_match"], "PASS")
        self.assertFalse(report["test_performance_evaluated"])
        self.assertEqual(report["training_rows"], 168)
        isolated = self.root / "isolated"; isolated.mkdir()
        shutil.copy(ROOT / "src/fraud_scoring.py", isolated / "fraud_scoring.py")
        # Exclude project paths while retaining installed user-site runtime dependencies.
        environment = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
        result = subprocess.run([sys.executable, "-P", str(isolated / "fraud_scoring.py"), "--bundle", str(self.root / "bundle"),
                                "--input", str(self.root / "bundle/synthetic-request.json")], capture_output=True, text=True,
                                timeout=30, cwd=isolated, env=environment)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)[0]
        self.assertTrue(0 <= output["fraud_score"] <= 1)
        self.assertNotIn("alert", output)
        self.assertNotIn("isFraud", output)

    def test_changed_source_replaces_old_pass_and_publishes_no_bundle(self):
        with (self.root / "raw/train_transaction.csv").open("a") as stream: stream.write("\n")
        result = self.cli()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = read_json(self.root / "export.json")
        self.assertEqual(report["status"], "FAIL")
        self.assertNotIn("validation", report)
        self.assertFalse((self.root / "new-bundle").exists())
        self.assertTrue((self.root / "bundle/manifest.json").exists())

    def test_existing_bundle_and_input_report_paths_are_protected(self):
        paths = [self.root / "export.json", self.root / "expanded.json", self.root / "bundle/manifest.json"]
        before = {p: p.read_bytes() for p in paths}
        for extra in [("--bundle", str(self.root / "bundle")), ("--report", str(self.root / "expanded.json")),
                      ("--report", str(self.root / "logistic.json"))]:
            result = self.cli(*extra)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        for p, original in before.items(): self.assertEqual(p.read_bytes(), original)

    def test_policy_preprocessing_and_reference_metric_mismatches_fail(self):
        original = read_json(self.root / "expanded.json")
        for keys, value in [(('alert_policy', 'fraction'), 0.02),
                            (('preprocessing', 'encoded_feature_count'), 999),
                            (('validation', 'xgboost_expanded', 'average_precision'), 0.123456789)]:
            report = copy.deepcopy(original); node = report
            for key in keys[:-1]: node = node[key]
            node[keys[-1]] = value
            (self.root / "expanded.json").write_text(json.dumps(report))
            result = self.cli()
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertEqual(read_json(self.root / "export.json")["status"], "FAIL")
            self.assertFalse((self.root / "new-bundle").exists())

    def test_model_rules_and_example_byte_tampering_are_rejected(self):
        for name in ["model.ubj", "preprocessing.json", "synthetic-request.json"]:
            path = self.root / "bundle" / name; original = path.read_bytes()
            path.write_bytes(original + b" ")
            with self.assertRaisesRegex(ValueError, "fingerprint mismatch"): Scorer(self.root / "bundle")
            path.write_bytes(original)

    def test_invalid_rules_and_environment_are_rejected_even_with_consistent_file_hash(self):
        bundle = self.root / "bundle"; path = bundle / "preprocessing.json"
        rules = read_json(path); rules["scales"][0] = 0; path.write_text(json.dumps(rules))
        manifest = read_json(bundle / "manifest.json")
        manifest["files"]["preprocessing.json"] = {"size_bytes": path.stat().st_size, "sha256": digest(path)}
        manifest["model_version"] = bundle_version(manifest["files"], manifest["runtime_sha256"])
        (bundle / "manifest.json").write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "numeric fitted rules"): Scorer(bundle)
        manifest["runtime_environment"]["numpy"] = "incompatible"
        (bundle / "manifest.json").write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "environment differs"): Scorer(bundle)

    def test_reload_failure_prevents_publication_and_only_training_rows_fit(self):
        args = ["export_scoring_model.py", *self.args()]
        with patch("sys.argv", args), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), \
                patch("export_scoring_model.fit_booster", wraps=export.fit_booster) as fit, \
                patch("export_scoring_model.verify_reloaded", side_effect=ValueError("simulated reload mismatch")):
            self.assertEqual(export.main(), 1)
        self.assertEqual(fit.call_args.args[0].shape[0], 168)
        self.assertEqual(len(fit.call_args.args[1]), 168)
        self.assertFalse((self.root / "new-bundle").exists())
        self.assertEqual(read_json(self.root / "export.json")["status"], "FAIL")

    def test_json_duplicate_keys_and_nonstandard_numbers_are_rejected(self):
        path = self.root / "bad.json"
        for text in ['{"a":1,"a":2}', '{"a":NaN}']:
            path.write_text(text)
            with self.assertRaises(ValueError): read_json(path)


if __name__ == "__main__":
    unittest.main()
