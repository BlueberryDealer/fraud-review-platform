"""Score complete feature records using a verified native-categorical bundle."""

import argparse
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import xgboost as xgb

import fraud_scoring as shared
from fraud_scoring import require, read_json, digest, bundle_version

KIND = "native_categorical_scoring_bundle"
FEATURE_SET = "audited_expansion_v1"


def runtime_files():
    return {
        "fraud_scoring_native.py": digest(__file__),
        "fraud_scoring.py": digest(shared.__file__),
    }


def runtime_hash(files):
    return hashlib.sha256(
        json.dumps(files, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


class Scorer:
    """Frozen categorical mappings; no analytics imports or fitting."""

    def __init__(self, bundle):
        root = Path(bundle)
        manifest = read_json(root / "manifest.json")
        require(
            manifest.get("schema_version") == 1
            and manifest.get("status") == "PASS"
            and manifest.get("kind") == KIND,
            "Incomplete or unsupported native bundle.",
        )
        files = manifest["files"]
        require(
            set(files) == {
                "model.ubj", "preprocessing.json", "synthetic-request.json"
            },
            "Unexpected bundle files.",
        )
        for name, record in files.items():
            path = root / name
            require(
                path.is_file() and not path.is_symlink()
                and path.stat().st_size == record["size_bytes"]
                and digest(path) == record["sha256"],
                f"Artifact fingerprint mismatch: {name}.",
            )
        require(
            manifest["runtime_files"] == runtime_files()
            and manifest["runtime_sha256"] == runtime_hash(runtime_files()),
            "Runtime implementation differs from the bundle.",
        )
        require(
            manifest["model_version"]
            == bundle_version(files, manifest["runtime_sha256"]),
            "Model version mismatch.",
        )
        for package in shared.RUNTIME_PACKAGES:
            require(
                manifest["runtime_environment"][package] == version(package),
                f"Runtime environment differs: {package}.",
            )

        self.rules = read_json(root / "preprocessing.json")
        self._validate_rules()

        self.booster = xgb.Booster(params={"nthread": 1, "device": "cpu"})
        self.booster.load_model(root / "model.ubj")
        self.booster.set_param({"nthread": 1, "device": "cpu"})
        require(
            self.booster.num_features() == self.rules["encoded_feature_count"]
            and self.booster.feature_types == self.feature_types,
            "Model feature layout differs from preprocessing.",
        )
        require(
            type(manifest["boosting_rounds"]) is int
            and manifest["boosting_rounds"] > 0
            and self.booster.num_boosted_rounds() == manifest["boosting_rounds"],
            "Model round count mismatch.",
        )
        config = json.loads(self.booster.save_config())
        require(
            config["learner"]["objective"]["name"] == "binary:logistic",
            "Unexpected model objective.",
        )
        self.manifest = manifest

    def _validate_rules(self):
        rules = self.rules
        require(
            rules.get("schema_version") == 1
            and rules.get("feature_set") == FEATURE_SET
            and rules.get("encoding") == "native_categorical_v1",
            "Unsupported preprocessing schema.",
        )
        self.numeric = rules["numeric_columns"]
        self.categorical = rules["categorical_columns"]
        columns = self.numeric + self.categorical
        sources = rules["source_columns"]
        require(
            set(sources) == {"transaction", "identity"}
            and all(isinstance(c, str) and c and c == c.strip() for c in columns),
            "Invalid feature names or sources.",
        )
        source_columns = sources["transaction"] + sources["identity"]
        require(
            columns and len(columns) == len(set(columns))
            and len(source_columns) == len(columns)
            and set(source_columns) == set(columns),
            "Inconsistent source fields.",
        )
        require(
            not {"TransactionID", "TransactionDT", "isFraud", "split"}
            .intersection(columns),
            "Control field in predictors.",
        )

        medians, means, scales = [
            np.asarray(rules[key], dtype=np.float64)
            for key in ("medians", "means", "scales")
        ]
        require(
            all(values.shape == (len(self.numeric),)
                and np.isfinite(values).all()
                for values in (medians, means, scales))
            and (scales > 0).all(),
            "Invalid numeric fitted rules.",
        )
        missing = rules["missing_numeric_indices"]
        require(
            all(type(i) is int and 0 <= i < len(self.numeric) for i in missing)
            and missing == sorted(set(missing)),
            "Invalid missingness indices.",
        )

        self.prefix_width = len(self.numeric) + len(missing) + 1
        self.feature_types = (
            ["q"] * self.prefix_width + ["c"] * len(self.categorical)
        )
        require(
            rules["encoded_feature_count"] == len(self.feature_types)
            and rules["feature_types"] == self.feature_types
            and set(rules["categories"]) == set(self.categorical),
            "Invalid encoded feature layout.",
        )

        for index, column in enumerate(self.categorical):
            rule = rules["categories"][column]
            count = rule["category_count"]
            require(
                rule["column_index"] == self.prefix_width + index
                and type(count) is int and 0 < count < 2**24
                and rule["unknown"] is None,
                "Invalid categorical layout or unseen-value policy.",
            )
            require(
                isinstance(rule["values"], dict)
                and all(isinstance(key, str) and key and key == key.strip()
                        for key in rule["values"]),
                "Invalid category vocabulary.",
            )
            outputs = list(rule["values"].values())
            if rule["missing"] is not None:
                outputs.append(rule["missing"])
            require(
                outputs
                and all(type(value) is int and 0 <= value < count
                        for value in outputs)
                and sorted(set(outputs)) == list(range(count)),
                "Invalid category mapping.",
            )

        # Reuse the existing raw-request validation and numeric encoding.
        # Its categorical loop is disabled; native categories are handled below.
        self.numeric_encoder = SimpleNamespace(
            rules={
                "source_columns": sources,
                "encoded_feature_count": self.prefix_width,
            },
            numeric=self.numeric,
            categorical=[],
            medians=medians,
            means=means,
            scales=scales,
            missing=np.asarray(missing, dtype=int),
        )

    def encode(self, records):
        ids, numeric = shared.Scorer.encode(self.numeric_encoder, records)
        encoded = np.empty(
            (len(ids), self.rules["encoded_feature_count"]), dtype=np.float32
        )
        encoded[:, :self.prefix_width] = numeric
        transaction_columns = set(self.rules["source_columns"]["transaction"])

        for column in self.categorical:
            rule = self.rules["categories"][column]
            for index, record in enumerate(records):
                if column in transaction_columns:
                    value = record["transaction"][column]
                else:
                    identity = record["identity"]
                    value = None if identity is None else identity[column]
                require(
                    value is None or isinstance(value, str),
                    f"Category must be text or null: {column}.",
                )
                text = "" if value is None else value.strip()
                category = (
                    rule["missing"] if not text
                    else rule["values"].get(text, rule["unknown"])
                )
                encoded[index, rule["column_index"]] = (
                    np.nan if category is None else category
                )

        require(
            np.isfinite(encoded[:, :self.prefix_width]).all()
            and not np.isinf(encoded).any(),
            "Invalid encoded values.",
        )
        return ids, encoded

    def score(self, records):
        ids, encoded = self.encode(records)
        matrix = xgb.DMatrix(
            encoded, feature_types=self.feature_types,
            enable_categorical=True, missing=np.nan, nthread=1,
        )
        scores = self.booster.predict(matrix)
        require(
            scores.shape == (len(ids),)
            and np.isfinite(scores).all()
            and ((scores >= 0) & (scores <= 1)).all(),
            "Invalid model scores.",
        )
        return [
            {
                "TransactionID": identifier,
                "fraud_score": float(score),
                "model_version": self.manifest["model_version"],
                "feature_set": FEATURE_SET,
                "score_kind": "uncalibrated_model_probability",
            }
            for identifier, score in zip(ids, scores)
        ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    args = parser.parse_args()
    try:
        results = Scorer(args.bundle).score(read_json(args.input))
        print(json.dumps(results, indent=2, allow_nan=False))
        return 0
    except (Exception, KeyboardInterrupt) as error:
        print(f"Scoring failed: {type(error).__name__}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())