"""Held-out test evaluation: correct metrics, one run only, and no silent repeats."""

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analytics"))
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
import evaluate_test
import fraud_scoring as shared
from split_data import atomic_json, sha256_file
# Imported as a module, not a class, so unittest does not run those tests twice here.
import test_build_native_validation_queue as native_fixture


class HeldOutEvaluationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Synthetic source data, a real chronological split, a trained native
        # categorical bundle and a matching validation-only export report.
        native_fixture.NativeQueueTests.setUpClass()
        cls.addClassCleanup(native_fixture.NativeQueueTests.doClassCleanups)
        cls.fixture = native_fixture.NativeQueueTests.fixture

    def setUp(self):
        self.case = tempfile.TemporaryDirectory()
        self.addCleanup(self.case.cleanup)
        self.root = Path(self.case.name) / "case"
        shutil.copytree(self.fixture, self.root)
        self.report = self.root / "test-evaluation.json"

    def run_cli(self, *extra):
        return subprocess.run([
            sys.executable, str(ROOT / "analytics/evaluate_test.py"),
            "--data-dir", str(self.root / "raw"),
            "--assignments", str(self.root / "assignments.csv"),
            "--split-report", str(self.root / "split.json"),
            "--export-report", str(self.root / "export.json"),
            "--bundle", str(self.root / "bundle"),
            "--report", str(self.report), "--bootstrap-samples", "50", *map(str, extra),
        ], capture_output=True, text=True, timeout=120)

    def test_full_run_evaluates_the_selected_bundle_on_test(self):
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = shared.read_json(self.report)
        self.assertEqual(report["status"], "PASS")
        self.assertTrue(report["test_labels_read"])
        self.assertTrue(report["test_performance_evaluated"])
        self.assertFalse(report["model_fitted"])
        self.assertEqual(report["validation_reproduction"], "PASS")
        self.assertEqual(report["partitions"]["test"]["rows"], 36)
        self.assertEqual(report["partitions"]["test"]["fraud_rows"], 12)
        self.assertEqual(report["test_metrics"]["at_top_1_percent"]["alert_count"], 1)
        baseline = report["test_constant_prior_baseline"]["metrics"]
        self.assertAlmostEqual(baseline["average_precision"], 12 / 36)
        self.assertEqual(baseline["roc_auc"], 0.5)
        for interval in report["test_bootstrap"]["intervals"].values():
            self.assertLessEqual(interval["lower"], interval["upper"])
        ap = report["test_metrics"]["average_precision"]
        self.assertAlmostEqual(report["validation_minus_test_average_precision"],
                               report["validation_metrics"]["average_precision"] - ap)
        self.assertIn("The test set has now been used", result.stdout)

    def test_second_run_is_refused_and_leaves_the_evidence_untouched(self):
        self.assertEqual(self.run_cli().returncode, 0)
        before = self.report.read_bytes()
        again = self.run_cli()
        self.assertNotEqual(again.returncode, 0)
        self.assertIn("REFUSED", again.stderr)
        self.assertEqual(self.report.read_bytes(), before)

    def test_deliberate_repeat_is_allowed_and_recorded(self):
        self.assertEqual(self.run_cli().returncode, 0)
        previous_hash = sha256_file(self.report)
        again = self.run_cli("--repeat-reason", "Corrected a reporting defect; model unchanged.")
        self.assertEqual(again.returncode, 0, again.stderr)
        repeat = shared.read_json(self.report)["repeat"]
        self.assertEqual(repeat["previous_report_sha256"], previous_hash)
        self.assertEqual(repeat["reason"], "Corrected a reporting defect; model unchanged.")

    def test_failure_before_labels_are_read_allows_a_clean_retry(self):
        model = self.root / "bundle" / "model.ubj"
        original = model.read_bytes()
        model.write_bytes(original + b"tampered")
        failed = self.run_cli()
        self.assertNotEqual(failed.returncode, 0)
        report = shared.read_json(self.report)
        self.assertEqual(report["status"], "FAIL")
        self.assertFalse(report["test_labels_read"])
        self.assertIn("were not read", failed.stderr)
        model.write_bytes(original)
        retry = self.run_cli()
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertIsNone(shared.read_json(self.report)["repeat"])

    def test_bundle_must_reproduce_recorded_validation_metrics(self):
        export = shared.read_json(self.root / "export.json")
        export["validation"]["metrics"]["average_precision"] += 0.01
        atomic_json(export, self.root / "export.json")
        result = self.run_cli()
        self.assertNotEqual(result.returncode, 0)
        report = shared.read_json(self.report)
        self.assertIn("reproduce its recorded validation metrics", report["error"])
        self.assertFalse(report["test_labels_read"])

    def test_report_path_cannot_overwrite_an_input(self):
        result = self.run_cli("--report", self.root / "export.json")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Report must be a separate JSON file", result.stderr)


class BootstrapTests(unittest.TestCase):
    def test_intervals_bracket_a_perfect_ranker(self):
        target = np.array([0] * 90 + [1] * 10)
        scores = np.linspace(0, 1, 100)
        result = evaluate_test.bootstrap_intervals(target, scores, samples=200, seed=1)
        ap = result["intervals"]["average_precision"]
        self.assertAlmostEqual(ap["lower"], 1.0)
        self.assertAlmostEqual(ap["upper"], 1.0)
        self.assertEqual(result["alert_budget_rows"], 1)
        self.assertEqual(result["samples_used"] + result["samples_skipped_single_class"], 200)

    def test_intervals_are_repeatable_for_a_fixed_seed(self):
        rng = np.random.default_rng(0)
        target = (rng.random(500) < 0.1).astype(int)
        scores = rng.random(500)
        first = evaluate_test.bootstrap_intervals(target, scores, samples=100, seed=2006)
        second = evaluate_test.bootstrap_intervals(target, scores, samples=100, seed=2006)
        self.assertEqual(first, second)

    def test_too_few_samples_are_rejected(self):
        with self.assertRaises(ValueError):
            evaluate_test.bootstrap_intervals(np.array([0, 1]), np.array([0.1, 0.9]), samples=5, seed=1)


if __name__ == "__main__":
    unittest.main()
