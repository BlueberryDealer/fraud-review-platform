"""Offline checks for explicit-zero batching and matched XGBoost comparisons."""

import copy
from contextlib import redirect_stdout
import csv
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from scipy import sparse
import xgboost as xgb

ANALYTICS = Path(__file__).resolve().parents[1] / "analytics"
sys.path.insert(0, str(ANALYTICS))
from train_logistic import CATEGORICAL, RAW_FEATURES, build_pipeline, load_development, preprocessing_summary
from train_xgboost import (PARAMETERS, ROUNDS, DenseBatchIterator, check_reference,
                           dense_batch, fit_booster, predict_batched)


class XGBoostUnitTests(unittest.TestCase):
    def test_batched_matrix_preserves_zeros_labels_and_reset(self):
        values = np.array([[0, 1], [1, 0], [0, 0], [1, 1]], dtype=np.float32)
        labels = np.array([0, 1, 0, 1])
        iterator = DenseBatchIterator(sparse.csr_matrix(values), labels, batch_rows=3)
        blocks, targets = [], []
        def collect(**kwargs):
            blocks.append(kwargs["data"].copy())
            targets.extend(kwargs["label"].tolist())
        while iterator.next(collect):
            pass
        np.testing.assert_array_equal(np.vstack(blocks), values)
        np.testing.assert_array_equal(targets, labels)
        iterator.reset()
        replay = []
        iterator.next(lambda **kwargs: replay.append(kwargs["data"].copy()))
        np.testing.assert_array_equal(replay[0], values[:3])
        matrix = xgb.QuantileDMatrix(iterator, nthread=1, max_bin=PARAMETERS["max_bin"])
        self.assertEqual(matrix.num_nonmissing(), values.size)
        np.testing.assert_array_equal(matrix.get_label(), labels)

    def test_batched_prediction_matches_full_dense_and_does_not_change_model(self):
        values = np.tile(np.array([[0, 1], [1, 0]], dtype=np.float32), (60, 1))
        target = np.tile([0, 1], 60)
        model, parameters = fit_booster(sparse.csr_matrix(values), target)
        before = bytes(model.save_raw())
        full = model.inplace_predict(values)
        batches = predict_batched(model, sparse.csr_matrix(values), batch_rows=7)
        np.testing.assert_array_equal(full, batches)
        self.assertGreater(float(batches[target == 1].mean()), float(batches[target == 0].mean()))
        self.assertEqual(model.num_boosted_rounds(), ROUNDS)
        self.assertEqual(parameters["base_score"], 0.5)
        self.assertEqual(before, bytes(model.save_raw()))

    def test_nonfinite_matrix_and_misaligned_labels_are_rejected(self):
        for value in (np.nan, np.inf):
            with self.subTest(value=value), self.assertRaises(ValueError):
                dense_batch(sparse.csr_matrix([[value, 0]]), 0, 1)
        with self.assertRaises(ValueError):
            DenseBatchIterator(np.zeros((3, 2)), np.array([0, 1]))
        with self.assertRaises(ValueError):
            DenseBatchIterator(np.zeros((2, 2)), np.array([0, 1]), batch_rows=0)

    def test_fitting_receives_training_only_and_no_early_stopping(self):
        values = np.tile(np.array([[0, 1], [1, 0]], dtype=np.float32), (30, 1))
        target = np.tile([0, 1], 30)
        real_train = xgb.train
        with patch("train_xgboost.xgb.train", wraps=real_train) as train, redirect_stdout(io.StringIO()):
            fit_booster(values, target, progress=True)
        args, kwargs = train.call_args
        self.assertEqual(args[1].num_row(), len(target))
        self.assertEqual(kwargs["evals"], [(args[1], "train")])
        self.assertEqual(kwargs["num_boost_round"], ROUNDS)
        self.assertNotIn("early_stopping_rounds", kwargs)


class XGBoostIntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.raw = self.root / "raw"
        self.raw.mkdir()
        self.assignments = self.root / "assignments.csv"
        self.split_report = self.root / "split.json"
        self.logistic_report = self.root / "logistic.json"
        self.report = self.root / "xgboost.json"
        with (self.raw / "train_transaction.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=["TransactionID", "TransactionDT", "isFraud", *RAW_FEATURES])
            writer.writeheader()
            for i in range(120):
                row = {name: "ordinary" for name in CATEGORICAL}
                row.update(TransactionID=f"{i:05d}", TransactionDT=i * 10, isFraud=i % 2,
                           TransactionAmt=10 if i % 2 == 0 else 200)
                writer.writerow(row)
        (self.raw / "train_identity.csv").write_text("TransactionID\n00000\n", encoding="utf-8")
        for script, extra in [
            ("split_data.py", ["--output", str(self.assignments), "--report", str(self.split_report)]),
            ("train_logistic.py", ["--assignments", str(self.assignments), "--split-report", str(self.split_report),
                                   "--report", str(self.logistic_report)]),
        ]:
            result = subprocess.run([sys.executable, str(ANALYTICS / script), "--data-dir", str(self.raw), *extra],
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def run_cli(self, *extra):
        return subprocess.run([sys.executable, str(ANALYTICS / "train_xgboost.py"), "--data-dir", str(self.raw),
                               "--assignments", str(self.assignments), "--split-report", str(self.split_report),
                               "--logistic-report", str(self.logistic_report), "--report", str(self.report), *extra],
                              capture_output=True, text=True, timeout=60)

    def test_end_to_end_comparison_and_changed_input_replaces_old_pass(self):
        logistic_bytes = self.logistic_report.read_bytes()
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["model"]["completed_rounds"], ROUNDS)
        self.assertFalse(report["test_performance_evaluated"])
        self.assertEqual(report["comparison_reference"]["compatibility_checks"], "PASS")
        self.assertEqual(report["validation"]["rows"], 18)
        self.assertGreater(report["validation"]["xgboost"]["average_precision"],
                           report["validation"]["dummy_same_validation_and_alert_policy"]["average_precision"])
        self.assertEqual(self.logistic_report.read_bytes(), logistic_bytes)
        self.assignments.write_text(self.assignments.read_text() + "\n")
        result = self.run_cli()
        self.assertEqual(result.returncode, 1)
        failure = json.loads(self.report.read_text())
        self.assertEqual(failure["status"], "FAIL")
        self.assertNotIn("validation", failure)
        self.assertIn("Fingerprint mismatch", failure["error"])

    def test_reference_mismatches_are_rejected(self):
        reference = json.loads(self.logistic_report.read_text())
        train, y_train, validation, y_validation, provenance = load_development(self.raw, self.assignments, self.split_report)
        wrapper = build_pipeline()
        wrapper.named_steps["preprocess"].fit(train)
        summary = preprocessing_summary(wrapper, train, validation)
        check_reference(reference, provenance, summary, y_train, y_validation)
        changes = [
            (["status"], "FAIL"), (["test_performance_evaluated"], True),
            (["feature_set", "name"], "different"), (["alert_policy", "fraction"], 0.02),
            (["provenance", "split_report_sha256"], "different"),
            (["preprocessing", "encoded_feature_count"], 999),
            (["environment", "scikit-learn"], "different"),
            (["implementation_sha256", "train_logistic.py"], "0" * 64),
            (["implementation_sha256"], {}),
        ]
        for keys, value in changes:
            with self.subTest(keys=keys):
                changed = copy.deepcopy(reference)
                node = changed
                for key in keys[:-1]:
                    node = node[key]
                node[keys[-1]] = value
                with self.assertRaises(ValueError):
                    check_reference(changed, provenance, summary, y_train, y_validation)

    def test_failed_reference_leaves_no_successful_comparison(self):
        reference = json.loads(self.logistic_report.read_text())
        reference["status"] = "FAIL"
        self.logistic_report.write_text(json.dumps(reference))
        result = self.run_cli()
        self.assertEqual(result.returncode, 1)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["status"], "FAIL")
        self.assertNotIn("validation", report)

    def test_output_cannot_overwrite_inputs_or_logistic_report(self):
        for path in (self.raw / "train_transaction.csv", self.raw / "train_identity.csv",
                     self.assignments, self.split_report, self.logistic_report):
            with self.subTest(path=path.name):
                original = path.read_bytes()
                result = self.run_cli("--report", str(path))
                self.assertEqual(result.returncode, 2)
                self.assertEqual(original, path.read_bytes())


if __name__ == "__main__":
    raise SystemExit(main())
