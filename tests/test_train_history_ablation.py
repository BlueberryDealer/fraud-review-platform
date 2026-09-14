"""Offline checks for a matched expanded-model history ablation."""

import copy
from contextlib import redirect_stdout
import csv
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

ANALYTICS = Path(__file__).resolve().parents[1] / "analytics"
sys.path.insert(0, str(ANALYTICS))
from expanded_features import ExpandedPreprocessor, Partition
from train_expanded import fit_logistic
from train_history_ablation import HISTORY_COLUMNS, HistoryPreprocessor, attach_history, main
from train_logistic import CATEGORICAL, RAW_FEATURES


class HistoryPreprocessingTests(unittest.TestCase):
    def fixture(self):
        schema = {"numeric": ["a", "b"], "categorical": ["c"]}
        base = Partition(np.array(["01", "02", "03", "04"]), np.array([0, 1, 0, 1]),
                         np.array([[1, 2], [3, np.nan], [5, 2], [np.nan, 2]], dtype=np.float32),
                         np.array([[1], [2], [1], [0]], dtype=np.int32), np.array([1, 0, 1, 1], dtype=bool))
        # Deliberately simple already-transformed values for hand-calculated preprocessing.
        history = np.array([[0, 0, np.nan, np.nan], [1, 2, 3, 4], [2, 4, 5, 6], [3, 6, np.nan, np.nan]], dtype=np.float32)
        return attach_history(base, history), schema

    def test_base_encoded_columns_are_unchanged_and_history_is_appended(self):
        train, schema = self.fixture()
        base = ExpandedPreprocessor().fit(train, schema)
        expanded = HistoryPreprocessor().fit(train, schema)
        with patch("expanded_features.CHUNK_ROWS", 2):
            matrix = expanded.transform(train).toarray()
        np.testing.assert_array_equal(matrix[:, :base.width], base.transform(train).toarray())
        self.assertEqual(expanded.width, base.width + 6)
        np.testing.assert_array_equal(expanded.medians, [1.5, 3, 4, 5])
        np.testing.assert_array_equal(expanded.means, [1.5, 3, 4, 5])
        np.testing.assert_array_equal(expanded.missing_columns, [2, 3])
        np.testing.assert_array_equal(matrix[:, -2:], [[1, 1], [0, 0], [0, 0], [1, 1]])

    def test_validation_changes_cannot_change_fitted_statistics_or_training_encoding(self):
        train, schema = self.fixture()
        encoder = HistoryPreprocessor().fit(train, schema)
        before_matrix = encoder.transform(train).toarray()
        before = (encoder.medians.copy(), encoder.means.copy(), encoder.scales.copy(), encoder.missing_columns.copy())
        validation = copy.deepcopy(train)
        validation.target = 1 - validation.target
        validation.history_numeric = np.array([[999, 999, 999, 999]] * 4, dtype=np.float32)
        validation.categorical[:] = -1
        encoder.transform(validation)
        for actual, expected in zip((encoder.medians, encoder.means, encoder.scales, encoder.missing_columns), before):
            np.testing.assert_array_equal(actual, expected)
        np.testing.assert_array_equal(encoder.transform(train).toarray(), before_matrix)

    def test_invalid_or_all_missing_training_history_is_rejected(self):
        for value in (np.inf, -1, np.nan):
            train, schema = self.fixture()
            train.history_numeric[:, 0] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                HistoryPreprocessor().fit(train, schema)
        train, _ = self.fixture()
        with self.assertRaises(ValueError):
            attach_history(train, np.zeros((3, 4)))

    def test_only_four_declared_aggregates_enter_history_encoding(self):
        train, schema = self.fixture()
        encoder = HistoryPreprocessor().fit(train, schema)
        summary = encoder.summary(train, train)
        self.assertEqual(summary["history"]["raw_columns"], ["card1_prior_24h_count", "card1_prior_24h_amount_sum",
                                                             "card1_prior_24h_amount_mean", "card1_prior_24h_amount_max"])
        self.assertEqual(len(HISTORY_COLUMNS), 4)
        for name in ("isFraud", "split", "TransactionID", "card1_group_available", "history_window_within_observed_period"):
            self.assertNotIn(name, summary["history"]["numeric_statistics"])


class HistoryAblationIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.fixture = Path(cls.temporary.name)
        raw = cls.fixture / "raw"
        raw.mkdir()
        with (raw / "train_transaction.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=["TransactionID", "TransactionDT", "isFraud", *RAW_FEATURES, "C1", "V107"])
            writer.writeheader()
            for i in range(240):
                row = {name: "ordinary" for name in CATEGORICAL}
                row.update(TransactionID=f"{i:05d}", TransactionDT=i * 3600, isFraud=i % 2,
                           TransactionAmt=str(10 + i % 4), C1=(i % 2) * 10, V107=1)
                writer.writerow(row)
        with (raw / "train_identity.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=["TransactionID", "id_01", "DeviceType"])
            writer.writeheader()
            for i in reversed(range(240)):
                if i % 3:
                    writer.writerow({"TransactionID": f"{i:05d}", "id_01": -(i % 7), "DeviceType": "mobile" if i % 2 else "desktop"})
        common = ["--data-dir", str(raw), "--assignments", str(cls.fixture / "assignments.csv"), "--split-report", str(cls.fixture / "split.json")]
        commands = [
            ["split_data.py", "--data-dir", str(raw), "--output", str(cls.fixture / "assignments.csv"), "--report", str(cls.fixture / "split.json")],
            ["train_logistic.py", *common, "--report", str(cls.fixture / "logistic.json")],
            ["train_xgboost.py", *common, "--logistic-report", str(cls.fixture / "logistic.json"), "--report", str(cls.fixture / "xgboost.json")],
            ["profile_features.py", *common, "--report", str(cls.fixture / "audit.json")],
            ["train_expanded.py", *common, "--audit", str(cls.fixture / "audit.json"), "--logistic-report", str(cls.fixture / "logistic.json"),
             "--xgboost-report", str(cls.fixture / "xgboost.json"), "--report", str(cls.fixture / "expanded.json")],
            ["build_history.py", *common, "--output", str(cls.fixture / "history.csv"), "--report", str(cls.fixture / "history.json")],
        ]
        for script, *arguments in commands:
            result = subprocess.run([sys.executable, str(ANALYTICS / script), *arguments], capture_output=True, text=True, timeout=90)
            if result.returncode:
                raise AssertionError(result.stdout + result.stderr)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        shutil.copytree(self.fixture, self.root, dirs_exist_ok=True)
        self.report = self.root / "ablation.json"

    def arguments(self):
        return ["--data-dir", str(self.root / "raw"), "--assignments", str(self.root / "assignments.csv"),
                "--split-report", str(self.root / "split.json"), "--audit", str(self.root / "audit.json"),
                "--expanded-report", str(self.root / "expanded.json"), "--history-csv", str(self.root / "history.csv"),
                "--history-report", str(self.root / "history.json"), "--report", str(self.report)]

    def cli(self, *extra):
        return subprocess.run([sys.executable, str(ANALYTICS / "train_history_ablation.py"), *self.arguments(), *extra],
                              capture_output=True, text=True, timeout=90)

    def rewrite_history(self, frame):
        path = self.root / "history.csv"
        frame.to_csv(path, index=False)
        report_path = self.root / "history.json"
        report = json.loads(report_path.read_text())
        report["output_file"].update(sha256=hashlib.sha256(path.read_bytes()).hexdigest(), size_bytes=path.stat().st_size)
        report_path.write_text(json.dumps(report))

    def read_history(self):
        return pd.read_csv(self.root / "history.csv", dtype={"TransactionID": "string", "card1": "string"}, float_precision="round_trip")

    def assert_failed(self, message):
        result = self.cli()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["status"], "FAIL")
        self.assertIn(message, report["error"])
        self.assertNotIn("validation", report)

    def test_end_to_end_comparison_preserves_references_and_uses_same_budget(self):
        previous = {name: (self.root / name).read_bytes() for name in ("expanded.json", "history.json", "history.csv")}
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["status"], "PASS")
        self.assertFalse(report["test_performance_evaluated"])
        self.assertEqual(report["history_verification"]["status"], "PASS")
        self.assertEqual(report["preprocessing"]["base_reference_compatibility"], "PASS")
        self.assertEqual(report["preprocessing"]["history_encoded_feature_count"], 6)
        self.assertEqual(report["feature_set"]["source_feature_count"], 15)
        self.assertEqual(report["feature_set"]["combined_input_field_count"], 19)
        self.assertEqual(report["validation"]["rows"], 36)
        self.assertTrue(report["models"]["logistic"]["converged"])
        self.assertEqual(report["models"]["xgboost"]["completed_rounds"], 300)
        for model in ("logistic", "xgboost"):
            current = report["validation"][f"{model}_with_history"]
            baseline = report["validation"][f"{model}_without_history_from_reference"]
            self.assertEqual(current["at_top_1_percent"]["alert_count"], baseline["at_top_1_percent"]["alert_count"])
            self.assertAlmostEqual(report["differences"][f"{model}_history_minus_no_history"]["average_precision"],
                                   current["average_precision"] - baseline["average_precision"])
        for name, before in previous.items():
            self.assertEqual((self.root / name).read_bytes(), before)

    def test_changed_history_bytes_replace_stale_pass(self):
        self.report.write_text('{"status":"PASS","stale":true}')
        with (self.root / "history.csv").open("a") as stream:
            stream.write("\n")
        self.assert_failed("Fingerprint mismatch")
        self.assertNotIn("stale", json.loads(self.report.read_text()))

    def test_duplicate_or_unknown_history_ids_are_rejected_even_with_updated_hash(self):
        for value in ("00001", "unknown-id"):
            with self.subTest(value=value):
                frame = self.read_history()
                frame.loc[0, "TransactionID"] = value
                self.rewrite_history(frame)
                self.assert_failed("duplicate" if value == "00001" else "IDs must match")
                shutil.copyfile(self.fixture / "history.csv", self.root / "history.csv")
                shutil.copyfile(self.fixture / "history.json", self.root / "history.json")

    def test_source_context_and_equal_time_history_are_rejected_after_rehash(self):
        frame = self.read_history()
        frame.loc[1, "TransactionAmt"] += 1
        self.rewrite_history(frame)
        self.assert_failed("source context differs")
        frame.loc[1, "TransactionAmt"] -= 1
        frame.loc[1, "card1_prior_24h_last_DT"] = frame.loc[1, "TransactionDT"]
        self.rewrite_history(frame)
        self.assert_failed("equal-time")

    def test_expanded_preprocessing_configuration_and_policy_mismatches_fail(self):
        path = self.root / "expanded.json"
        original = json.loads(path.read_text())
        changes = [(["alert_policy", "fraction"], 0.02), (["models", "xgboost", "parameters", "max_depth"], 9),
                   (["preprocessing", "numeric_statistics", "TransactionAmt", "median"], 999)]
        for keys, value in changes:
            altered = copy.deepcopy(original)
            node = altered
            for key in keys[:-1]:
                node = node[key]
            node[keys[-1]] = value
            path.write_text(json.dumps(altered))
            with self.subTest(keys=keys):
                result = self.cli()
                self.assertEqual(result.returncode, 1)
                self.assertEqual(json.loads(self.report.read_text())["status"], "FAIL")

    def test_failed_history_report_or_changed_window_policy_is_rejected(self):
        path = self.root / "history.json"
        original = json.loads(path.read_text())
        for status, window in (("FAIL", 86400), ("PASS", 172800)):
            report = copy.deepcopy(original)
            report["status"] = status
            report["policy"]["window_TransactionDT_units"] = window
            path.write_text(json.dumps(report))
            self.assert_failed("construction report" if status == "FAIL" else "policy differs")

    def test_report_path_cannot_overwrite_history_or_expanded_inputs(self):
        for name in ("history.csv", "history.json", "expanded.json", "assignments.csv"):
            path = self.root / name
            before = path.read_bytes()
            result = self.cli("--report", str(path))
            self.assertEqual(result.returncode, 2)
            self.assertEqual(before, path.read_bytes())

    def test_second_model_failure_marks_overall_fail_and_preserves_first_result(self):
        with patch("sys.argv", ["train_history_ablation.py", *self.arguments()]), \
                patch("train_history_ablation.expanded.fit_logistic", wraps=fit_logistic) as logistic_fit, \
                patch("train_history_ablation.fit_booster", side_effect=MemoryError("simulated allocation failure")) as boosted_fit, \
                redirect_stdout(io.StringIO()), patch("sys.stderr", new=io.StringIO()):
            code = main()
        self.assertEqual(code, 1)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["status"], "FAIL")
        self.assertEqual(report["models"]["logistic"]["status"], "PASS")
        self.assertNotIn("xgboost_with_history", report["validation"])
        self.assertIs(logistic_fit.call_args.args[0], boosted_fit.call_args.args[0])
        self.assertIs(logistic_fit.call_args.args[1], boosted_fit.call_args.args[1])
        self.assertEqual(logistic_fit.call_args.args[0].shape[0], 168)


if __name__ == "__main__":
    unittest.main()
