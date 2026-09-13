"""Audit proposed expansion features using training rows only; fit no model."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import re
import shlex
import subprocess
import sys

import pandas as pd

from dummy_baseline import load_verified_labels, require
from split_data import ROOT, atomic_json, file_signature, sha256_file


CHUNK_ROWS = 10_000
CARDINALITY_LIMIT = 10_000


def candidate_kind(column, source):
    if source == "transaction":
        match = re.fullmatch(r"([CDV])\d+", column)
        if match:
            return "numeric", match.group(1)
        if column in ("dist1", "dist2"):
            return "numeric", "distance"
        if re.fullmatch(r"M\d+", column):
            return "categorical", "M"
    else:
        match = re.fullmatch(r"id_(\d{2})", column)
        if match and 1 <= int(match.group(1)) <= 38:
            # Broad numerical identity group is documented; individual meanings are not.
            numerical = int(match.group(1)) <= 11
            return ("numeric", "identity_01_11") if numerical else ("categorical", "identity_12_38")
        if column in ("DeviceType", "DeviceInfo"):
            return "categorical", "device"
    return None


class FeatureProfile:
    def __init__(self, kind, group):
        self.kind, self.group = kind, group
        self.rows = self.missing = self.invalid = self.valid = 0
        self.minimum = self.maximum = None
        self.categories = set()
        self.cardinality_capped = False

    def update(self, series):
        values = series.astype("string").str.strip().replace("", pd.NA)
        self.rows += len(values)
        self.missing += int(values.isna().sum())
        observed = values.dropna()
        if self.kind == "numeric":
            numbers = pd.to_numeric(observed, errors="coerce")
            bad = numbers.isna() | numbers.isin([float("inf"), float("-inf")])
            self.invalid += int(bad.sum())
            good = numbers.loc[~bad]
            self.valid += len(good)
            if len(good):
                low, high = float(good.min()), float(good.max())
                self.minimum = low if self.minimum is None else min(self.minimum, low)
                self.maximum = high if self.maximum is None else max(self.maximum, high)
        else:
            self.valid += len(observed)
            if not self.cardinality_capped:
                for value in observed.unique():
                    self.categories.add(value)
                    if len(self.categories) > CARDINALITY_LIMIT:
                        self.cardinality_capped = True
                        break

    def result(self, total_training_rows):
        require(0 <= self.rows <= total_training_rows, "Profile row count exceeds training population.")
        absent = total_training_rows - self.rows
        missing_total = self.missing + absent
        constant = self.valid > 0 and (self.minimum == self.maximum if self.kind == "numeric" else len(self.categories) == 1)
        if self.invalid:
            decision = "review_invalid_numeric"
        elif self.valid == 0:
            decision = "exclude_all_missing_in_training"
        elif constant and missing_total == 0:
            decision = "exclude_constant_in_training"
        elif constant:
            decision = "candidate_missingness_only"
        else:
            decision = "candidate"
        result = {
            "kind": self.kind, "group": self.group, "training_rows": total_training_rows,
            "rows_with_source_record": self.rows, "rows_without_source_record": absent,
            "missing_values_in_source_records": self.missing, "total_missing_rows": missing_total,
            "total_missing_fraction": missing_total / total_training_rows,
            "valid_nonmissing_rows": self.valid, "invalid_numeric_rows": self.invalid,
            "constant_among_valid_observed_values": constant, "decision": decision,
        }
        if self.kind == "numeric":
            result.update(minimum=self.minimum, maximum=self.maximum)
        else:
            result.update(distinct_observed_categories=None if self.cardinality_capped else len(self.categories),
                          distinct_observed_categories_lower_bound=len(self.categories),
                          cardinality_count_capped=self.cardinality_capped)
        return result


def profile_source(path, source, train_ids):
    columns = pd.read_csv(path, nrows=0).columns.tolist()
    candidates = {name: FeatureProfile(*kind) for name in columns
                  if (kind := candidate_kind(name, source)) is not None}
    require("TransactionID" in columns, f"{path.name}: missing TransactionID.")
    seen = set()
    for chunk in pd.read_csv(path, usecols=["TransactionID", *candidates], dtype="string", chunksize=CHUNK_ROWS):
        selected = chunk.loc[chunk["TransactionID"].isin(train_ids)]
        ids = selected["TransactionID"]
        require(not ids.duplicated().any() and not seen.intersection(ids), "Duplicate training ID while profiling.")
        seen.update(ids)
        if len(selected):
            for name, profile in candidates.items():
                profile.update(selected[name])
    if source == "transaction":
        require(seen == train_ids, "Not every training transaction was profiled.")
    return {
        "source_record_rows": len(seen),
        "columns_not_profiled": [name for name in columns if name not in candidates],
        "features": {name: profile.result(len(train_ids)) for name, profile in candidates.items()},
    }


def audit_features(data_dir, assignments_path, split_report):
    paths = [data_dir / "train_transaction.csv", data_dir / "train_identity.csv", assignments_path, split_report]
    signatures = {path: file_signature(path) for path in paths}
    _, provenance = load_verified_labels(data_dir, assignments_path, split_report)
    assignments = pd.read_csv(assignments_path, dtype="string")
    train_ids = set(assignments.loc[assignments["split"].eq("train"), "TransactionID"])
    results = {}
    for source, path in zip(("transaction", "identity"), paths[:2]):
        print(f"Profiling {source} expansion candidates on training rows...", flush=True)
        results[source] = profile_source(path, source, train_ids)
    require(all(file_signature(path) == signatures[path] for path in paths), "An input changed during the audit.")
    features = [feature for source in results.values() for feature in source["features"].values()]
    require(features, "No expansion candidates were found in source headers.")
    decisions = dict(sorted(Counter(feature["decision"] for feature in features).items()))
    groups = {}
    for feature in features:
        group = groups.setdefault(feature["group"], Counter())
        group[feature["decision"]] += 1
    return {
        "provenance": provenance, "training_rows": len(train_ids),
        "training_identity_matches": results["identity"]["source_record_rows"],
        "training_identity_coverage": results["identity"]["source_record_rows"] / len(train_ids),
        "candidate_columns_profiled": len(features), "decision_counts": decisions,
        "feature_review_required": any(feature["invalid_numeric_rows"] for feature in features),
        "group_summary": {name: dict(counts) for name, counts in sorted(groups.items())},
        "sources": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data/raw")
    parser.add_argument("--assignments", type=Path, default=ROOT / "data/processed/split_assignments.csv")
    parser.add_argument("--split-report", type=Path, default=ROOT / "evidence/data-split.json")
    parser.add_argument("--report", type=Path, default=ROOT / "evidence/feature-audit.json")
    args = parser.parse_args()
    protected = [args.data_dir / "train_transaction.csv", args.data_dir / "train_identity.csv", args.assignments,
                 args.split_report, *[ROOT / "evidence" / name for name in
                 ("dummy-baseline.json", "logistic-baseline.json", "xgboost-baseline.json")]]
    if any(args.report.resolve() == path.resolve()
           or (args.report.exists() and path.exists() and args.report.samefile(path)) for path in protected):
        parser.error("The audit report cannot overwrite inputs or baseline evidence.")
    command = [sys.executable, *sys.argv]
    report = {
        "schema_version": 1, "status": "FAIL",
        "run_time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reproduction_command": subprocess.list2cmdline(command) if sys.platform == "win32" else shlex.join(command),
        "environment": {"python": platform.python_version(), "pandas": pd.__version__},
        "implementation_sha256": {name: sha256_file(Path(__file__).with_name(name)) for name in
                                  ("profile_features.py", "dummy_baseline.py", "split_data.py", "inspect_data.py")},
        "feature_statistics_partition": "train", "heldout_feature_values_profiled": False,
        "label_associations_computed": False, "model_fitted": False, "test_performance_evaluated": False,
        "policy": {
            "chunk_rows": CHUNK_ROWS, "categorical_exact_count_limit": CARDINALITY_LIMIT,
            "identity_population": "All training transactions; unmatched identity records count as missing values.",
            "categorical_12_38": "Proposed categorical treatment of id_12 through id_38; no individual meanings inferred.",
            "missingness": "No exclusion based solely on a high missing percentage. Constant observed values with missingness remain a candidate for a missingness indicator.",
            "invalid_numeric": "Count and flag for review; do not silently impute invalid tokens as missing.",
        },
        "limitations": [
            "PASS means the audit completed; inspect feature_review_required and per-feature decisions before using candidates.",
            "Candidate does not mean predictive, available at decision time or free of leakage.",
            "Masked C/D/V and identity values have no newly inferred individual semantic mappings.",
            "The existing integrity loader validates train/validation labels; audit statistics and decisions use no labels or held-out feature values.",
            "Full input bytes are hashed and source chunks read, but only training IDs contribute feature statistics.",
            "All-missing and constant decisions are training-specific, not claims about the full timeline.",
            "No correlations, importances, history features or model-performance improvements are computed.",
        ],
    }
    try:
        print("Verifying existing source and split fingerprints...", flush=True)
        report.update(audit_features(args.data_dir, args.assignments, args.split_report))
        report["status"] = "PASS"
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        report["error"] = f"{type(error).__name__}: {error}"
    try:
        atomic_json(report, args.report)
    except OSError as error:
        print(f"Unable to save feature audit: {error}", file=sys.stderr)
        return 1
    if report["status"] != "PASS":
        print(f"Feature audit: FAIL\n{report['error']}", file=sys.stderr)
        return 1
    print("Feature audit: PASS")
    print(f"Training transactions: {report['training_rows']:,}")
    print(f"Training identity coverage: {report['training_identity_coverage']:.2%}")
    print(f"Expansion columns profiled: {report['candidate_columns_profiled']}")
    for decision, count in report["decision_counts"].items():
        print(f"  {decision}: {count}")
    print(f"Invalid numeric values need review: {report['feature_review_required']}")
    print("No model fitted; no test performance evaluated.")
    print(f"Saved: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
