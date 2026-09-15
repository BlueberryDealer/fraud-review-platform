"""Verify raw native scoring, saved artifacts and export failure handling."""

import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import numpy as np
import pandas as pd
import xgboost as xgb

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analytics"))
sys.path.insert(0, str(ROOT / "src"))

from expanded_features import ExpandedPreprocessor, load_partition
from export_native_scoring import (
    KIND, compile_rules, create_manifest, verify_validation,
)
from train_categorical_search import (
    NativeEncoding, NativeIterator, native_predict, CAT_PARAMETERS,
)
from train_xgboost import PARAMETERS
from split_data import atomic_json
import fraud_scoring_native as runtime


class NativeExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.fixture = Path(cls.temporary.name)
        raw = cls.fixture / "raw"
        raw.mkdir()

        transactions = []
        identities = []
        records = {}
        for index in range(160):
            identifier = f"{index:05d}"
            code = "001" if index % 10 < 5 else (
                "1" if index % 10 < 9 else "rare"
            )
            if index == 0:
                code = None
            if index == 120:
                code = "unseen"
            kind = None if index == 121 else ("yes" if index % 2 else "no")
            fields = {
                "TransactionAmt": 10 + index % 11,
                "value": None if index % 13 == 0 else index / 10,
                "code": code,
                "kind": kind,
            }
            transactions.append({
                "TransactionID": identifier,
                "isFraud": int(5 <= index % 10 < 9),
                **fields,
            })
            present = index % 3 != 0
            if present:
                identities.append({"TransactionID": identifier})
            records[identifier] = {
                "TransactionID": identifier,
                "transaction": fields,
                "identity": {} if present else None,
            }

        transactions.append({
            "TransactionID": "future",
            "isFraud": 0,
            "TransactionAmt": "invalid-test-only",
            "value": "invalid-test-only",
            "code": "test-only",
            "kind": "test-only",
        })
        pd.DataFrame(transactions).to_csv(
            raw / "train_transaction.csv", index=False
        )
        pd.DataFrame(identities).to_csv(raw / "train_identity.csv", index=False)

        cls.schema = {
            "numeric": ["TransactionAmt", "value"],
            "categorical": ["code", "kind"],
            "source_columns": {
                "transaction": ["TransactionAmt", "value", "code", "kind"],
                "identity": [],
            },
            "excluded": {},
        }
        vocabulary = {"code": {}, "kind": {}}
        cls.train = load_partition(
            raw, [f"{i:05d}" for i in range(120)],
            cls.schema, vocabulary, fitting=True,
        )
        cls.validation = load_partition(
            raw, [f"{i:05d}" for i in range(120, 160)],
            cls.schema, vocabulary, fitting=False,
        )
        preprocessing = ExpandedPreprocessor().fit(cls.train, cls.schema)
        cls.encoding = NativeEncoding.fit(preprocessing, cls.train, "pooled")
        cls.research = {
            **cls.encoding.rules, "training_vocabulary": vocabulary
        }
        cls.records = [records[identifier] for identifier in cls.validation.ids]

        matrix = xgb.QuantileDMatrix(
            NativeIterator(cls.train, cls.encoding),
            max_bin=32, enable_categorical=True, nthread=1,
        )
        booster = xgb.train({
            **PARAMETERS, **CAT_PARAMETERS,
            "max_depth": 2, "min_child_weight": 1, "max_bin": 32,
            "base_score": float(cls.train.target.mean()),
        }, matrix, num_boost_round=5)
        cls.expected = native_predict(booster, cls.validation, cls.encoding)

        bundle = cls.fixture / "bundle"
        bundle.mkdir()
        booster.save_model(bundle / "model.ubj")
        atomic_json(compile_rules(cls.research), bundle / "preprocessing.json")
        atomic_json([cls.records[0]], bundle / "synthetic-request.json")
        create_manifest(bundle, 5, {"candidate": "synthetic_fixture"})

    def setUp(self):
        self.case = tempfile.TemporaryDirectory()
        self.addCleanup(self.case.cleanup)
        self.root = Path(self.case.name) / "case"
        shutil.copytree(self.fixture, self.root)
        self.bundle = self.root / "bundle"

    def model(self):
        booster = xgb.Booster(params={"nthread": 1})
        booster.load_model(self.bundle / "model.ubj")
        return booster

    def test_raw_encoding_and_all_validation_predictions_match(self):
        scorer = runtime.Scorer(self.bundle)
        ids, actual = scorer.encode(self.records)
        expected = self.encoding.block(self.validation, 0, len(self.records))
        self.assertEqual(ids, list(self.validation.ids))
        np.testing.assert_array_equal(actual, expected)
        verification, metrics = verify_validation(
            self.root / "raw", self.validation, self.schema,
            self.encoding, scorer, self.model(), self.expected,
        )
        self.assertEqual(verification["rows_checked"], 40)
        self.assertTrue(verification["saved_search_predictions_exactly_equal"])
        self.assertTrue(np.isfinite(metrics["average_precision"]))

    def test_leading_zeros_unknown_missing_batching_and_order(self):
        scorer = runtime.Scorer(self.bundle)
        left = copy.deepcopy(self.records[2])
        right = copy.deepcopy(left)
        left["TransactionID"] = "left"
        right["TransactionID"] = "right"
        left["transaction"]["code"] = "001"
        right["transaction"]["code"] = "1"
        _, encoded = scorer.encode([left, right])
        position = scorer.rules["categories"]["code"]["column_index"]
        self.assertNotEqual(encoded[0, position], encoded[1, position])
        _, encoded = scorer.encode(self.records[:2])
        self.assertTrue(np.isnan(encoded[0, position]))
        kind_position = scorer.rules["categories"]["kind"]["column_index"]
        self.assertTrue(np.isnan(encoded[1, kind_position]))

        full = scorer.score(self.records)
        batched = [
            item for start in range(0, len(self.records), 7)
            for item in scorer.score(self.records[start:start + 7])
        ]
        self.assertEqual(full, batched)
        self.assertEqual(full[::-1], scorer.score(self.records[::-1]))

    def test_malformed_requests_are_rejected(self):
        scorer = runtime.Scorer(self.bundle)
        examples = []
        record = copy.deepcopy(self.records[0])
        record["transaction"].pop("code")
        examples.append([record])
        record = copy.deepcopy(self.records[0])
        record["transaction"]["isFraud"] = 1
        examples.append([record])
        for column, value in (
            ("TransactionAmt", -1),
            ("TransactionAmt", True),
            ("TransactionAmt", float("inf")),
            ("code", 123),
        ):
            record = copy.deepcopy(self.records[0])
            record["transaction"][column] = value
            examples.append([record])
        examples.extend([[], [self.records[0], self.records[0]]])
        for records in examples:
            with self.subTest(records=records), self.assertRaises(ValueError):
                scorer.score(records)

    def test_changed_artifact_bytes_are_rejected(self):
        for name in ("model.ubj", "preprocessing.json", "synthetic-request.json"):
            with self.subTest(name=name):
                path = self.bundle / name
                original = path.read_bytes()
                try:
                    path.write_bytes(original + b" ")
                    with self.assertRaises(ValueError):
                        runtime.Scorer(self.bundle)
                finally:
                    path.write_bytes(original)

    def test_invalid_rules_are_rejected_even_after_rehash(self):
        path = self.bundle / "preprocessing.json"
        rules = runtime.read_json(path)
        rules["scales"][0] = 0
        atomic_json(rules, path)
        create_manifest(self.bundle, 5, {"candidate": "synthetic_fixture"})
        with self.assertRaises(ValueError):
            runtime.Scorer(self.bundle)

    def test_runtime_environment_and_duplicate_json_keys_are_rejected(self):
        path = self.bundle / "manifest.json"
        manifest = runtime.read_json(path)
        manifest["runtime_environment"]["numpy"] = "incompatible"
        atomic_json(manifest, path)
        with self.assertRaises(ValueError):
            runtime.Scorer(self.bundle)
        duplicate = self.root / "duplicate.json"
        duplicate.write_text('{"x":1,"x":2}', encoding="utf-8")
        with self.assertRaises(ValueError):
            runtime.read_json(duplicate)

    def test_inconsistent_saved_predictions_are_rejected(self):
        expected = self.expected.astype(np.float64).copy()
        expected[0] = 0 if expected[0] != 0 else 1
        with self.assertRaises(ValueError):
            verify_validation(
                self.root / "raw", self.validation, self.schema,
                self.encoding, runtime.Scorer(self.bundle),
                self.model(), expected,
            )

    def test_standalone_runtime_needs_no_analytics(self):
        isolated = self.root / "isolated"
        isolated.mkdir()
        for name in runtime.runtime_files():
            shutil.copyfile(ROOT / "src" / name, isolated / name)
        environment = dict(os.environ)
        environment["PYTHONPATH"] = ""
        result = subprocess.run(
            [
                sys.executable, str(isolated / "fraud_scoring_native.py"),
                "--bundle", str(self.bundle),
                "--input", str(self.bundle / "synthetic-request.json"),
            ],
            cwd=isolated, env=environment,
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(len(output), 1)
        self.assertNotIn("isFraud", output[0])

    def test_failed_export_replaces_stale_pass_without_publication(self):
        report = self.root / "export.json"
        output = self.root / "new-bundle"
        atomic_json({"kind": KIND, "status": "PASS", "stale": True}, report)
        result = subprocess.run(
            [
                sys.executable, str(ROOT / "analytics/export_native_scoring.py"),
                "--data-dir", str(self.root / "missing"),
                "--output", str(output), "--report", str(report),
            ],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        evidence = runtime.read_json(report)
        self.assertEqual(evidence["status"], "FAIL")
        self.assertNotIn("stale", evidence)
        self.assertFalse(output.exists())

    def test_existing_bundle_is_protected(self):
        before = (self.bundle / "model.ubj").read_bytes()
        result = subprocess.run(
            [
                sys.executable, str(ROOT / "analytics/export_native_scoring.py"),
                "--output", str(self.bundle),
                "--report", str(self.root / "export.json"),
            ],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 2)
        self.assertEqual(before, (self.bundle / "model.ubj").read_bytes())


if __name__ == "__main__":
    unittest.main()