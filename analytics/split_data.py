"""Create deterministic chronological train/validation/test assignments for IEEE-CIS."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import platform
import shlex
import subprocess
import sys
import tempfile

import pandas as pd

from inspect_data import inspect_dataset


ROOT = Path(__file__).resolve().parent.parent
SPLITS = ("train", "validation", "test")


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def file_signature(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def display_path(path):
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.name


def atomic_csv(frame, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="", suffix=".csv",
        dir=destination.parent, delete=False,
    ) as stream:
        temporary = Path(stream.name)
        try:
            frame.to_csv(stream, index=False, lineterminator="\n")
        except Exception:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        checksum = sha256_file(temporary)
        temporary.replace(destination)
        return checksum
    finally:
        temporary.unlink(missing_ok=True)


def atomic_json(document, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="", suffix=".json",
        dir=destination.parent, delete=False,
    ) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(document, stream, indent=2, allow_nan=False)
            stream.write("\n")
        except Exception:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def chronological_assignments(data, train_fraction=0.70, validation_fraction=0.15):
    """Choose boundaries from IDs/times only; never read labels to choose a split."""
    if not (0 < train_fraction < 1 and 0 < validation_fraction < 1
            and train_fraction + validation_fraction < 1):
        raise ValueError("Train and validation fractions must be positive and sum to less than 1.")

    work = data[["TransactionID", "TransactionDT"]].copy()
    work["TransactionID"] = work["TransactionID"].astype("string")
    ids = work["TransactionID"]
    missing = ids.isna() | ids.str.strip().eq("").fillna(False)
    if missing.any() or ids.duplicated().any():
        raise ValueError("Split input must contain nonmissing, unique TransactionID values.")

    times = pd.to_numeric(work["TransactionDT"], errors="coerce")
    if (times.isna() | times.isin([float("inf"), float("-inf")])).any():
        raise ValueError("TransactionDT must contain finite numeric values.")
    work["TransactionDT"] = times

    # IDs break ties only for a stable export order. Whole timestamp groups stay together.
    work = work.sort_values(["TransactionDT", "TransactionID"]).reset_index(drop=True)
    group_ends = work.groupby("TransactionDT", sort=False).size().cumsum()
    if len(group_ends) < 3:
        raise ValueError("At least three distinct timestamps are needed for three nonempty periods.")

    total = len(work)

    # Pick the nearest eligible group boundary; equal distances choose the earlier boundary.
    # Leave at least one whole timestamp group in both validation and test.
    train_group = int((group_ends.iloc[:-2] - total * train_fraction).abs().argmin())
    validation_candidates = group_ends.iloc[train_group + 1:-1]
    validation_group = train_group + 1 + int(
        (validation_candidates - total * (train_fraction + validation_fraction)).abs().argmin()
    )
    train_stop = int(group_ends.iloc[train_group])
    validation_stop = int(group_ends.iloc[validation_group])

    work["split"] = "test"
    work.loc[:train_stop - 1, "split"] = "train"
    work.loc[train_stop:validation_stop - 1, "split"] = "validation"
    return work


def audit_partitions(partitioned, source):
    source_ids = source["TransactionID"].astype("string")
    time_ranges = {
        name: (
            float(partitioned.loc[partitioned["split"].eq(name), "TransactionDT"].min()),
            float(partitioned.loc[partitioned["split"].eq(name), "TransactionDT"].max()),
        )
        for name in SPLITS
    }
    checks = {
        "every_input_id_assigned_exactly_once": bool(
            len(partitioned) == len(source)
            and not partitioned["TransactionID"].duplicated().any()
            and partitioned["TransactionID"].isin(source_ids).all()
        ),
        "all_three_partitions_nonempty": bool(set(partitioned["split"]) == set(SPLITS)),
        "strict_chronological_order": bool(
            time_ranges["train"][1] < time_ranges["validation"][0]
            and time_ranges["validation"][1] < time_ranges["test"][0]
        ),
        "equal_timestamps_stay_together": bool(
            partitioned.groupby("TransactionDT")["split"].nunique().le(1).all()
        ),
    }
    if not all(checks.values()):
        failed = ", ".join(name for name, passed in checks.items() if not passed)
        raise ValueError(f"Split integrity checks failed: {failed}")

    labels = pd.to_numeric(source["isFraud"], errors="coerce")
    if not labels.isin([0, 1]).all():
        raise ValueError("Split audit requires valid binary labels.")
    label_lookup = pd.Series(labels.to_numpy(), index=source_ids)
    summaries = {}
    for name in SPLITS:
        rows = partitioned.loc[partitioned["split"].eq(name)]
        row_labels = rows["TransactionID"].map(label_lookup)
        if row_labels.isna().any():
            raise ValueError("A split ID could not be matched to its source label.")
        fraud = int(row_labels.eq(1).sum())
        summaries[name] = {
            "rows": int(len(rows)),
            "row_fraction": float(len(rows) / len(source)),
            "fraud_rows": fraud,
            "non_fraud_rows": int(row_labels.eq(0).sum()),
            "fraud_rate": float(fraud / len(rows)),
            "TransactionDT_min": time_ranges[name][0],
            "TransactionDT_max": time_ranges[name][1],
        }
    return summaries, checks


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data/raw")
    parser.add_argument("--output", type=Path, default=ROOT / "data/processed/split_assignments.csv")
    parser.add_argument("--report", type=Path, default=ROOT / "evidence/data-split.json")
    parser.add_argument("--train-fraction", type=float, default=0.70)
    parser.add_argument("--validation-fraction", type=float, default=0.15)
    args = parser.parse_args(argv)

    if not (0 < args.train_fraction < 1 and 0 < args.validation_fraction < 1
            and args.train_fraction + args.validation_fraction < 1):
        parser.error("Fractions must be positive, finite and sum to less than 1.")

    input_files = [args.data_dir / "train_transaction.csv", args.data_dir / "train_identity.csv"]
    protected = {path.resolve() for path in input_files}
    if args.output.resolve() in protected or args.report.resolve() in protected:
        parser.error("Output paths must not overwrite an input CSV.")
    if args.output.resolve() == args.report.resolve():
        parser.error("Assignments and evidence must use different output paths.")

    windows = platform.system() == "Windows"
    interpreter = r".\.venv\Scripts\python.exe" if windows else "./.venv/bin/python"
    command_parts = [interpreter, "analytics/split_data.py", *argv]
    command = subprocess.list2cmdline(command_parts) if windows else shlex.join(command_parts)
    report = {
        "schema_version": 1,
        "status": "FAIL",
        "run_time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reproduction_command": command,
        "environment": {"python": platform.python_version(), "pandas": pd.__version__},
        "policy": {
            "train_target_fraction": args.train_fraction,
            "validation_target_fraction": args.validation_fraction,
            "test_target_fraction": round(1 - args.train_fraction - args.validation_fraction, 12),
            "sort_columns": ["TransactionDT", "TransactionID"],
            "boundary_method": "Nearest eligible timestamp-group end to each cumulative row target; earlier boundary wins ties.",
            "equal_timestamps_kept_together": True,
            "shuffle": False,
            "stratify_by_label": False,
            "label_use": "Counts after assignment only; labels never choose the boundaries.",
            "gap_or_embargo": "None",
        },
        "inputs": [],
        "assignment_file": None,
        "limitations": [
            "This verifies partition integrity, not model performance or absence of every form of leakage.",
            "Preprocessing and feature selection must be fitted on training data only.",
            "This is not an entity-disjoint split by card or device.",
            "TransactionDT is reported in its original units; no calendar dates are inferred.",
            "Rows with no identity match are preserved; identity features have not been merged yet.",
            "Do not change the boundaries to favour model scores or to balance the held-out test labels.",
        ],
    }

    try:
        print("Validating the source files...")
        signatures = {path: file_signature(path) for path in input_files}
        _, validation_errors = inspect_dataset(args.data_dir)
        if validation_errors:
            raise ValueError("Source validation failed: " + "; ".join(validation_errors))

        print("Reading IDs, times and labels; creating chronological assignments...")
        source = pd.read_csv(
            input_files[0], usecols=["TransactionID", "TransactionDT", "isFraud"],
            dtype={"TransactionID": "string"},
        )
        partitioned = chronological_assignments(source, args.train_fraction, args.validation_fraction)
        summaries, checks = audit_partitions(partitioned, source)

        print("Recording source-file fingerprints...")
        report["inputs"] = [
            {"filename": path.name, "size_bytes": signatures[path][0], "sha256": sha256_file(path)}
            for path in input_files
        ]
        if any(file_signature(path) != signatures[path] for path in input_files):
            raise ValueError("An input changed during the run; rerun after file changes have finished.")

        # Export only membership, not a second copy of the dataset or its fraud labels.
        exported = partitioned[["TransactionID", "split"]]
        assignment_hash = atomic_csv(exported, args.output)
        report.update({
            "status": "PASS",
            "input_validation": "PASS",
            "total_transactions": int(len(source)),
            "distinct_timestamps": int(partitioned["TransactionDT"].nunique()),
            "partitions": summaries,
            "integrity_checks": checks,
            "assignment_file": {
                "path": display_path(args.output),
                "columns": ["TransactionID", "split"],
                "rows": int(len(exported)),
                "size_bytes": args.output.stat().st_size,
                "sha256": assignment_hash,
            },
        })
        atomic_json(report, args.report)

    except (OSError, ValueError) as error:
        report["status"] = "FAIL"
        report["error"] = str(error)
        report["assignment_file"] = None
        report["failure_note"] = (
            "This run has no validated assignment artifact. Any previous CSV must not be used with this FAIL report."
        )
        try:
            atomic_json(report, args.report)
        except OSError as report_error:
            print(f"Could not save failure evidence: {report_error}", file=sys.stderr)
        print(f"Split status: FAIL\n{error}", file=sys.stderr)
        return 1

    print("\nSplit status: PASS")
    print(f"Total transactions: {len(source):,}")
    for name in SPLITS:
        row = summaries[name]
        print(
            f"{name}: {row['rows']:,} rows ({row['row_fraction']:.2%}); "
            f"fraud {row['fraud_rows']:,} ({row['fraud_rate']:.2%}); "
            f"TransactionDT {row['TransactionDT_min']:g} to {row['TransactionDT_max']:g}"
        )
    print("Integrity checks: all PASS")
    print(f"Assignments: {display_path(args.output)}")
    print(f"Evidence: {display_path(args.report)}")
    print("Assignment and input SHA-256 fingerprints are recorded in the evidence.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
