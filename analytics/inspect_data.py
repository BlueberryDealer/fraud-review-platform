from pathlib import Path
from datetime import datetime, timezone
import platform
import pandas as pd

# Locate the project using this script's location.
root = Path(__file__).resolve().parent.parent
transaction_file = root / "data/raw/train_transaction.csv"
identity_file = root / "data/raw/train_identity.csv"

# Read only the headers to count all available columns.
transaction_columns = pd.read_csv(transaction_file, nrows=0).shape[1]
identity_columns = pd.read_csv(identity_file, nrows=0).shape[1]

# Read selected columns from every row.
print("Reading the dataset. Please wait...")
columns = ["TransactionID", "isFraud", "TransactionAmt", "TransactionDT"]
transactions = pd.read_csv(transaction_file, usecols=columns)
identity = pd.read_csv(identity_file, usecols=["TransactionID"])

# Count valid labels and identify missing or unexpected labels.
fraud_count = int((transactions["isFraud"] == 1).sum())
non_fraud_count = int((transactions["isFraud"] == 0).sum())
valid_count = fraud_count + non_fraud_count
invalid_count = len(transactions) - valid_count

fraud_rate = "N/A"
if valid_count > 0:
    fraud_rate = f"{fraud_count / valid_count * 100:.2f}%"

# Count repeated IDs, excluding missing IDs.
transaction_ids = transactions["TransactionID"].dropna()
identity_ids = identity["TransactionID"].dropna()
duplicate_transactions = int(transaction_ids.duplicated().sum())
duplicate_identity = int(identity_ids.duplicated().sum())

# Check how many transactions have additional identity information.
matched_rows = int(transactions["TransactionID"].isin(identity_ids).sum())

# Build a report containing measured results.
report = [
    "IEEE-CIS: INITIAL DATASET INSPECTION",
    f"Run time (UTC): {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
    (
        r"Command: .\.venv\Scripts\python.exe analytics/inspect_data.py"
        if platform.system() == "Windows"
        else "Command: ./.venv/bin/python analytics/inspect_data.py"
    ),
    f"Python: {platform.python_version()} | pandas: {pd.__version__}",
    "",
    "FILE SIZES",
]

total_bytes = 0
for file in [transaction_file, identity_file]:
    size = file.stat().st_size
    total_bytes += size
    report.append(f"{file.name}: {size:,} bytes ({size / 1_000_000:.2f} MB)")

report.extend([
    f"Combined extracted size: {total_bytes / 1_000_000:.2f} MB",
    "",
    "DATASET COUNTS",
    f"Transaction rows: {len(transactions):,}",
    f"Columns in transaction file: {transaction_columns}",
    f"Identity rows: {len(identity):,}",
    f"Columns in identity file: {identity_columns}",
    f"Repeated transaction IDs after first occurrence: {duplicate_transactions:,}",
    f"Repeated identity IDs after first occurrence: {duplicate_identity:,}",
    f"Transactions with an identity match: {matched_rows:,}",
    "",
    "FRAUD LABELS",
    f"Labelled non-fraudulent: {non_fraud_count:,}",
    f"Labelled fraudulent: {fraud_count:,}",
    f"Missing or invalid labels: {invalid_count:,}",
    f"Fraud rate among valid labels: {fraud_rate}",
    "",
    "MISSING VALUES IN THE FOUR SELECTED TRANSACTION COLUMNS",
    transactions[columns].isna().sum().to_string(),
])

# Print the results and save them as project evidence.
report_text = "\n".join(report) + "\n"
output_file = root / "evidence/data-inspection.txt"
output_file.parent.mkdir(parents=True, exist_ok=True)
output_file.write_text(report_text, encoding="utf-8")

print(report_text)
print("Saved:", output_file.relative_to(root))