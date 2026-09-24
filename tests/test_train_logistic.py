"""Offline tests for training-only preprocessing, model evaluation and CLI failures."""

import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from sklearn.exceptions import ConvergenceWarning

ANALYTICS = Path(__file__).resolve().parents[1] / "analytics"
sys.path.insert(0, str(ANALYTICS))
from train_logistic import (CATEGORICAL, RAW_FEATURES, build_pipeline, evaluate_scores,
                            fit_model, load_development, prepare_features, select_alerts)


def example_features(count=100):
    raw = pd.DataFrame({name: ["ordinary"] * count for name in CATEGORICAL})
    raw["TransactionAmt"] = [10 if i % 2 == 0 else 200 for i in range(count)]
    return raw


class LogisticUnitTests(unittest.TestCase):
    def test_preprocessing_statistics_and_categories_are_training_only(self):
        raw = example_features(100)
        raw.loc[0, "TransactionAmt"] = np.nan
        train = prepare_features(raw)
        model = fit_model(train, np.arange(100) % 2)
        preprocess = model.named_steps["preprocess"]
        amount = preprocess.named_transformers_["amount"]
        encoder = preprocess.named_transformers_["categories"]
        expected_median = np.nanmedian(train["log1p_TransactionAmt"])
        self.assertAlmostEqual(amount.named_steps["imputer"].statistics_[0], expected_median)
        expected_mean = train["log1p_TransactionAmt"].fillna(expected_median).mean()
        self.assertAlmostEqual(amount.named_steps["scaler"].mean_[0], expected_mean)
        before = model.named_steps["classifier"].coef_.copy()
        validation_raw = example_features(2)
        validation_raw["TransactionAmt"] = [np.nan, 1e12]
        validation_raw["ProductCD"] = ["never_seen", None]
        prediction = model.predict_proba(prepare_features(validation_raw))[:, 1]
        self.assertTrue(np.isfinite(prediction).all())
        self.assertNotIn("value:never_seen", encoder.categories_[0])
        self.assertAlmostEqual(amount.named_steps["scaler"].mean_[0], expected_mean)
        np.testing.assert_array_equal(before, model.named_steps["classifier"].coef_)

    def test_target_id_time_and_extra_columns_cannot_become_features(self):
        raw = example_features(4)
        original = prepare_features(raw)
        for column in ("isFraud", "TransactionID", "TransactionDT", "V258"):
            raw[column] = ["leak"] * 4
        pd.testing.assert_frame_equal(original, prepare_features(raw))

    def test_bad_amount_rejected_and_missing_category_cannot_collide(self):
        for value in ("bad", "inf", -1):
            raw = example_features(2)
            raw["TransactionAmt"] = [value, 10]
            with self.subTest(value=value), self.assertRaises(ValueError):
                prepare_features(raw)
        raw = example_features(2)
        raw["ProductCD"] = [None, "missing:"]
        values = prepare_features(raw)["ProductCD"].tolist()
        self.assertNotEqual(values[0], values[1])

    def test_budget_ties_are_repeatable_after_row_reordering(self):
        ids = [f"{i:04d}" for i in range(201)]
        scores = np.full(201, 0.1)
        first = select_alerts(ids, scores)
        reversed_selection = select_alerts(ids[::-1], scores[::-1])
        self.assertEqual(int(first.sum()), 3)
        self.assertEqual(set(np.array(ids)[first]), set(np.array(ids[::-1])[reversed_selection]))
        selected = select_alerts(["a", "b", "c"], [0.1, 0.9, 0.8], fraction=1/3)
        self.assertEqual(selected.tolist(), [False, True, False])

    def test_metrics_against_hand_calculated_ranking(self):
        result = evaluate_scores([0, 1, 0, 1], [0.1, 0.9, 0.8, 0.7], ["a", "b", "c", "d"])
        self.assertAlmostEqual(result["average_precision"], 5/6)
        self.assertEqual(result["roc_auc"], 0.75)
        threshold = result["at_threshold_0_5"]
        self.assertEqual(threshold["confusion_matrix"], {"tn": 1, "fp": 1, "fn": 0, "tp": 2})
        self.assertEqual(result["at_top_1_percent"]["precision"], 1)
        self.assertEqual(result["at_top_1_percent"]["recall"], 0.5)

    def test_nonconvergence_is_rejected(self):
        with patch("train_logistic.Pipeline.fit", side_effect=ConvergenceWarning("did not converge")):
            with self.assertRaises(ConvergenceWarning):
                fit_model(prepare_features(example_features(4)), np.array([0, 1, 0, 1]))


class LogisticIntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.raw = self.root / "raw"
        self.raw.mkdir()
        self.assignments = self.root / "assignments.csv"
        self.split_report = self.root / "split.json"
        self.report = self.root / "logistic.json"
        self.rows = []
        for i in range(100):
            row = {name: "normal" for name in CATEGORICAL}
            row.update(TransactionID=f"{i:05d}", TransactionDT=i * 10, isFraud=i % 2,
                       TransactionAmt=10 if i % 2 == 0 else 200)
            self.rows.append(row)
        self.write_source()
        (self.raw / "train_identity.csv").write_text("TransactionID\n00000\n", encoding="utf-8")
        self.split()

    def write_source(self):
        with (self.raw / "train_transaction.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=["TransactionID", "TransactionDT", "isFraud", *RAW_FEATURES])
            writer.writeheader()
            writer.writerows(self.rows)

    def split(self):
        result = subprocess.run([sys.executable, str(ANALYTICS / "split_data.py"), "--data-dir", str(self.raw),
                                 "--output", str(self.assignments), "--report", str(self.split_report)],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def run_cli(self, *extra):
        return subprocess.run([sys.executable, str(ANALYTICS / "train_logistic.py"), "--data-dir", str(self.raw),
                               "--assignments", str(self.assignments), "--split-report", str(self.split_report),
                               "--report", str(self.report), *extra], capture_output=True, text=True, timeout=60)

    def test_end_to_end_cli_learns_signal_and_failed_rerun_replaces_pass(self):
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["status"], "PASS")
        self.assertTrue(report["model"]["converged"])
        self.assertFalse(report["test_performance_evaluated"])
        self.assertEqual(report["validation"]["rows"], 15)
        self.assertGreater(report["validation"]["logistic_minus_dummy_average_precision"], 0)
        self.assignments.write_text(self.assignments.read_text() + "\n")
        result = self.run_cli()
        self.assertEqual(result.returncode, 1)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["status"], "FAIL")
        self.assertNotIn("validation", report)
        self.assertIn("Fingerprint mismatch", report["error"])

    def test_validation_and_test_changes_cannot_affect_training(self):
        train, target, _, _, _ = load_development(self.raw, self.assignments, self.split_report)
        before = fit_model(train, target)
        for i, row in enumerate(self.rows[70:], start=70):
            row["ProductCD"] = "heldout_category"
            row["TransactionAmt"] = 1000000
            row["isFraud"] = 1 - row["isFraud"]
        self.write_source()
        self.split()
        train_after, target_after, validation, _, _ = load_development(self.raw, self.assignments, self.split_report)
        pd.testing.assert_frame_equal(train, train_after)
        np.testing.assert_array_equal(target, target_after)
        after = fit_model(train_after, target_after)
        np.testing.assert_array_equal(before.named_steps["classifier"].coef_, after.named_steps["classifier"].coef_)
        self.assertNotIn("value:heldout_category", after.named_steps["preprocess"].named_transformers_["categories"].categories_[0])
        self.assertTrue(np.isfinite(after.predict_proba(validation)).all())

    def test_test_only_changes_leave_all_development_data_unchanged(self):
        before = load_development(self.raw, self.assignments, self.split_report)
        for row in self.rows[85:]:
            row["TransactionAmt"] = 1e9
            row["ProductCD"] = "test_only"
            row["isFraud"] = 1 - row["isFraud"]
        self.write_source()
        self.split()
        after = load_development(self.raw, self.assignments, self.split_report)
        for index in (0, 2):
            pd.testing.assert_frame_equal(before[index], after[index])
        for index in (1, 3):
            np.testing.assert_array_equal(before[index], after[index])

    def test_report_cannot_overwrite_inputs(self):
        for path in (self.raw / "train_transaction.csv", self.raw / "train_identity.csv", self.assignments, self.split_report):
            with self.subTest(path=path.name):
                original = path.read_bytes()
                result = self.run_cli("--report", str(path))
                self.assertEqual(result.returncode, 2)
                self.assertEqual(original, path.read_bytes())


if __name__ == "__main__":
    unittest.main()
