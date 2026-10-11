"""Inspect IEEE-CIS training inputs and return a failing exit code for invalid data."""

import argparse
from datetime import datetime, timezone
from pathlib import Path
import platform
import shlex
import subprocess
import sys

import pandas as pd


ROOT = Path(__file__).resolve().parent.parent
COLUMNS = ["TransactionID", "isFraud", "TransactionAmt", "TransactionDT"]


def inspect_dataset(data_dir):
    """Return measured report lines and validation errors. Do not modify the CSVs."""
    transaction_file = data_dir / "train_transaction.csv"
    identity_file = data_dir / "train_identity.csv"
    headers = {}

    for path, required in [(transaction_file, COLUMNS), (identity_file, ["TransactionID"])]:
        if not path.is_file():
            raise ValueError(f"Required input file is missing: {path.name}")
        headers[path.name] = pd.read_csv(path, nrows=0).columns
        missing = sorted(set(required) - set(headers[path.name]))
        if missing:
            raise ValueError(f"{path.name}: missing required columns: {', '.join(missing)}")

    # IDs are identifiers, so read both sides as strings for consistent matching.
    transactions = pd.read_csv(transaction_file, usecols=COLUMNS, dtype={"TransactionID": "string"})
    identity = pd.read_csv(identity_file, usecols=["TransactionID"], dtype={"TransactionID": "string"})
    errors = []
    if transactions.empty:
        errors.append("train_transaction.csv contains no transaction rows.")

    valid_ids = {}
    duplicates = {}
    missing_ids = {}
    for name, frame in [("transactions", transactions), ("identity", identity)]:
        ids = frame["TransactionID"]
        missing = ids.isna() | ids.str.strip().eq("").fillna(False)
        missing_ids[name] = int(missing.sum())
        valid_ids[name] = ids[~missing]
        duplicates[name] = int(valid_ids[name].duplicated().sum())
        if missing_ids[name]:
            errors.append(f"{name}: {missing_ids[name]} missing or blank TransactionID values.")
        if duplicates[name]:
            errors.append(f"{name}: {duplicates[name]} repeated TransactionID values after the first occurrence.")

    labels = pd.to_numeric(transactions["isFraud"], errors="coerce")
    fraud_count = int(labels.eq(1).sum())
    non_fraud_count = int(labels.eq(0).sum())
    invalid_count = int((~labels.isin([0, 1])).sum())
    if invalid_count:
        errors.append(f"isFraud: {invalid_count} missing or invalid labels; only 0 and 1 are allowed.")

    invalid_numbers = {}
    for column in ["TransactionAmt", "TransactionDT"]:
        values = pd.to_numeric(transactions[column], errors="coerce")
        invalid = values.isna() | values.isin([float("inf"), float("-inf")])
        invalid_numbers[column] = int(invalid.sum())
        if invalid_numbers[column]:
            errors.append(f"{column}: {invalid_numbers[column]} values are missing, nonnumeric or infinite.")

    matched_rows = int(transactions["TransactionID"].isin(valid_ids["identity"]).sum())
    orphan_identity_rows = int((~valid_ids["identity"].isin(valid_ids["transactions"])).sum())
    if orphan_identity_rows:
        errors.append(f"identity: {orphan_identity_rows} rows refer to IDs absent from the transaction file.")

    valid_count = fraud_count + non_fraud_count
    fraud_rate = f"{fraud_count / valid_count * 100:.2f}%" if valid_count else "N/A"
    coverage = f"{matched_rows / len(transactions) * 100:.2f}%" if len(transactions) else "N/A"
    report = ["FILE SIZES"]
    total_bytes = 0
    for path in [transaction_file, identity_file]:
        size = path.stat().st_size
        total_bytes += size
        report.append(f"{path.name}: {size:,} bytes ({size / 1_000_000:.2f} MB)")

    report.extend([
        f"Combined extracted size: {total_bytes / 1_000_000:.2f} MB",
        "", "DATASET COUNTS",
        f"Transaction rows: {len(transactions):,}",
        f"Columns in transaction file: {len(headers[transaction_file.name])}",
        f"Identity rows: {len(identity):,}",
        f"Columns in identity file: {len(headers[identity_file.name])}",
        f"Missing or blank transaction IDs: {missing_ids['transactions']:,}",
        f"Missing or blank identity IDs: {missing_ids['identity']:,}",
        f"Repeated transaction IDs after first occurrence: {duplicates['transactions']:,}",
        f"Repeated identity IDs after first occurrence: {duplicates['identity']:,}",
        f"Transactions with an identity match: {matched_rows:,}",
        f"Identity match coverage: {coverage}",
        f"Identity rows without a transaction: {orphan_identity_rows:,}",
        "", "FRAUD LABELS",
        f"Labelled non-fraudulent: {non_fraud_count:,}",
        f"Labelled fraudulent: {fraud_count:,}",
        f"Missing or invalid labels: {invalid_count:,}",
        f"Fraud rate among valid labels: {fraud_rate}",
        "", "INVALID NUMERIC VALUES",
        f"TransactionAmt: {invalid_numbers['TransactionAmt']:,}",
        f"TransactionDT: {invalid_numbers['TransactionDT']:,}",
        "", "MISSING VALUES IN THE FOUR SELECTED TRANSACTION COLUMNS",
        transactions[COLUMNS].isna().sum().to_string(),
    ])
    return report, errors


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data/raw")
    parser.add_argument("--output", type=Path, default=ROOT / "evidence/data-inspection.txt")
    args = parser.parse_args(argv)

    # Refuse an output location that would overwrite an input CSV.
    for name in ["train_transaction.csv", "train_identity.csv"]:
        if args.output.resolve() == (args.data_dir / name).resolve():
            parser.error("The report output must not overwrite an input CSV.")

    windows = platform.system() == "Windows"
    interpreter = r".\.venv\Scripts\python.exe" if windows else "./.venv/bin/python"
    command_parts = [interpreter, "analytics/inspect_data.py", *argv]
    command = subprocess.list2cmdline(command_parts) if windows else shlex.join(command_parts)
    report = [
        "IEEE-CIS: DATASET INSPECTION AND VALIDATION",
        f"Run time (UTC): {datetime.now(timezone.utc).isoformat(timespec="seconds")}",
        f"Reproduce from the repository root: {command}",
        f"Python: {platform.python_version()} | pandas: {pd.__version__}",
        "Scope: four selected transaction columns and the identity join key.",
        "This does not validate every feature or measure fraud-model performance.",
        "Transactions without identity records are allowed.",
        "Every supplied identity record must reference a supplied transaction.",
        "",
    ]

    print("Reading the dataset. Please wait...")
    try:
        measured_lines, errors = inspect_dataset(args.data_dir)
    except (OSError, ValueError) as error:
        measured_lines = ["Inspection could not finish; complete row counts are unavailable."]
        errors = [f"Input read/schema error: {error}"]

    report.extend([f"Validation status: {'FAIL' if errors else 'PASS'}", ""])
    if errors:
        report.extend(["VALIDATION ERRORS", *[f"- {error}" for error in errors], ""])
    report.extend(measured_lines)
    report_text = "\n".join(report) + "\n"

    # A failed run also writes a fresh FAIL report, replacing any stale PASS report.
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report_text, encoding="utf-8")
    print(report_text)
    print(f"Saved report: {args.output.name}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())