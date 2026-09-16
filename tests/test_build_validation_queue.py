"""Synthetic checks for saved-model validation scoring and label-free queue exports."""

import csv
import json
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

import build_validation_queue as queue
import test_export_scoring_model as export_tests


class RankingTests(unittest.TestCase):
    def test_score_order_and_ties_are_repeatable_after_reordering(self):
        ids = ["001", "002", "003", "004"]
        scores = [0.2, 0.9, 0.9, 0.1]
        ranked = [ids[i] for i in queue.rank_scores(ids, scores)]
        self.assertEqual(set(ranked[:2]), {"002", "003"})
        self.assertEqual(ranked[2:], ["001", "004"])

        reversed_ids = ids[::-1]
        reversed_scores = scores[::-1]
        repeated = [
            reversed_ids[i]
            for i in queue.rank_scores(reversed_ids, reversed_scores)
        ]
        self.assertEqual(ranked, repeated)

    def test_invalid_ids_scores_and_shapes_are_rejected(self):
        cases = [
            ([], []),
            (["a", "a"], [0.1, 0.2]),
            (["a"], [np.nan]),
            (["a"], [np.inf]),
            (["a"], [-0.1]),
            (["a"], [1.1]),
            (["a", "b"], [0.1]),
        ]
        for ids, scores in cases:
            with self.subTest(ids=ids, scores=scores), self.assertRaises(ValueError):
                queue.rank_scores(ids, scores)


class QueueIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Builds the existing genuine synthetic data/reference/model fixture.
        export_tests.ExportIntegrationTests.setUpClass.__func__(cls)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        shutil.copytree(self.fixture, self.root, dirs_exist_ok=True)
        self.output = self.root / "queue-output"
        self.report = self.root / "queue-report.json"

    def cli(self, *extra):
        return subprocess.run(
            [
                sys.executable,
                str(ROOT / "analytics/build_validation_queue.py"),
                "--data-dir", str(self.root / "raw"),
                "--assignments", str(self.root / "assignments.csv"),
                "--split-report", str(self.root / "split.json"),
                "--export-report", str(self.root / "export.json"),
                "--bundle", str(self.root / "bundle"),
                "--output", str(self.output),
                "--report", str(self.report),
                *extra,
            ],
            capture_output=True,
            text=True,
            timeout=90,
        )

    def read_report(self):
        return json.loads(self.report.read_text())

    def test_full_queue_matches_reference_and_contains_no_labels(self):
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = self.read_report()
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["validation_rows"], 36)
        self.assertEqual(report["alert_count"], 1)
        self.assertFalse(report["model_fitted"])
        self.assertFalse(report["test_performance_evaluated"])
        self.assertFalse(report["labels_in_csv"])

        reference = json.loads((self.root / "export.json").read_text())
        self.assertTrue(queue.equivalent(
            report["validation_metrics"], reference["validation"]["metrics"]
        ))

        rows = {}
        for name, expected_count in [
            ("validation_scores.csv", 36),
            ("review_queue.csv", 1),
        ]:
            with (self.output / name).open(newline="") as stream:
                reader = csv.DictReader(stream)
                self.assertEqual(reader.fieldnames, queue.COLUMNS)
                rows[name] = list(reader)
            self.assertEqual(len(rows[name]), expected_count)
            self.assertNotIn("isFraud", rows[name][0])
            self.assertEqual(
                [int(row["rank"]) for row in rows[name]],
                list(range(1, expected_count + 1)),
            )
        self.assertEqual(rows["review_queue.csv"], rows["validation_scores.csv"][:1])

    def test_changed_source_replaces_stale_pass_without_publishing(self):
        self.report.write_text(json.dumps({
            "kind": queue.KIND, "status": "PASS", "stale": True,
        }))
        with (self.root / "raw/train_transaction.csv").open("a") as stream:
            stream.write("\n")
        result = self.cli()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.read_report()["status"], "FAIL")
        self.assertNotIn("stale", self.read_report())
        self.assertFalse(self.output.exists())

    def test_failed_export_or_changed_reference_metrics_are_rejected(self):
        path = self.root / "export.json"
        original = path.read_text()
        for change in ("status", "metrics"):
            reference = json.loads(original)
            if change == "status":
                reference["status"] = "FAIL"
            else:
                reference["validation"]["metrics"]["average_precision"] = 0.123456
            path.write_text(json.dumps(reference))
            result = self.cli()
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertEqual(self.read_report()["status"], "FAIL")
            self.assertFalse(self.output.exists())

    def test_changed_bundle_is_rejected(self):
        path = self.root / "bundle/model.ubj"
        path.write_bytes(path.read_bytes() + b" ")
        result = self.cli()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.read_report()["status"], "FAIL")
        self.assertFalse(self.output.exists())

    def test_inputs_and_existing_outputs_are_protected(self):
        export_path = self.root / "export.json"
        original = export_path.read_bytes()
        result = self.cli("--report", str(export_path))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(export_path.read_bytes(), original)

        self.output.mkdir()
        marker = self.output / "keep.txt"
        marker.write_text("existing output")
        result = self.cli()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(marker.read_text(), "existing output")


if __name__ == "__main__":
    unittest.main()