"""Offline baseline checks with hand-calculated metrics and synthetic CLI inputs."""

import csv
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ANALYTICS = Path(__file__).resolve().parents[1] / "analytics"
sys.path.insert(0, str(ANALYTICS))
from dummy_baseline import evaluate_constant_prior, sha256_file


class ConstantMetricTests(unittest.TestCase):
    def test_hand_calculated_metrics_and_undefined_precision(self):
        result = evaluate_constant_prior([0, 0, 0, 1], [0, 1])
        metrics = result["validation"]["metrics"]
        self.assertEqual(result["model"]["constant_fraud_probability"], 0.25)
        self.assertEqual(metrics["confusion_matrix"], {"tn": 1, "fp": 0, "fn": 1, "tp": 0})
        self.assertEqual(metrics["average_precision"], 0.5)
        self.assertEqual(metrics["roc_auc"], 0.5)
        self.assertEqual(metrics["brier_score"], 0.3125)
        self.assertAlmostEqual(metrics["log_loss"], -math.log(0.1875) / 2)
        self.assertEqual(metrics["accuracy"], 0.5)
        self.assertEqual(metrics["recall"], 0)
        self.assertEqual(metrics["f1"], 0)
        self.assertIsNone(metrics["precision"])

    def test_threshold_equality_and_all_alerts(self):
        for training in ([0, 1], [0, 1, 1, 1]):
            with self.subTest(training=training):
                metrics = evaluate_constant_prior(training, [0, 0, 0, 1])["validation"]["metrics"]
                self.assertEqual(metrics["confusion_matrix"], {"tn": 0, "fp": 3, "fn": 0, "tp": 1})
                self.assertEqual(metrics["precision"], 0.25)
                self.assertEqual(metrics["recall"], 1)
                self.assertEqual(metrics["f1"], 0.4)

    def test_empty_invalid_and_single_class_labels_are_rejected(self):
        for invalid in ([], [0, 0], [1, 1], [0, 1, 2], [0, 1, None]):
            for train, validation in ((invalid, [0, 1]), ([0, 1], invalid)):
                with self.subTest(train=train, validation=validation):
                    with self.assertRaises(ValueError):
                        evaluate_constant_prior(train, validation)


class BaselineIntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.raw = self.root / "raw"
        self.raw.mkdir()
        self.assignments = self.root / "assignments.csv"
        self.split_report = self.root / "split.json"
        self.report = self.root / "baseline.json"
        # 14 train (two fraud), 3 validation (one fraud), 3 test (one fraud).
        self.rows = [[f"{i:05d}", int(i in (2, 5, 14, 17)), 10, i * 10] for i in range(20)]
        self.write_transactions()
        (self.raw / "train_identity.csv").write_text("TransactionID\n00000\n", encoding="utf-8")
        self.split()

    def write_transactions(self):
        with (self.raw / "train_transaction.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(["TransactionID", "isFraud", "TransactionAmt", "TransactionDT"])
            writer.writerows(self.rows)

    def split(self):
        result = subprocess.run([sys.executable, str(ANALYTICS / "split_data.py"),
                                 "--data-dir", str(self.raw), "--output", str(self.assignments),
                                 "--report", str(self.split_report)], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def run_baseline(self, *extra):
        return subprocess.run([sys.executable, str(ANALYTICS / "dummy_baseline.py"),
                               "--data-dir", str(self.raw), "--assignments", str(self.assignments),
                               "--split-report", str(self.split_report), "--report", str(self.report), *extra],
                              capture_output=True, text=True, timeout=30)

    def success(self):
        result = self.run_baseline()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["status"], "PASS")
        return report

    def failure(self, text):
        result = self.run_baseline()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["status"], "FAIL")
        self.assertNotIn("validation", report)
        self.assertIn(text, report["error"])

    def update_assignment_fingerprint(self):
        report = json.loads(self.split_report.read_text())
        report["assignment_file"].update(size_bytes=self.assignments.stat().st_size,
                                          sha256=sha256_file(self.assignments))
        self.split_report.write_text(json.dumps(report), encoding="utf-8")

    def test_real_split_cli_connects_to_baseline_and_records_provenance(self):
        report = self.success()
        self.assertAlmostEqual(report["model"]["constant_fraud_probability"], 2 / 14)
        self.assertEqual(report["validation"]["rows"], 3)
        self.assertAlmostEqual(report["validation"]["metrics"]["average_precision"], 1 / 3)
        self.assertFalse(report["test_performance_evaluated"])
        self.assertNotIn("test", report)
        self.assertEqual(report["provenance"]["split_report_sha256"], sha256_file(self.split_report))
        self.assertEqual(report["provenance"]["assignments"]["sha256"], sha256_file(self.assignments))

    def test_validation_labels_change_metrics_but_not_fitted_probability(self):
        before = self.success()
        self.rows[15][1] = 1
        self.write_transactions()
        self.split()
        after = self.success()
        self.assertEqual(before["model"], after["model"])
        self.assertAlmostEqual(after["validation"]["metrics"]["average_precision"], 2 / 3)

    def test_changed_test_labels_do_not_change_model_or_validation_results(self):
        before = self.success()
        for row in self.rows[17:]:
            row[1] = 1 - row[1]
        self.write_transactions()
        self.split()
        after = self.success()
        self.assertEqual(before["model"], after["model"])
        self.assertEqual(before["validation"], after["validation"])

    def test_changed_files_are_rejected_and_old_pass_is_replaced(self):
        for path in (self.raw / "train_transaction.csv", self.raw / "train_identity.csv", self.assignments):
            with self.subTest(path=path.name):
                self.success()
                original = path.read_bytes()
                path.write_bytes(original + b"\n")
                self.failure("Fingerprint mismatch")
                path.write_bytes(original)

    def test_fail_report_and_missing_inputs_are_rejected(self):
        original = self.split_report.read_text()
        report = json.loads(original)
        report["status"] = "FAIL"
        self.split_report.write_text(json.dumps(report))
        self.failure("PASS split report")
        self.split_report.write_text(original)
        self.success()
        self.assignments.unlink()
        self.failure("assignments.csv")

    def test_duplicate_and_unknown_assignment_ids_fail_even_with_matching_hash(self):
        original = self.assignments.read_text()
        for replacement, message in (("00001", "duplicate TransactionID"), ("99999", "match exactly")):
            with self.subTest(replacement=replacement):
                self.assignments.write_text(original.replace("00000,", replacement + ",", 1))
                self.update_assignment_fingerprint()
                self.failure(message)

    def test_report_cannot_overwrite_any_input(self):
        for path in (self.raw / "train_transaction.csv", self.raw / "train_identity.csv",
                     self.assignments, self.split_report):
            with self.subTest(path=path.name):
                before = path.read_bytes()
                result = self.run_baseline("--report", str(path))
                self.assertEqual(result.returncode, 2)
                self.assertEqual(before, path.read_bytes())


if __name__ == "__main__":
    unittest.main()