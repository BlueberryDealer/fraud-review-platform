"""Verify promotion of saved research models and compatibility with queue generation."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analytics"))
sys.path.insert(0, str(ROOT / "src"))

import test_train_model_search as search_tests


class PromotionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        search_tests.SearchIntegrationTests.setUpClass.__func__(cls)
        command = [
            sys.executable, str(ROOT / "analytics/train_model_search.py"),
            "--data-dir", str(cls.fixture / "raw"),
            "--assignments", str(cls.fixture / "assignments.csv"),
            "--split-report", str(cls.fixture / "split.json"),
            "--audit", str(cls.fixture / "audit.json"),
            "--expanded-report", str(cls.fixture / "expanded.json"),
            "--export-report", str(cls.fixture / "export.json"),
            "--bundle", str(cls.fixture / "bundle"),
            "--output", str(cls.fixture / "search-output"),
            "--report", str(cls.fixture / "search.json"),
        ]
        result = subprocess.run(command, capture_output=True, text=True, timeout=180)
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        shutil.copytree(self.fixture, self.root, dirs_exist_ok=True)
        self.output = self.root / "promoted"
        self.report = self.root / "promotion.json"

    def cli(self, *extra):
        return subprocess.run(
            [
                sys.executable, str(ROOT / "analytics/promote_scoring_model.py"),
                "--data-dir", str(self.root / "raw"),
                "--assignments", str(self.root / "assignments.csv"),
                "--split-report", str(self.root / "split.json"),
                "--search-dir", str(self.root / "search-output"),
                "--search-report", str(self.root / "search.json"),
                "--original-export-report", str(self.root / "export.json"),
                "--source-bundle", str(self.root / "bundle"),
                "--output", str(self.output),
                "--report", str(self.report),
                *extra,
            ],
            capture_output=True, text=True, timeout=120,
        )

    def test_promotion_preserves_source_and_supports_existing_queue_builder(self):
        originals = {
            path: path.read_bytes()
            for folder in ("bundle", "search-output")
            for path in (self.root / folder).iterdir()
            if path.is_file()
        }
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["status"], "PASS")
        self.assertFalse(report["model_fitted"])
        self.assertFalse(report["test_performance_evaluated"])
        self.assertEqual(report["round_trip"]["rows_checked"], 36)
        self.assertTrue(report["round_trip"]["saved_search_predictions_exactly_equal"])
        self.assertEqual(report["round_trip"]["maximum_absolute_score_difference"], 0)
        for path, original in originals.items():
            self.assertEqual(path.read_bytes(), original)

        queue_report = self.root / "queue.json"
        result = subprocess.run(
            [
                sys.executable, str(ROOT / "analytics/build_validation_queue.py"),
                "--data-dir", str(self.root / "raw"),
                "--assignments", str(self.root / "assignments.csv"),
                "--split-report", str(self.root / "split.json"),
                "--export-report", str(self.report),
                "--bundle", str(self.output),
                "--output", str(self.root / "queue"),
                "--report", str(queue_report),
            ],
            capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(queue_report.read_text())["status"], "PASS")

    def test_changed_candidate_model_is_rejected(self):
        search = json.loads((self.root / "search.json").read_text())
        candidate = search["best_candidate_by_validation_ap"]
        path = self.root / "search-output" / f"{candidate}.ubj"
        path.write_bytes(path.read_bytes() + b" ")
        result = self.cli()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse(self.output.exists())

    def test_changed_prediction_file_is_rejected(self):
        path = self.root / "search-output/validation_predictions.csv"
        path.write_bytes(path.read_bytes() + b"\n")
        result = self.cli()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse(self.output.exists())

    def test_changed_source_replaces_stale_pass(self):
        self.report.write_text(json.dumps({
            "operation": "promote_saved_xgboost",
            "status": "PASS",
            "stale": True,
        }))
        with (self.root / "raw/train_transaction.csv").open("a") as stream:
            stream.write("\n")
        result = self.cli()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["status"], "FAIL")
        self.assertNotIn("stale", report)
        self.assertFalse(self.output.exists())

    def test_inconsistent_winner_is_rejected(self):
        path = self.root / "search.json"
        report = json.loads(path.read_text())
        report["best_candidate_by_validation_ap"] = "not-a-model"
        path.write_text(json.dumps(report))
        result = self.cli()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse(self.output.exists())

    def test_existing_outputs_and_references_are_protected(self):
        reference = self.root / "search.json"
        original = reference.read_bytes()
        result = self.cli("--report", str(reference))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(reference.read_bytes(), original)

        self.output.mkdir()
        marker = self.output / "keep.txt"
        marker.write_text("preserve")
        result = self.cli()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(marker.read_text(), "preserve")


if __name__ == "__main__":
    unittest.main()