"""Load a verified local scoring bundle and score complete IEEE-CIS feature records."""

import argparse
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import xgboost as xgb

MAX_BATCH_ROWS = 4096
RUNTIME_PACKAGES = ("numpy", "pandas", "xgboost")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_json(path):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, f"Duplicate JSON key: {key}.")
            result[key] = value
        return result
    def constant(value):
        raise ValueError(f"Nonstandard JSON number: {value}.")
    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=pairs, parse_constant=constant)


def bundle_version(files, runtime_hash):
    material = files["model.ubj"]["sha256"] + ":" + files["preprocessing.json"]["sha256"] + ":" + runtime_hash
    return hashlib.sha256(material.encode("ascii")).hexdigest()


class Scorer:
    """Immutable fitted rules; no labels, training data or analytics imports required."""

    def __init__(self, bundle):
        root = Path(bundle)
        manifest = read_json(root / "manifest.json")
        require(manifest.get("schema_version") == 1 and manifest.get("status") == "PASS"
                and manifest.get("kind") == "expanded_xgboost_scoring_bundle", "Incomplete or unsupported bundle.")
        files = manifest["files"]
        require(set(files) == {"model.ubj", "preprocessing.json", "synthetic-request.json"}, "Unexpected bundle files.")
        for name, record in files.items():
            path = root / name
            require(path.is_file() and not path.is_symlink(), f"Missing or linked artifact: {name}.")
            require(path.stat().st_size == record["size_bytes"] and digest(path) == record["sha256"],
                    f"Artifact fingerprint mismatch: {name}.")
        require(manifest["runtime_sha256"] == digest(__file__), "Scoring implementation differs from bundle.")
        require(manifest["model_version"] == bundle_version(files, manifest["runtime_sha256"]), "Model version mismatch.")
        for package in RUNTIME_PACKAGES:
            require(manifest["runtime_environment"][package] == version(package), f"Runtime environment differs: {package}.")
        self.rules = read_json(root / "preprocessing.json")
        self._validate_rules()
        self.booster = xgb.Booster(params={"nthread": 1, "device": "cpu"})
        self.booster.load_model(root / "model.ubj")
        self.booster.set_param({"nthread": 1, "device": "cpu"})
        require(self.booster.num_features() == self.rules["encoded_feature_count"], "Model input width mismatch.")
        require(self.booster.num_boosted_rounds() == manifest["boosting_rounds"], "Model round count mismatch.")
        config = json.loads(self.booster.save_config())
        require(config["learner"]["objective"]["name"] == "binary:logistic", "Unexpected model objective.")
        self.manifest = manifest

    def _validate_rules(self):
        rules = self.rules
        require(rules.get("schema_version") == 1 and rules.get("feature_set") == "audited_expansion_v1",
                "Unsupported preprocessing schema.")
        self.numeric = rules["numeric_columns"]
        self.categorical = rules["categorical_columns"]
        columns = self.numeric + self.categorical
        sources = rules["source_columns"]
        require(set(sources) == {"transaction", "identity"}, "Unexpected feature sources.")
        require(len(columns) == len(set(columns)) and len(columns) > 0
                and set(columns) == set(sources["transaction"] + sources["identity"])
                and len(columns) == len(sources["transaction"] + sources["identity"]), "Inconsistent source fields.")
        require(not {"TransactionID", "TransactionDT", "isFraud", "split"}.intersection(columns), "Control field in predictors.")
        self.medians, self.means, self.scales = [np.asarray(rules[k], dtype=np.float64) for k in ("medians", "means", "scales")]
        require(all(a.shape == (len(self.numeric),) and np.isfinite(a).all()
                    for a in (self.medians, self.means, self.scales)) and (self.scales > 0).all(), "Invalid numeric fitted rules.")
        missing = rules["missing_numeric_indices"]
        require(all(type(i) is int and 0 <= i < len(self.numeric) for i in missing)
                and missing == sorted(set(missing)), "Invalid missingness indices.")
        self.missing = np.asarray(missing, dtype=int)
        offset = len(self.numeric) + len(missing) + 1
        require(set(rules["categories"]) == set(self.categorical), "Categorical rules differ from fields.")
        for column in self.categorical:
            rule = rules["categories"][column]
            width = rule["width"]
            require(type(width) is int and width > 0 and rule["offset"] == offset, "Invalid categorical offsets.")
            require(all(isinstance(k, str) and k and k == k.strip() for k in rule["values"]), "Invalid category text.")
            require(all(type(v) is int and -1 <= v < width for v in
                        [*rule["values"].values(), rule["missing"], rule["unknown"]]), "Invalid category output index.")
            offset += width
        require(offset == rules["encoded_feature_count"], "Invalid encoded width.")

    def encode(self, records):
        require(isinstance(records, list) and 0 < len(records) <= MAX_BATCH_ROWS,
                f"Supply between 1 and {MAX_BATCH_ROWS} records per batch.")
        ids, joined, presence = [], [], []
        source = self.rules["source_columns"]
        for record in records:
            require(isinstance(record, dict) and set(record) == {"TransactionID", "transaction", "identity"},
                    "Each record requires exactly TransactionID, transaction and identity.")
            identifier = record["TransactionID"]
            require(isinstance(identifier, str) and bool(identifier.strip()) and identifier == identifier.strip(),
                    "TransactionID must be nonempty text without surrounding whitespace.")
            tx, identity = record["transaction"], record["identity"]
            require(isinstance(tx, dict) and set(tx) == set(source["transaction"]),
                    "Transaction feature keys must match the bundle schema exactly; use null for missing values.")
            require(identity is None or isinstance(identity, dict) and set(identity) == set(source["identity"]),
                    "Identity must be null (no record), or contain every identity feature key.")
            row = {**tx, **({k: None for k in source["identity"]} if identity is None else identity)}
            ids.append(identifier)
            joined.append(row)
            presence.append(identity is not None)
        require(len(set(ids)) == len(ids), "Duplicate transaction IDs in batch.")
        values = np.empty((len(records), len(self.numeric)), dtype=np.float32)
        for j, column in enumerate(self.numeric):
            raw = [row[column] for row in joined]
            require(all(v is None or type(v) in (str, int, float) for v in raw), f"Invalid numeric type: {column}.")
            require(all(not isinstance(v, float) or np.isfinite(v) for v in raw), f"Nonfinite numeric value: {column}.")
            text = pd.Series(raw, dtype="string").str.strip().replace("", pd.NA)
            numeric = pd.to_numeric(text, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan)
            require(not (text.notna().to_numpy() & np.isnan(numeric)).any() and not np.isinf(numeric).any(),
                    f"Invalid numeric value: {column}.")
            if column == "TransactionAmt":
                require(not (numeric < 0).any(), "Negative TransactionAmt.")
            values[:, j] = (np.sign(numeric) * np.log1p(np.abs(numeric))).astype(np.float32)
        numeric = values.astype(np.float64)
        missing = np.isnan(numeric)
        encoded = np.zeros((len(records), self.rules["encoded_feature_count"]), dtype=np.float32)
        encoded[:, :len(self.numeric)] = (np.where(missing, self.medians, numeric) - self.means) / self.scales
        end = len(self.numeric) + len(self.missing)
        encoded[:, len(self.numeric):end] = missing[:, self.missing]
        encoded[:, end] = presence
        for column in self.categorical:
            rule = self.rules["categories"][column]
            for i, row in enumerate(joined):
                value = row[column]
                require(value is None or isinstance(value, str), f"Category must be text or null: {column}.")
                value = value.strip() if value is not None else ""
                index = rule["values"].get(value, rule["unknown"]) if value else rule["missing"]
                if index >= 0:
                    encoded[i, rule["offset"] + index] = 1
        require(np.isfinite(encoded).all(), "Nonfinite encoded features.")
        return ids, encoded

    def score(self, records):
        ids, encoded = self.encode(records)
        scores = self.booster.inplace_predict(encoded)
        require(scores.shape == (len(ids),) and np.isfinite(scores).all()
                and ((scores >= 0) & (scores <= 1)).all(), "Invalid model scores.")
        return [{"TransactionID": identifier, "fraud_score": float(score),
                 "model_version": self.manifest["model_version"], "feature_set": "audited_expansion_v1",
                 "score_kind": "uncalibrated_model_probability"} for identifier, score in zip(ids, scores)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True, help="JSON array of complete feature records")
    args = parser.parse_args()
    try:
        scorer = Scorer(args.bundle)
        results = scorer.score(read_json(args.input))
        print(json.dumps(results, indent=2, allow_nan=False))
        return 0
    except (Exception, KeyboardInterrupt) as error:
        print(f"Scoring failed: {type(error).__name__}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
