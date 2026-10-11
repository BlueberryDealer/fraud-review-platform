"""Fit a constant training-prior baseline; evaluate validation only.

Uses closed-form metrics for identical scores, not a general metric library.
No feature model, threshold search, or test-set performance evaluation occurs.
"""

import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import platform
import shlex
import subprocess
import sys

import pandas as pd

from split_data import ROOT, SPLITS, atomic_json, file_signature, sha256_file


CHECKS = (
    "every_input_id_assigned_exactly_once", "all_three_partitions_nonempty",
    "strict_chronological_order", "equal_timestamps_stay_together",
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_ids(frame, description):
    ids = frame["TransactionID"]
    require(not ids.isna().any() and not ids.str.strip().eq("").any(),
            f"{description}: missing or blank TransactionID.")
    require(not ids.duplicated().any(), f"{description}: duplicate TransactionID.")


def verify_fingerprint(path, recorded):
    actual = {"filename": path.name, "size_bytes": path.stat().st_size,
              "sha256": sha256_file(path)}
    require(actual["size_bytes"] == recorded["size_bytes"]
            and actual["sha256"] == recorded["sha256"],
            f"Fingerprint mismatch: {path.name}. Restore the recorded inputs or investigate the split.")
    return actual


def load_verified_labels(data_dir, assignments_path, split_report_path):
    """Verify the split; return train/validation labels, never test labels.

    The source CSV is read and hashed in full. Test rows participate only in
    ID/time integrity checks and are removed before label conversion or counting.
    """
    paths = [data_dir / "train_transaction.csv", data_dir / "train_identity.csv",
             assignments_path, split_report_path]
    signatures = {path: file_signature(path) for path in paths}
    report_hash = sha256_file(split_report_path)
    report = json.loads(split_report_path.read_text(encoding="utf-8"))
    require(report["schema_version"] == 1 and report["status"] == "PASS"
            and report["input_validation"] == "PASS", "A schema-1 PASS split report is required.")
    require(all(report["integrity_checks"].get(key) is True for key in CHECKS),
            "The split report has missing or failed integrity checks.")
    entries = {item["filename"]: item for item in report["inputs"]}
    fingerprints = [verify_fingerprint(path, entries[path.name]) for path in paths[:2]]
    assignment_fingerprint = verify_fingerprint(assignments_path, report["assignment_file"])

    assignments = pd.read_csv(assignments_path, dtype="string")
    require(list(assignments.columns) == ["TransactionID", "split"],
            "Assignment columns must be TransactionID,split.")
    check_ids(assignments, "Assignments")
    require(not assignments["split"].isna().any()
            and set(assignments["split"]) == set(SPLITS), "Invalid or empty split membership.")
    source = pd.read_csv(paths[0], usecols=["TransactionID", "TransactionDT", "isFraud"],
                         dtype="string")
    check_ids(source, "Transactions")
    require(len(source) == len(assignments) == report["total_transactions"]
            == report["assignment_file"]["rows"]
            and source["TransactionID"].isin(assignments["TransactionID"]).all(),
            "Source and assignment IDs/counts must match exactly.")
    joined = source.merge(assignments, on="TransactionID", validate="one_to_one")
    times = pd.to_numeric(joined["TransactionDT"], errors="coerce")
    require(not (times.isna() | times.isin([math.inf, -math.inf])).any(),
            "TransactionDT must be finite.")
    joined["TransactionDT"] = times
    ranges = {}
    for name in SPLITS:
        period = joined.loc[joined["split"].eq(name), "TransactionDT"]
        ranges[name] = (float(period.min()), float(period.max()))
        saved = report["partitions"][name]
        require(len(period) == saved["rows"]
                and ranges[name] == (saved["TransactionDT_min"], saved["TransactionDT_max"]),
                f"{name}: partition counts/time range disagree with the split report.")
    require(ranges["train"][1] < ranges["validation"][0]
            and ranges["validation"][1] < ranges["test"][0],
            "Partitions must have strictly ordered, non-overlapping times.")

    # No test labels enter the returned data or metric functions.
    development = joined.loc[joined["split"].isin(["train", "validation"]),
                             ["split", "isFraud"]].copy()
    labels = {}
    for name in ("train", "validation"):
        values = pd.to_numeric(development.loc[development["split"].eq(name), "isFraud"],
                               errors="coerce")
        require(values.isin([0, 1]).all(), f"{name}: invalid binary labels.")
        require(set(values) == {0, 1}, f"{name}: both classes are required for this baseline report.")
        saved = report["partitions"][name]
        require(int(values.sum()) == saved["fraud_rows"]
                and len(values) - int(values.sum()) == saved["non_fraud_rows"],
                f"{name}: label counts disagree with the split report.")
        labels[name] = values.astype(int)
    require(all(file_signature(path) == signatures[path] for path in paths),
            "An input changed during the run; rerun with stable files.")
    return labels, {
        "source_files": fingerprints,
        "assignments": assignment_fingerprint,
        "split_report_sha256": report_hash,
        "split_run_time_utc": report["run_time_utc"],
        "fingerprints_and_partition_integrity": "PASS",
    }


def evaluate_constant_prior(train_labels, validation_labels):
    """Closed-form metrics for a single tied score, with both classes present."""
    for labels in (train_labels, validation_labels):
        require(set(labels) == {0, 1}, "Both classes must be present.")
    probability = float(sum(train_labels) / len(train_labels))
    positives = int(sum(validation_labels))
    count = len(validation_labels)
    negatives = count - positives
    prevalence = positives / count
    # This is an illustrative fixed threshold, not the deployment alert policy.
    predicts_fraud = probability >= 0.5
    tp, fp = (positives, negatives) if predicts_fraud else (0, 0)
    fn, tn = positives - tp, negatives - fp
    metrics = {
        "average_precision": prevalence,  # One tied group: precision * recall gain.
        "roc_auc": 0.5,  # Every positive-negative pair is tied.
        "brier_score": prevalence * (1 - probability) ** 2 + (1 - prevalence) * probability ** 2,
        "log_loss": -prevalence * math.log(probability) - (1 - prevalence) * math.log1p(-probability),
        "threshold": 0.5,
        "threshold_rule": "score >= threshold",
        "alert_count": tp + fp,
        "accuracy": (tp + tn) / count,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / positives,
        "f1": 2 * tp / (2 * tp + fp + fn),
        "confusion_matrix": {"tn": tn, "fp": fp, "fn": fn, "tp": tp},
    }
    return {
        "model": {"name": "constant_training_prior", "fit_partition": "train",
                  "training_rows": len(train_labels), "training_fraud_rows": int(sum(train_labels)),
                  "constant_fraud_probability": probability, "features_used": []},
        "validation": {"rows": count, "fraud_rows": positives, "fraud_rate": prevalence,
                       "metrics": metrics},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data/raw")
    parser.add_argument("--assignments", type=Path, default=ROOT / "data/processed/split_assignments.csv")
    parser.add_argument("--split-report", type=Path, default=ROOT / "evidence/data-split.json")
    parser.add_argument("--report", type=Path, default=ROOT / "evidence/dummy-baseline.json")
    args = parser.parse_args()
    protected = [args.data_dir / "train_transaction.csv", args.data_dir / "train_identity.csv",
                 args.assignments, args.split_report]
    if any(args.report.resolve() == path.resolve()
           or (args.report.exists() and path.exists() and args.report.samefile(path))
           for path in protected):
        parser.error("The report cannot overwrite an input file.")
    command = [sys.executable, *sys.argv]
    document = {
        "schema_version": 1, "status": "FAIL",
        "run_time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reproduction_command": subprocess.list2cmdline(command) if sys.platform == "win32" else shlex.join(command),
        "environment": {"python": platform.python_version(), "pandas": pd.__version__},
        "implementation_sha256": {name: sha256_file(Path(__file__).with_name(name))
                                  for name in ("dummy_baseline.py", "split_data.py", "inspect_data.py")},
        "evaluation_partition": "validation", "test_performance_evaluated": False,
        "metric_method": "Closed-form expressions for identical scores; AP is non-interpolated average precision.",
        "limitations": [
            "This baseline learns prevalence only and cannot rank transactions by risk.",
            "The 0.5 threshold is illustrative and is not a selected operational alert policy.",
            "Precision is null when no alerts are raised; it is undefined, not a measured zero.",
            "Top-budget metrics are omitted: all scores tie and no tie-breaking policy has been selected.",
            "Full source bytes are hashed/read; test labels are excluded from fitting and performance metrics.",
            "Fingerprint matching detects changed artifacts; it is not proof of leakage-free features or label availability.",
        ],
    }
    try:
        print("Verifying recorded inputs and chronological assignments...")
        labels, provenance = load_verified_labels(args.data_dir, args.assignments, args.split_report)
        results = evaluate_constant_prior(labels["train"], labels["validation"])
        document.update(results)
        document.update(status="PASS", provenance=provenance)
    except (OSError, ValueError, KeyError, TypeError) as error:
        document["error"] = str(error)
    try:
        atomic_json(document, args.report)
    except OSError as error:
        print(f"Unable to save baseline report: {error}", file=sys.stderr)
        return 1
    if document["status"] != "PASS":
        print(f"Baseline status: FAIL\n{document['error']}", file=sys.stderr)
        return 1
    model, metrics = document["model"], document["validation"]["metrics"]
    print("Baseline status: PASS")
    print(f"Training fraud probability: {model['constant_fraud_probability']:.8f}")
    print(f"Validation average precision: {metrics['average_precision']:.8f}")
    print(f"Validation ROC-AUC: {metrics['roc_auc']:.4f}")
    print(f"At threshold 0.5: accuracy {metrics['accuracy']:.2%}; recall {metrics['recall']:.2%}; alerts {metrics['alert_count']:,}")
    precision = "undefined (no alerts)" if metrics["precision"] is None else f"{metrics['precision']:.4f}"
    print(f"Precision: {precision}")
    print("Test performance: not evaluated")
    print(f"Saved: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
