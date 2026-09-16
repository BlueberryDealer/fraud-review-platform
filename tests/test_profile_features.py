"""Offline training-only feature audit checks with synthetic source files."""

import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

ANALYTICS = Path(__file__).resolve().parents[1] / "analytics"
sys.path.insert(0, str(ANALYTICS))
from profile_features import FeatureProfile, audit_features, candidate_kind


class FeatureProfileTests(unittest.TestCase):
    def test_missing_identity_rows_and_constant_observed_values(self):
        profile = FeatureProfile("numeric", "identity_01_11")
        profile.update(pd.Series(["7", "7", None]))
        result = profile.result(5)
        self.assertEqual(result["rows_without_source_record"], 2)
        self.assertEqual(result["missing_values_in_source_records"], 1)
        self.assertEqual(result["total_missing_rows"], 3)
        self.assertEqual(result["total_missing_fraction"], 0.6)
        self.assertEqual(result["decision"], "candidate_missingness_only")

    def test_all_missing_and_fully_constant_are_distinguished(self):
        for values, expected in (([None, " "], "exclude_all_missing_in_training"),
                                 (["7", "7"], "exclude_constant_in_training"),
                                 (["7", "8"], "candidate")):
            for kind in ("numeric", "categorical"):
                with self.subTest(values=values, kind=kind):
                    profile = FeatureProfile(kind, "fixture")
                    profile.update(pd.Series(values))
                    self.assertEqual(profile.result(2)["decision"], expected)

    def test_invalid_numeric_is_not_silently_counted_as_missing(self):
        profile = FeatureProfile("numeric", "V")
        profile.update(pd.Series(["1", "bad", "inf", "-inf", None, "-2"]))
        result = profile.result(6)
        self.assertEqual(result["invalid_numeric_rows"], 3)
        self.assertEqual(result["total_missing_rows"], 1)
        self.assertEqual(result["valid_nonmissing_rows"], 2)
        self.assertEqual((result["minimum"], result["maximum"]), (-2, 1))
        self.assertEqual(result["decision"], "review_invalid_numeric")

    def test_category_count_cap_is_reported_as_a_lower_bound(self):
        with patch("profile_features.CARDINALITY_LIMIT", 3):
            profile = FeatureProfile("categorical", "device")
            profile.update(pd.Series(["a", "b", "c", "d", "e"]))
            profile.update(pd.Series(["f"]))
        result = profile.result(6)
        self.assertIsNone(result["distinct_observed_categories"])
        self.assertEqual(result["distinct_observed_categories_lower_bound"], 4)
        self.assertTrue(result["cardinality_count_capped"])
        self.assertNotIn("categories", result)

    def test_candidate_roles_exclude_targets_ids_and_existing_baseline(self):
        for name in ("TransactionID", "isFraud", "TransactionDT", "TransactionAmt", "card1", "future_label"):
            self.assertIsNone(candidate_kind(name, "transaction"))
        self.assertEqual(candidate_kind("V258", "transaction"), ("numeric", "V"))
        self.assertEqual(candidate_kind("M1", "transaction"), ("categorical", "M"))
        self.assertEqual(candidate_kind("id_11", "identity"), ("numeric", "identity_01_11"))
        self.assertEqual(candidate_kind("id_12", "identity"), ("categorical", "identity_12_38"))
        self.assertIsNone(candidate_kind("id_99", "identity"))


class FeatureAuditIntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.raw = self.root / "raw"
        self.raw.mkdir()
        self.assignments = self.root / "assignments.csv"
        self.split_report = self.root / "split.json"
        self.report = self.root / "audit.json"
        self.transactions = [[f"{i:05d}", i % 2, 10, i * 10, i, None, 7, "T" if i % 2 else "F"] for i in range(20)]
        self.identity = [[f"{i:05d}", 7, "mobile"] for i in range(0, 20, 2)]
        self.write_sources()
        self.split()

    def write_sources(self):
        for name, headers, rows in [
            ("train_transaction.csv", ["TransactionID", "isFraud", "TransactionAmt", "TransactionDT", "C1", "V1", "D1", "M1"], self.transactions),
            ("train_identity.csv", ["TransactionID", "id_01", "DeviceType"], self.identity),
        ]:
            with (self.raw / name).open("w", newline="", encoding="utf-8") as stream:
                writer = csv.writer(stream)
                writer.writerow(headers)
                writer.writerows(rows)

    def split(self):
        result = subprocess.run([sys.executable, str(ANALYTICS / "split_data.py"), "--data-dir", str(self.raw),
                                 "--output", str(self.assignments), "--report", str(self.split_report)],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def run_cli(self, *extra):
        return subprocess.run([sys.executable, str(ANALYTICS / "profile_features.py"), "--data-dir", str(self.raw),
                               "--assignments", str(self.assignments), "--split-report", str(self.split_report),
                               "--report", str(self.report), *extra], capture_output=True, text=True, timeout=30)

    def test_cli_counts_decisions_and_unmatched_identity_population(self):
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["training_rows"], 14)
        self.assertEqual(report["candidate_columns_profiled"], 6)
        self.assertEqual(report["training_identity_matches"], 7)
        self.assertEqual(report["training_identity_coverage"], 0.5)
        self.assertEqual(report["decision_counts"], {"candidate": 2, "candidate_missingness_only": 2,
                                                    "exclude_all_missing_in_training": 1, "exclude_constant_in_training": 1})
        self.assertFalse(report["model_fitted"])
        self.assertFalse(report["label_associations_computed"])
        self.assertEqual(report["sources"]["transaction"]["features"]["C1"]["maximum"], 13)

    def test_heldout_features_and_label_changes_cannot_change_audit_decisions(self):
        before = audit_features(self.raw, self.assignments, self.split_report)
        for i, row in enumerate(self.transactions):
            row[1] = 1 - row[1]
            if i >= 14:
                row[4], row[5], row[6], row[7] = "bad", 1000000, -1000000, "heldout"
        for row in self.identity:
            if int(row[0]) >= 14:
                row[1], row[2] = "bad", "heldout"
        self.write_sources()
        self.split()
        after = audit_features(self.raw, self.assignments, self.split_report)
        for key in ("sources", "decision_counts", "group_summary", "training_identity_matches", "feature_review_required"):
            self.assertEqual(before[key], after[key])

    def test_invalid_candidate_is_explicitly_flagged_for_review(self):
        self.transactions[0][4] = "bad"
        self.write_sources()
        self.split()
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(self.report.read_text())
        self.assertTrue(report["feature_review_required"])
        self.assertEqual(report["sources"]["transaction"]["features"]["C1"]["decision"], "review_invalid_numeric")

    def test_changed_source_replaces_old_pass_with_fail(self):
        self.assertEqual(self.run_cli().returncode, 0)
        path = self.raw / "train_identity.csv"
        path.write_text(path.read_text() + "\n")
        result = self.run_cli()
        self.assertEqual(result.returncode, 1)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["status"], "FAIL")
        self.assertNotIn("sources", report)
        self.assertIn("Fingerprint mismatch", report["error"])

    def test_output_cannot_overwrite_inputs(self):
        for path in (self.raw / "train_transaction.csv", self.raw / "train_identity.csv", self.assignments, self.split_report):
            with self.subTest(path=path.name):
                original = path.read_bytes()
                result = self.run_cli("--report", str(path))
                self.assertEqual(result.returncode, 2)
                self.assertEqual(original, path.read_bytes())


if __name__ == "__main__":
    unittest.main()
