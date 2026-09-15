"""Offline checks for the bounded search, fixed blend and artifact protection."""

import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analytics"))
sys.path.insert(0, str(ROOT / "src"))

import train_model_search as search
import test_export_scoring_model as export_tests


class SearchUnitTests(unittest.TestCase):
    def test_blend_averages_aligned_predictions(self):
        actual = search.blend_scores([0.8, 0.2], [0.4, 0.6])
        np.testing.assert_allclose(actual, [0.6, 0.4])
        for left, right in [
            ([], []),
            ([0.1], [0.2, 0.3]),
            ([np.nan], [0.2]),
            ([0.1], [np.inf]),
            ([-0.1], [0.2]),
            ([0.1], [1.1]),
        ]:
            with self.assertRaises(ValueError):
                search.blend_scores(left, right)

    def test_selection_uses_ap_and_predefined_tie_order(self):
        results = {
            "a": {"metrics": {"average_precision": 0.5}},
            "b": {"metrics": {"average_precision": 0.5}},
            "c": {"metrics": {"average_precision": 0.4}},
        }
        self.assertEqual(search.best_by_ap(results, ["a", "b", "c"]), "a")
        results["c"]["metrics"]["average_precision"] = 0.6
        self.assertEqual(search.best_by_ap(results, ["a", "b", "c"]), "c")
        with self.assertRaises(ValueError):
            search.best_by_ap(results, ["missing"])


class SearchIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Reuse the genuine synthetic source/reference/export fixture.
        export_tests.ExportIntegrationTests.setUpClass.__func__(cls)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        shutil.copytree(self.fixture, self.root, dirs_exist_ok=True)
        self.output = self.root / "search-output"
        self.report = self.root / "search.json"

    def cli(self, *extra):
        return subprocess.run(
            [
                sys.executable,
                str(ROOT / "analytics/train_model_search.py"),
                "--data-dir", str(self.root / "raw"),
                "--assignments", str(self.root / "assignments.csv"),
                "--split-report", str(self.root / "split.json"),
                "--audit", str(self.root / "audit.json"),
                "--expanded-report", str(self.root / "expanded.json"),
                "--export-report", str(self.root / "export.json"),
                "--bundle", str(self.root / "bundle"),
                "--output", str(self.output),
                "--report", str(self.report),
                *extra,
            ],
            capture_output=True,
            text=True,
            timeout=180,
        )

    def test_complete_search_preserves_bundle_and_blends_per_transaction(self):
        preserved = {
            path: path.read_bytes()
            for path in [
                self.root / "expanded.json",
                self.root / "export.json",
                *list((self.root / "bundle").iterdir()),
            ]
            if path.is_file()
        }
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["training_rows"], 168)
        self.assertEqual(report["validation_rows"], 36)
        self.assertFalse(report["test_performance_evaluated"])
        self.assertFalse(report["current_model_replaced"])
        self.assertEqual(set(report["results"]), set(search.RESULT_ORDER))

        for name, depth, rounds in search.TRIALS:
            record = report["results"][name]
            self.assertEqual(record["parameters"]["max_depth"], depth)
            self.assertEqual(record["completed_rounds"], rounds)
            self.assertFalse(record["early_stopping"])

        frame = pd.read_csv(
            self.output / "validation_predictions.csv",
            dtype={"TransactionID": "string"},
            float_precision="round_trip",
        )
        self.assertEqual(len(frame), 36)
        self.assertNotIn("isFraud", frame.columns)
        self.assertEqual(
            frame.columns.tolist(),
            ["TransactionID", *search.RESULT_ORDER],
        )
        best = report["best_xgboost_by_validation_ap"]
        np.testing.assert_allclose(
            frame["blend_50_50"],
            0.5 * frame[best] + 0.5 * frame["logistic_expanded"],
            rtol=0,
            atol=1e-15,
        )
        budgets = {
            record["metrics"]["at_top_1_percent"]["alert_count"]
            for record in report["results"].values()
        }
        self.assertEqual(budgets, {1})
        for path, original in preserved.items():
            self.assertEqual(path.read_bytes(), original)

    def test_changed_source_replaces_stale_pass_without_publishing(self):
        self.report.write_text(json.dumps({
            "kind": search.KIND, "status": "PASS", "stale": True,
        }))
        with (self.root / "raw/train_transaction.csv").open("a") as stream:
            stream.write("\n")
        result = self.cli()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["status"], "FAIL")
        self.assertNotIn("stale", report)
        self.assertFalse(self.output.exists())

    def test_incompatible_reference_is_rejected(self):
        path = self.root / "expanded.json"
        reference = json.loads(path.read_text())
        reference["alert_policy"]["fraction"] = 0.02
        path.write_text(json.dumps(reference))
        result = self.cli()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(json.loads(self.report.read_text())["status"], "FAIL")
        self.assertFalse(self.output.exists())

    def test_changed_bundle_is_rejected(self):
        path = self.root / "bundle/model.ubj"
        path.write_bytes(path.read_bytes() + b" ")
        result = self.cli()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(json.loads(self.report.read_text())["status"], "FAIL")
        self.assertFalse(self.output.exists())

    def test_existing_outputs_and_reference_files_are_protected(self):
        reference = self.root / "expanded.json"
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