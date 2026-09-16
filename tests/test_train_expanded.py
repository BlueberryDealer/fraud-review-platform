"""Offline checks for joined, training-only expanded model comparisons."""

import copy
from contextlib import redirect_stdout
import csv
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import warnings

import numpy as np
import pandas as pd
from scipy import sparse
from sklearn.exceptions import ConvergenceWarning

ANALYTICS = Path(__file__).resolve().parents[1] / "analytics"
sys.path.insert(0, str(ANALYTICS))
from expanded_features import (ExpandedPreprocessor, Partition, check_audit, load_expanded,
                                load_partition, numeric_values)
from train_expanded import check_references, fit_logistic, main
from train_logistic import CATEGORICAL, RAW_FEATURES, build_pipeline
from train_xgboost import dense_batch


class PreprocessingTests(unittest.TestCase):
    def test_training_medians_scaling_and_indicators_against_hand_calculation(self):
        schema = {"numeric": ["a", "b"], "categorical": ["c"]}
        train = Partition(np.array(["001", "002", "003", "004"]), np.array([0, 1, 0, 1]),
                          np.array([[1, 2], [3, np.nan], [5, 2], [np.nan, 2]], dtype=np.float32),
                          np.array([[1], [2], [1], [0]], dtype=np.int32), np.array([1, 0, 1, 1], dtype=bool))
        preprocessing = ExpandedPreprocessor().fit(train, schema)
        np.testing.assert_array_equal(preprocessing.medians, [3, 2])
        np.testing.assert_array_equal(preprocessing.means, [3, 2])
        np.testing.assert_allclose(preprocessing.scales, [np.sqrt(2), 1])
        np.testing.assert_array_equal(preprocessing.missing_columns, [0, 1])
        with patch("expanded_features.CHUNK_ROWS", 2):
            matrix = preprocessing.transform(train)
        expected = np.array([[-np.sqrt(2), 0, 0, 0, 1], [0, 0, 0, 1, 0],
                             [np.sqrt(2), 0, 0, 0, 1], [0, 0, 1, 0, 1]])
        np.testing.assert_allclose(matrix.toarray()[:, :5], expected)
        self.assertEqual(matrix.dtype, np.float64)
        self.assertTrue(sparse.isspmatrix_csr(matrix))

    def test_validation_cannot_change_preprocessing_and_unknowns_use_training_groups(self):
        schema = {"numeric": ["a"], "categorical": ["c"]}
        train = Partition(np.array([str(i) for i in range(61)]), np.arange(61) % 2,
                          np.arange(61, dtype=np.float32).reshape(-1, 1),
                          np.array([1] * 30 + [2] * 30 + [3], dtype=np.int32).reshape(-1, 1), np.ones(61, bool))
        processor = ExpandedPreprocessor().fit(train, schema)
        snapshot = (processor.medians.copy(), processor.means.copy(), processor.scales.copy(),
                    processor.encoder.categories_[0].copy())
        validation = Partition(np.array(["v1", "v2"]), np.array([0, 1]),
                               np.array([[np.nan], [999]], dtype=np.float32),
                               np.array([[-1], [3]], dtype=np.int32), np.array([0, 1], bool))
        encoded = processor.transform(validation).toarray()
        np.testing.assert_array_equal(encoded[0, 2:], encoded[1, 2:])  # unseen maps to training infrequent category
        self.assertEqual(encoded[0, 0], 0)  # training median, no new indicator from validation-only missingness
        self.assertEqual(len(processor.missing_columns), 0)
        for before, after in zip(snapshot, (processor.medians, processor.means, processor.scales, processor.encoder.categories_[0])):
            np.testing.assert_array_equal(before, after)

    def test_numeric_transform_preserves_sign_and_rejects_invalid_tokens(self):
        actual = numeric_values(pd.Series(["-10", "0", "10", "", None]), "id_01")
        np.testing.assert_allclose(actual[:3], [-np.log(11), 0, np.log(11)], rtol=1e-6)
        self.assertTrue(np.isnan(actual[3:]).all())
        self.assertEqual(actual.dtype, np.float32)
        for value in ("broken", "inf", "-inf"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                numeric_values(pd.Series([value]), "V1")
        with self.assertRaises(ValueError):
            numeric_values(pd.Series(["-1"]), "TransactionAmt")

    def test_encoded_batch_zeros_remain_observed_for_xgboost(self):
        matrix = sparse.csr_matrix([[0., 1., 0.], [0., 0., 1.]])
        block = dense_batch(matrix, 0, 2)
        np.testing.assert_array_equal(block, matrix.toarray())
        self.assertEqual(block.dtype, np.float32)
        self.assertTrue(np.isfinite(block).all())

    def test_logistic_nonconvergence_is_a_failure(self):
        def nonconverged(*args, **kwargs):
            warnings.warn("deliberate convergence failure", ConvergenceWarning)
        classifier_type = type(build_pipeline().named_steps["classifier"])
        with patch.object(classifier_type, "fit", side_effect=nonconverged), self.assertRaises(ConvergenceWarning):
            fit_logistic(sparse.csr_matrix([[0.], [1.]]), np.array([0, 1]))


class ExpandedIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture_temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.fixture_temp.cleanup)
        cls.fixture = Path(cls.fixture_temp.name)
        raw = cls.fixture / "raw"
        raw.mkdir()
        with (raw / "train_transaction.csv").open("w", newline="", encoding="utf-8") as stream:
            fields = ["TransactionID", "TransactionDT", "isFraud", *RAW_FEATURES, "C1", "V1", "V107", "M1"]
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            for i in range(240):
                row = {column: "ordinary" for column in CATEGORICAL}
                row.update(TransactionID=f"{i:05d}", TransactionDT=10 * i, isFraud=i % 2,
                           TransactionAmt=10, C1=(10 if i % 2 else 0) if i < 204 else "test-only-invalid",
                           V1=(i % 5) - 3 if i % 7 else "", V107=1, M1="T" if i % 3 else "F")
                writer.writerow(row)
        with (raw / "train_identity.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=["TransactionID", "id_01", "id_02", "id_12", "DeviceType", "DeviceInfo"])
            writer.writeheader()
            for i in reversed(range(240)):
                if i % 3:
                    writer.writerow({"TransactionID": f"{i:05d}", "id_01": -10, "id_02": i % 11,
                                     "id_12": "Found" if i % 2 else "Unknown", "DeviceType": "mobile" if i % 2 else "desktop",
                                     "DeviceInfo": f"device-{i % 9}" if i % 5 else ""})
        common = ["--data-dir", str(raw), "--assignments", str(cls.fixture / "assignments.csv"),
                  "--split-report", str(cls.fixture / "split.json")]
        commands = [
            ["split_data.py", "--data-dir", str(raw), "--output", str(cls.fixture / "assignments.csv"), "--report", str(cls.fixture / "split.json")],
            ["train_logistic.py", *common, "--report", str(cls.fixture / "logistic.json")],
            ["train_xgboost.py", *common, "--logistic-report", str(cls.fixture / "logistic.json"), "--report", str(cls.fixture / "xgboost.json")],
            ["profile_features.py", *common, "--report", str(cls.fixture / "audit.json")],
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
        self.raw = self.root / "raw"
        # Reports record source filenames/hashes, not fixture root; copying changes no input bytes.
        self.report = self.root / "expanded.json"

    def cli(self, *extra):
        return subprocess.run([sys.executable, str(ANALYTICS / "train_expanded.py"),
            "--data-dir", str(self.raw), "--assignments", str(self.root / "assignments.csv"),
            "--split-report", str(self.root / "split.json"), "--audit", str(self.root / "audit.json"),
            "--logistic-report", str(self.root / "logistic.json"), "--xgboost-report", str(self.root / "xgboost.json"),
            "--report", str(self.report), *extra], capture_output=True, text=True, timeout=90)

    def load(self):
        with redirect_stdout(io.StringIO()):
            return load_expanded(self.raw, self.root / "assignments.csv", self.root / "split.json", self.root / "audit.json")

    def test_end_to_end_matched_comparison_and_failed_rerun_replaces_pass(self):
        references = {path: path.read_bytes() for path in (self.root / "logistic.json", self.root / "xgboost.json", self.root / "audit.json")}
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["feature_set"]["raw_feature_count"], 20)
        self.assertEqual(report["feature_set"]["excluded"], {"V107": "exclude_constant_in_training"})
        self.assertFalse(report["test_performance_evaluated"])
        self.assertEqual(report["models"]["xgboost"]["completed_rounds"], 300)
        self.assertTrue(report["models"]["logistic"]["converged"])
        self.assertEqual(report["validation"]["rows"], 36)
        for model in ("logistic_expanded", "xgboost_expanded"):
            self.assertGreater(report["validation"][model]["average_precision"], report["validation"]["dummy"]["average_precision"])
            self.assertEqual(report["validation"][model]["at_top_1_percent"]["alert_count"], 1)
        for path, original in references.items():
            self.assertEqual(path.read_bytes(), original)
        with (self.root / "assignments.csv").open("a") as stream:
            stream.write("\n")
        result = self.cli()
        self.assertEqual(result.returncode, 1)
        failure = json.loads(self.report.read_text())
        self.assertEqual(failure["status"], "FAIL")
        self.assertNotIn("validation", failure)
        self.assertIn("Fingerprint mismatch", failure["error"])

    def test_identity_left_join_preserves_unmatched_and_exact_ids(self):
        train, validation, schema, _ = self.load()
        self.assertEqual(len(train.ids), 168)
        self.assertEqual(train.ids[0], "00000")
        lookup = {value: i for i, value in enumerate(train.ids)}
        first, second = lookup["00000"], lookup["00001"]
        self.assertFalse(train.identity_present[first])
        self.assertTrue(train.identity_present[second])
        self.assertEqual(int(train.identity_present.sum()), 112)
        numeric_index = schema["numeric"].index("id_01")
        self.assertTrue(np.isnan(train.numeric[first, numeric_index]))
        self.assertAlmostEqual(float(train.numeric[second, numeric_index]), -np.log(11), places=6)
        self.assertEqual(len(validation.ids), 36)
        for column in ("isFraud", "TransactionDT", "TransactionID", "V107"):
            self.assertNotIn(column, schema["numeric"] + schema["categorical"])

    def test_heldout_values_and_labels_cannot_change_training_arrays_or_vocabulary(self):
        train, validation, schema, _ = self.load()
        vocab = {name: {} for name in schema["categorical"]}
        before = load_partition(self.raw, train.ids, schema, vocab, fitting=True)
        vocabulary_before = copy.deepcopy(vocab)
        path = self.raw / "train_transaction.csv"
        frame = pd.read_csv(path, dtype="string")
        heldout = ~frame.TransactionID.isin(train.ids)
        frame.loc[heldout, "C1"] = "9999"
        frame.loc[heldout, "ProductCD"] = "heldout-only-category"
        frame.loc[heldout, "isFraud"] = (1 - pd.to_numeric(frame.loc[heldout, "isFraud"])).astype("string")
        frame.to_csv(path, index=False)
        changed_vocab = {name: {} for name in schema["categorical"]}
        after = load_partition(self.raw, train.ids, schema, changed_vocab, fitting=True)
        for name in ("target", "numeric", "categorical", "identity_present"):
            np.testing.assert_array_equal(getattr(before, name), getattr(after, name))
        self.assertEqual(vocabulary_before, changed_vocab)
        loaded_validation = load_partition(self.raw, validation.ids, schema, changed_vocab, fitting=False)
        self.assertEqual(vocabulary_before, changed_vocab)
        self.assertTrue((loaded_validation.categorical[:, schema["categorical"].index("ProductCD")] == -1).all())

    def test_source_row_order_does_not_change_canonical_features(self):
        train, _, schema, _ = self.load()
        vocab_before = {name: {} for name in schema["categorical"]}
        before = load_partition(self.raw, train.ids, schema, vocab_before, fitting=True)
        for filename in ("train_transaction.csv", "train_identity.csv"):
            path = self.raw / filename
            frame = pd.read_csv(path, dtype="string")
            frame.iloc[::-1].to_csv(path, index=False)
        vocab_after = {name: {} for name in schema["categorical"]}
        after = load_partition(self.raw, train.ids, schema, vocab_after, fitting=True)
        self.assertEqual(vocab_before, vocab_after)
        for name in ("numeric", "categorical", "target", "identity_present"):
            np.testing.assert_array_equal(getattr(before, name), getattr(after, name))

    def test_audit_roles_exclusions_and_review_flags_are_checked(self):
        audit = json.loads((self.root / "audit.json").read_text())
        changes = [(["feature_review_required"], True), (["heldout_feature_values_profiled"], True),
                   (["sources", "transaction", "features", "V107", "decision"], "candidate"),
                   (["sources", "transaction", "features", "C1", "kind"], "categorical"),
                   (["implementation_sha256", "profile_features.py"], "0" * 64)]
        for keys, value in changes:
            altered = copy.deepcopy(audit)
            node = altered
            for key in keys[:-1]:
                node = node[key]
            node[keys[-1]] = value
            with self.subTest(keys=keys), self.assertRaises(ValueError):
                check_audit(altered, audit["provenance"], self.raw, 168)
        altered = copy.deepcopy(audit)
        altered["sources"]["transaction"]["features"]["isFraud"] = altered["sources"]["transaction"]["features"]["C1"]
        with self.assertRaises(ValueError):
            check_audit(altered, audit["provenance"], self.raw, 168)

    def test_reference_policy_and_provenance_mismatches_are_rejected(self):
        train, validation, _, provenance = self.load()
        logistic = json.loads((self.root / "logistic.json").read_text())
        boosted = json.loads((self.root / "xgboost.json").read_text())
        for keys, value in [(["alert_policy", "fraction"], 0.02), (["provenance", "split_report_sha256"], "bad"),
                            (["test_performance_evaluated"], True), (["model", "parameters", "max_depth"], 9)]:
            altered = copy.deepcopy(boosted)
            node = altered
            for key in keys[:-1]:
                node = node[key]
            node[keys[-1]] = value
            with self.subTest(keys=keys), self.assertRaises(ValueError):
                check_references(logistic, altered, self.root / "logistic.json", provenance, train.target, validation.target)

    def test_output_cannot_overwrite_inputs_or_prior_evidence(self):
        for path in (self.raw / "train_transaction.csv", self.root / "audit.json", self.root / "logistic.json", self.root / "xgboost.json"):
            original = path.read_bytes()
            result = self.cli("--report", str(path))
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertEqual(original, path.read_bytes())

    def test_second_model_failure_preserves_completed_logistic_and_marks_overall_fail(self):
        arguments = ["train_expanded.py", "--data-dir", str(self.raw),
                     "--assignments", str(self.root / "assignments.csv"), "--split-report", str(self.root / "split.json"),
                     "--audit", str(self.root / "audit.json"), "--logistic-report", str(self.root / "logistic.json"),
                     "--xgboost-report", str(self.root / "xgboost.json"), "--report", str(self.report)]
        self.report.write_text('{"status":"PASS","stale":true}')
        with patch("sys.argv", arguments), redirect_stdout(io.StringIO()), \
                patch("train_expanded.fit_logistic", wraps=fit_logistic) as logistic_fit, \
                patch("train_expanded.fit_booster", side_effect=MemoryError("simulated fit allocation failure")) as boosted_fit, \
                patch("sys.stderr", new=io.StringIO()):
            code = main()
        self.assertEqual(code, 1)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["status"], "FAIL")
        self.assertNotIn("stale", report)
        self.assertEqual(report["models"]["logistic"]["status"], "PASS")
        self.assertNotIn("xgboost_expanded", report["validation"])
        self.assertIn("MemoryError", report["error"])
        self.assertIs(logistic_fit.call_args.args[0], boosted_fit.call_args.args[0])
        self.assertIs(logistic_fit.call_args.args[1], boosted_fit.call_args.args[1])
        self.assertEqual(logistic_fit.call_args.args[0].shape[0], 168)


if __name__ == "__main__":
    unittest.main()
