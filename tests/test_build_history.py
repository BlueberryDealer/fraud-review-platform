"""Verify strict event-time histories using synthetic data and the real CLI."""

import copy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import numpy as np
import pandas as pd

ANALYTICS = Path(__file__).resolve().parents[1] / "analytics"
sys.path.insert(0, str(ANALYTICS))
from build_history import CONTEXT_COLUMNS, FEATURE_COLUMNS, OUTPUT_COLUMNS, WINDOW, check_against_reference, compute_history


def fixture_frame():
    return pd.DataFrame([
        ["000", 0, "10", "A", "train"],
        ["001", 1, "20", "A", "train"],
        ["002", WINDOW, "30", "A", "validation"],
        ["003", WINDOW, "40", "A", "validation"],
        ["004", WINDOW + 1, "50", "A", "validation"],
        ["005", WINDOW + 1, "9", "B", "validation"],
        ["006", WINDOW + 2, "7", None, "validation"],
        ["007", WINDOW + 3, "8", " ", "validation"],
    ], columns=["TransactionID", "TransactionDT", "TransactionAmt", "card1", "split"])


class HistoryUnitTests(unittest.TestCase):
    def test_hand_calculated_window_boundaries_equal_times_and_missing_groups(self):
        result, evidence = compute_history(fixture_frame())
        indexed = result.set_index("TransactionID")
        for transaction_id in ("002", "003"):
            row = indexed.loc[transaction_id]
            self.assertEqual(row.card1_prior_24h_count, 2)
            self.assertEqual(row.card1_prior_24h_amount_sum, 30)
            self.assertEqual(row.card1_prior_24h_amount_mean, 15)
            self.assertEqual(row.card1_prior_24h_amount_max, 20)
            self.assertEqual(row.card1_prior_24h_first_DT, 0)  # Lower boundary included.
            self.assertEqual(row.card1_prior_24h_last_DT, 1)  # Same-time peers excluded.
        row = indexed.loc["004"]
        self.assertEqual(row.card1_prior_24h_count, 3)
        self.assertEqual(row.card1_prior_24h_amount_sum, 90)  # Expire t=0; include both t=86400 rows.
        self.assertEqual(row.card1_prior_24h_amount_max, 40)
        self.assertEqual(row.card1_prior_24h_first_DT, 1)
        self.assertEqual(row.card1_prior_24h_last_DT, WINDOW)
        for transaction_id in ("000", "005"):
            row = indexed.loc[transaction_id]
            self.assertEqual(row.card1_group_available, 1)
            self.assertEqual(row.card1_prior_24h_count, 0)
            self.assertEqual(row.card1_prior_24h_amount_sum, 0)
            self.assertTrue(pd.isna(row.card1_prior_24h_amount_mean))
            self.assertTrue(pd.isna(row.card1_prior_24h_amount_max))
        for transaction_id in ("006", "007"):
            row = indexed.loc[transaction_id]
            self.assertEqual(row.card1_group_available, 0)
            self.assertTrue(row[FEATURE_COLUMNS[1:] + CONTEXT_COLUMNS[1:]].isna().all())
        self.assertTrue(all(evidence["integrity_checks"].values()))
        self.assertEqual(evidence["validation_rows_using_prior_validation_events"], 1)
        self.assertEqual(evidence["partitions"]["validation"]["missing_group_rows"], 2)

    def test_current_amount_future_values_and_labels_do_not_enter_own_history(self):
        source = fixture_frame()
        before, _ = compute_history(source)
        changed = source.copy()
        changed.loc[changed.TransactionID.eq("002"), "TransactionAmt"] = "999999"
        changed.loc[changed.TransactionID.ge("004"), "card1"] = "future-only"
        changed["isFraud"] = 1
        changed["model_score"] = 0.99
        after, _ = compute_history(changed)
        history = FEATURE_COLUMNS + CONTEXT_COLUMNS
        before, after = before.set_index("TransactionID"), after.set_index("TransactionID")
        pd.testing.assert_frame_equal(before.loc[["000", "001", "002", "003"], history],
                                      after.loc[["000", "001", "002", "003"], history])
        self.assertNotIn("isFraud", after)
        self.assertNotIn("model_score", after)
        label_change = source.assign(isFraud=[0, 1] * 4, model_score=0.5)
        pd.testing.assert_frame_equal(compute_history(source)[0], compute_history(label_change)[0])

    def test_validation_events_update_later_history_without_changing_training(self):
        source = fixture_frame()
        before, _ = compute_history(source)
        source.loc[source.TransactionID.eq("002"), "TransactionAmt"] = "130"
        after, _ = compute_history(source)
        pd.testing.assert_frame_equal(before.loc[before.split.eq("train")], after.loc[after.split.eq("train")])
        changed = after.set_index("TransactionID").loc["004"]
        self.assertEqual(changed.card1_prior_24h_amount_sum, 190)
        self.assertEqual(changed.card1_prior_24h_count, 3)

    def test_row_reordering_and_prefix_replay_are_repeatable(self):
        source = fixture_frame()
        full, _ = compute_history(source)
        reordered, _ = compute_history(source.sample(frac=1, random_state=2006))
        pd.testing.assert_frame_equal(full, reordered)
        # Stop in the middle of an equal-time group: a peer must not affect earlier outputs.
        prefix, _ = compute_history(source.iloc[:3])
        pd.testing.assert_frame_equal(full.iloc[:3].reset_index(drop=True), prefix)

    def test_exact_sums_survive_expiring_large_values_and_zero_amounts(self):
        source = pd.DataFrame([
            ["a", 0, "1000000000000000", "A", "train"],
            ["b", 1, "0.001", "A", "train"],
            ["c", WINDOW + 1, "0", "A", "train"],
            ["d", 2 * WINDOW + 1, "0", "A", "train"],
        ], columns=fixture_frame().columns)
        result, _ = compute_history(source)
        self.assertEqual(result.loc[2, "card1_prior_24h_amount_sum"], 0.001)
        self.assertEqual(result.loc[2, "card1_prior_24h_amount_mean"], 0.001)
        self.assertEqual(result.loc[3, "card1_prior_24h_count"], 1)
        self.assertEqual(result.loc[3, "card1_prior_24h_amount_max"], 0)
        self.assertEqual(result.loc[3, "card1_prior_24h_amount_mean"], 0)

    def test_text_codes_preserve_leading_zeros_and_missing_token_cannot_collide(self):
        source = pd.DataFrame([
            ["01", 0, "10", "001", "train"], ["02", 1, "20", "1", "train"],
            ["03", 2, "30", "missing:", "train"], ["04", 3, "40", None, "train"],
            ["05", 4, "50", " 001 ", "train"], ["06", 5, "60", "missing:", "train"],
        ], columns=fixture_frame().columns)
        result, _ = compute_history(source)
        self.assertEqual(result.loc[1, "card1_prior_24h_count"], 0)
        self.assertEqual(result.loc[4, "card1_prior_24h_count"], 1)
        self.assertEqual(result.loc[4, "card1_prior_24h_amount_sum"], 10)
        self.assertEqual(result.loc[5, "card1_prior_24h_amount_sum"], 30)
        self.assertEqual(result.TransactionID.iloc[0], "01")

    def test_observation_period_flag_does_not_reset_at_validation_boundary(self):
        result, evidence = compute_history(fixture_frame())
        self.assertEqual(result.history_window_within_observed_period.tolist(), [0, 0, 1, 1, 1, 1, 1, 1])
        self.assertEqual(evidence["partitions"]["train"]["window_starts_before_observation_period"], 2)
        self.assertEqual(evidence["partitions"]["validation"]["window_starts_before_observation_period"], 0)

    def test_invalid_inputs_and_test_rows_are_rejected(self):
        for column, value in [("TransactionID", ""), ("TransactionAmt", "bad"), ("TransactionAmt", "inf"),
                              ("TransactionAmt", "-1"), ("TransactionAmt", None), ("TransactionDT", "bad"),
                              ("TransactionDT", "inf"), ("split", "test")]:
            changed = fixture_frame().astype(object)
            changed.loc[0, column] = value
            with self.subTest(column=column, value=value), self.assertRaises(ValueError):
                compute_history(changed)
        duplicated = pd.concat([fixture_frame(), fixture_frame().iloc[[0]]], ignore_index=True)
        with self.assertRaises(ValueError):
            compute_history(duplicated)
        with self.assertRaises(ValueError):
            compute_history(fixture_frame().iloc[:0])

    def test_random_small_fixture_matches_direct_filter_reference_and_detects_corruption(self):
        rng = np.random.default_rng(2006)
        source = pd.DataFrame({"TransactionID": [f"{i:04d}" for i in range(90)],
            "TransactionDT": rng.integers(0, 20, 90) * 10000,
            "TransactionAmt": [str(value) for value in rng.integers(0, 1000, 90) / 1000],
            "card1": rng.choice(["A", "B", "C", None], 90), "split": "train"})
        result, _ = compute_history(source)
        checked = check_against_reference(source, result)
        self.assertEqual(checked["rows_checked"], 90)
        self.assertEqual(checked["status"], "PASS")
        row = result.index[result.card1_group_available.eq(1)][0]
        result.loc[row, "card1_prior_24h_amount_sum"] += 1
        with self.assertRaises(ValueError):
            check_against_reference(source, result)


class HistoryIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.fixture = Path(cls.temporary.name)
        raw = cls.fixture / "raw"
        raw.mkdir()
        pd.DataFrame({"TransactionID": [f"{i:05d}" for i in range(60)], "isFraud": np.arange(60) % 2,
                      "TransactionAmt": [f"{i}.001" for i in range(60)], "TransactionDT": np.arange(60) * 9000,
                      "card1": [None if i % 5 == 0 else "A" for i in range(60)]}).to_csv(raw / "train_transaction.csv", index=False)
        (raw / "train_identity.csv").write_text("TransactionID\n00001\n00003\n", encoding="utf-8")
        result = subprocess.run([sys.executable, str(ANALYTICS / "split_data.py"), "--data-dir", str(raw),
            "--output", str(cls.fixture / "assignments.csv"), "--report", str(cls.fixture / "split.json")],
            capture_output=True, text=True, timeout=30)
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        shutil.copytree(self.fixture, self.root, dirs_exist_ok=True)
        self.raw = self.root / "raw"
        self.output, self.report = self.root / "history.csv", self.root / "history.json"

    def cli(self, *extra):
        return subprocess.run([sys.executable, str(ANALYTICS / "build_history.py"), "--data-dir", str(self.raw),
            "--assignments", str(self.root / "assignments.csv"), "--split-report", str(self.root / "split.json"),
            "--output", str(self.output), "--report", str(self.report), *extra], capture_output=True, text=True, timeout=30)

    def regenerate_split(self):
        result = subprocess.run([sys.executable, str(ANALYTICS / "split_data.py"), "--data-dir", str(self.raw),
            "--output", str(self.root / "assignments.csv"), "--report", str(self.root / "split.json")],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_end_to_end_cli_provenance_counts_and_repeatable_csv(self):
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["status"], "PASS")
        self.assertFalse(report["model_fitted"])
        self.assertFalse(report["test_performance_evaluated"])
        self.assertEqual(report["output_file"]["rows"], 51)
        self.assertEqual(report["partitions"]["train"]["rows"], 42)
        self.assertEqual(report["partitions"]["validation"]["rows"], 9)
        self.assertEqual(report["reference_check"]["rows_checked"], 51)
        self.assertTrue(all(report["integrity_checks"].values()))
        original = self.output.read_bytes()
        self.assertEqual(report["output_file"]["sha256"], hashlib.sha256(original).hexdigest())
        rows = pd.read_csv(self.output, dtype={"TransactionID": "string"})
        self.assertEqual(rows.TransactionID.iloc[0], "00000")
        self.assertEqual(list(rows.columns), OUTPUT_COLUMNS)
        self.assertNotIn("isFraud", rows)
        self.assertNotIn("test", rows["split"].unique())
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(original, self.output.read_bytes())

    def test_all_label_changes_and_test_feature_changes_leave_history_bytes_unchanged(self):
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        original = self.output.read_bytes()
        source = self.raw / "train_transaction.csv"
        frame = pd.read_csv(source, dtype="string")
        frame["isFraud"] = (1 - pd.to_numeric(frame["isFraud"])).astype("string")
        frame.loc[frame.TransactionID.ge("00051"), "card1"] = "changed-test-code"
        frame.loc[frame.TransactionID.ge("00051"), "TransactionAmt"] = "99999"
        frame.to_csv(source, index=False)
        self.regenerate_split()
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(original, self.output.read_bytes())

    def test_changed_or_missing_input_replaces_old_pass_and_invalidates_old_output(self):
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        original = self.output.read_bytes()
        with (self.root / "assignments.csv").open("a") as stream:
            stream.write("\n")
        result = self.cli()
        self.assertEqual(result.returncode, 1)
        failure = json.loads(self.report.read_text())
        self.assertEqual(failure["status"], "FAIL")
        self.assertIsNone(failure["output_file"])
        self.assertIn("Fingerprint mismatch", failure["error"])
        self.assertEqual(original, self.output.read_bytes())
        (self.root / "split.json").unlink()
        result = self.cli()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(self.report.read_text())["status"], "FAIL")

    def test_output_collisions_cannot_overwrite_inputs_or_each_other(self):
        for option, path in [("--output", self.raw / "train_transaction.csv"),
                             ("--report", self.root / "split.json"),
                             ("--output", self.root / "assignments.csv")]:
            original = path.read_bytes()
            result = self.cli(option, str(path))
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertEqual(original, path.read_bytes())
        result = self.cli("--report", str(self.output))
        self.assertEqual(result.returncode, 2)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
