"""Synthetic checks for native category mappings, fitting and failure handling."""

import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
import xgboost as xgb

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analytics"))

from expanded_features import ExpandedPreprocessor, Partition, load_partition
from train_categorical_search import (
    KIND, CAT_PARAMETERS, NativeEncoding, NativeIterator,
    fit_candidate, native_predict,
)
from train_xgboost import PARAMETERS


def fixture():
    rows = 160
    index = np.arange(rows)
    numeric = np.column_stack([
        (index % 7).astype(np.float32),
        (index / 100).astype(np.float32),
    ])
    numeric[index % 13 == 0, 1] = np.nan
    categorical = np.column_stack([
        np.repeat([1, 2, 3], [80, 60, 20]),
        np.tile([1, 2], rows // 2),
    ]).astype(np.int32)
    categorical[0, 0] = 0
    train = Partition(
        np.array([f"train-{i}" for i in index], dtype=object),
        (categorical[:, 0] == 2).astype(np.int8),
        numeric, categorical, index % 3 != 0,
    )
    selected = np.array([0, 80, 140, 1, 81, 141])
    validation = Partition(
        np.array([f"validation-{i}" for i in range(len(selected))], dtype=object),
        train.target[selected].copy(),
        train.numeric[selected].copy(),
        train.categorical[selected].copy(),
        train.identity_present[selected].copy(),
    )
    validation.categorical[0, 0] = -1
    validation.categorical[1, 1] = 0

    schema = {
        "numeric": ["amount", "value"],
        "categorical": ["code", "kind"],
        "source_columns": {
            "transaction": ["amount", "value", "code", "kind"],
            "identity": [],
        },
        "excluded": {},
    }
    return train, validation, schema


def subset(partition, order):
    return Partition(
        partition.ids[order], partition.target[order],
        partition.numeric[order], partition.categorical[order],
        partition.identity_present[order],
    )


class EncodingTests(unittest.TestCase):
    def setUp(self):
        self.train, self.validation, self.schema = fixture()
        self.preprocessing = ExpandedPreprocessor().fit(self.train, self.schema)

    def test_pooling_matches_fitted_groups_and_unpooled_retains_distinctions(self):
        pooled = NativeEncoding.fit(self.preprocessing, self.train, "pooled")
        full = NativeEncoding.fit(self.preprocessing, self.train, "unpooled")
        # Missing code 0 and rare code 3 share the fitted infrequent group.
        self.assertEqual(pooled.maps[0][0], pooled.maps[0][3])
        self.assertNotEqual(full.maps[0][0], full.maps[0][3])
        self.assertNotEqual(pooled.maps[0][1], pooled.maps[0][2])
        self.assertEqual(pooled.feature_types[-2:], ["c", "c"])

    def test_numeric_prefix_exactly_matches_existing_preprocessing(self):
        for mode in ("pooled", "unpooled"):
            with self.subTest(mode=mode):
                encoding = NativeEncoding.fit(self.preprocessing, self.train, mode)
                actual = encoding.block(self.validation, 0, len(self.validation.ids))
                expected = self.preprocessing.block(
                    self.validation, 0, len(self.validation.ids)
                ).toarray().astype(np.float32)
                np.testing.assert_array_equal(
                    actual[:, :encoding.prefix_width],
                    expected[:, :encoding.prefix_width],
                )

    def test_unknown_and_unobserved_missing_categories_become_nan(self):
        for mode in ("pooled", "unpooled"):
            encoding = NativeEncoding.fit(self.preprocessing, self.train, mode)
            actual = encoding.block(self.validation, 0, len(self.validation.ids))
            self.assertTrue(np.isnan(actual[0, encoding.prefix_width]))
            self.assertTrue(np.isnan(actual[1, encoding.prefix_width + 1]))
            self.assertTrue(np.isfinite(
                encoding.block(self.train, 0, len(self.train.ids))
            ).all())

    def test_rules_ignore_labels_and_are_repeatable_after_training_reordering(self):
        original = NativeEncoding.fit(self.preprocessing, self.train, "pooled")
        changed = copy.deepcopy(self.train)
        changed.target = 1 - changed.target
        changed = subset(changed, np.arange(len(changed.ids))[::-1])
        fitted = ExpandedPreprocessor().fit(changed, self.schema)
        replay = NativeEncoding.fit(fitted, changed, "pooled")
        self.assertEqual(original.rules, replay.rules)

        before = json.dumps(original.rules, sort_keys=True)
        validation = copy.deepcopy(self.validation)
        validation.target = 1 - validation.target
        validation.numeric += 100
        original.block(validation, 0, len(validation.ids))
        self.assertEqual(before, json.dumps(original.rules, sort_keys=True))

    def test_saved_rules_batching_and_row_order_preserve_encoding(self):
        encoding = NativeEncoding.fit(self.preprocessing, self.train, "unpooled")
        restored = NativeEncoding.from_rules(json.loads(json.dumps(encoding.rules)))
        full = encoding.block(self.validation, 0, len(self.validation.ids))
        batches = np.vstack([
            restored.block(self.validation, start, min(start + 2, len(full)))
            for start in range(0, len(full), 2)
        ])
        np.testing.assert_array_equal(full, batches)
        order = np.arange(len(full))[::-1]
        np.testing.assert_array_equal(
            full[order],
            restored.block(subset(self.validation, order), 0, len(full)),
        )

    def test_bad_codes_and_scaling_rules_are_rejected(self):
        encoding = NativeEncoding.fit(self.preprocessing, self.train, "pooled")
        for bad_code in (-2, 999):
            changed = copy.deepcopy(self.validation)
            changed.categorical[0, 0] = bad_code
            with self.assertRaises(ValueError):
                encoding.block(changed, 0, len(changed.ids))
        rules = copy.deepcopy(encoding.rules)
        rules["scales"][0] = 0
        with self.assertRaises(ValueError):
            NativeEncoding.from_rules(rules)

    def test_iterator_reset_preserves_zero_values_and_labels(self):
        encoding = NativeEncoding.fit(self.preprocessing, self.train, "pooled")
        iterator = NativeIterator(self.train, encoding, batch_rows=17)

        def consume():
            blocks, labels = [], []

            def accept(**kwargs):
                blocks.append(kwargs["data"].copy())
                labels.append(kwargs["label"].copy())
                self.assertEqual(kwargs["feature_types"], encoding.feature_types)

            while iterator.next(accept):
                pass
            return np.vstack(blocks), np.concatenate(labels)

        first, labels = consume()
        iterator.reset()
        second, repeated_labels = consume()
        np.testing.assert_array_equal(first, second)
        np.testing.assert_array_equal(labels, self.train.target)
        np.testing.assert_array_equal(labels, repeated_labels)
        self.assertTrue((first == 0).any())

    def test_loader_preserves_leading_zeros_and_training_only_vocabulary(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            pd.DataFrame({
                "TransactionID": ["a", "b", "c", "d", "test"],
                "isFraud": [0, 1, 0, 1, 0],
                "TransactionAmt": ["10", "20", "30", "40", "invalid"],
                "code": ["001", "1", "001", "new", "test-only"],
            }).to_csv(directory / "train_transaction.csv", index=False)
            pd.DataFrame({"TransactionID": ["a"]}).to_csv(
                directory / "train_identity.csv", index=False
            )
            schema = {
                "numeric": ["TransactionAmt"], "categorical": ["code"],
                "source_columns": {
                    "transaction": ["TransactionAmt", "code"], "identity": [],
                },
                "excluded": {},
            }
            vocabulary = {"code": {}}
            train = load_partition(
                directory, ["a", "b"], schema, vocabulary, fitting=True
            )
            saved = copy.deepcopy(vocabulary)
            validation = load_partition(
                directory, ["c", "d"], schema, vocabulary, fitting=False
            )
            self.assertNotEqual(vocabulary["code"]["001"], vocabulary["code"]["1"])
            self.assertEqual(saved, vocabulary)
            self.assertEqual(validation.categorical[1, 0], -1)
            self.assertEqual(len(train.ids), 2)


class NativeTrainingTests(unittest.TestCase):
    def test_real_fitting_uses_training_only_and_reload_predictions_match(self):
        train, validation, schema = fixture()
        preprocessing = ExpandedPreprocessor().fit(train, schema)
        parameters = {
            **PARAMETERS, **CAT_PARAMETERS,
            "max_depth": 2, "min_child_weight": 1, "max_bin": 32,
            "base_score": float(train.target.mean()),
        }
        actual_train = xgb.train
        for mode in ("pooled", "unpooled"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temporary:
                encoding = NativeEncoding.fit(preprocessing, train, mode)
                model_path = Path(temporary) / "model.ubj"
                with patch(
                    "train_categorical_search.xgb.train", wraps=actual_train
                ) as fitted:
                    scores, result = fit_candidate(
                        train, validation, encoding, parameters, 5, model_path
                    )
                matrix = fitted.call_args.args[1]
                self.assertEqual(matrix.num_row(), len(train.ids))
                np.testing.assert_array_equal(matrix.get_label(), train.target)
                self.assertNotIn("early_stopping_rounds", fitted.call_args.kwargs)
                self.assertEqual(result["completed_rounds"], 5)
                self.assertEqual(result["reload_prediction_equality"], "PASS")
                self.assertEqual(len(scores), len(validation.ids))

                booster = xgb.Booster(params={"nthread": 1})
                booster.load_model(model_path)
                replay = native_predict(booster, validation, encoding, batch_rows=2)
                np.testing.assert_array_equal(scores, replay)


class FailureTests(unittest.TestCase):
    def command(self, *arguments):
        return subprocess.run(
            [sys.executable, str(ROOT / "analytics/train_categorical_search.py"),
             *map(str, arguments)],
            capture_output=True, text=True, timeout=60,
        )

    def test_missing_source_replaces_old_pass_and_publishes_no_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            report = root / "report.json"
            output = root / "output"
            report.write_text(json.dumps({
                "kind": KIND, "status": "PASS", "stale": True,
            }), encoding="utf-8")
            result = self.command(
                "--data-dir", root / "missing",
                "--output", output, "--report", report,
            )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            evidence = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(evidence["status"], "FAIL")
            self.assertNotIn("stale", evidence)
            self.assertFalse(output.exists())

    def test_existing_output_is_protected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "output"
            output.mkdir()
            marker = output / "keep.txt"
            marker.write_text("keep", encoding="utf-8")
            result = self.command(
                "--output", output, "--report", root / "report.json"
            )
            self.assertEqual(result.returncode, 2)
            self.assertEqual(marker.read_text(encoding="utf-8"), "keep")


if __name__ == "__main__":
    unittest.main()