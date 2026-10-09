"""Send test-period transactions to the service in time order, as if arriving live.

    $env:INGEST_KEY = "<the ingest key>"          # PowerShell; never pass it as an argument
    python tests/scripts/replay_transactions.py --base http://<load-balancer-dns> --count 200

Reads the IEEE-CIS files in data/raw/ on this machine and sends the chosen transactions
to your own service, where they are scored and queued. No transaction data is written
to the repository; --out records only counts and score ranges.
"""

import argparse
from datetime import datetime, timezone
import json
import os
import ssl
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "analytics"))
MAX_BATCH = 50


def choose(data_dir, assignments, start, count):
    """(TransactionID, TransactionDT) for test-period transactions, earliest first."""
    split = pd.read_csv(assignments, dtype="string")
    wanted = set(split.loc[split["split"].eq("test"), "TransactionID"])
    if not wanted:
        raise ValueError("No test-period transactions in the assignments file.")
    times = []
    with pd.read_csv(data_dir / "train_transaction.csv", usecols=["TransactionID", "TransactionDT"],
                     dtype={"TransactionID": "string", "TransactionDT": "float64"}, chunksize=65536) as chunks:
        for chunk in chunks:
            times.append(chunk.loc[chunk["TransactionID"].isin(wanted)])
    frame = pd.concat(times).sort_values(["TransactionDT", "TransactionID"], kind="stable")
    chosen = frame.iloc[start:start + count]
    if chosen.empty:
        raise ValueError("No transactions in the requested range.")
    return [(str(tid), float(dt)) for tid, dt in zip(chosen["TransactionID"], chosen["TransactionDT"])]


def load_records(data_dir, chosen, bundle):
    from build_native_validation_queue import raw_validation_batches
    rules = json.loads((bundle / "preprocessing.json").read_text(encoding="utf-8"))
    found = {}
    for batch in raw_validation_batches(data_dir, [tid for tid, _ in chosen],
                                        {"source_columns": rules["source_columns"]}):
        for row in batch:
            found[row["TransactionID"]] = row
    missing = [tid for tid, _ in chosen if tid not in found]
    if missing:
        raise ValueError(f"{len(missing)} chosen transactions were not found in the source files.")
    return [{"TransactionID": tid, "TransactionDT": dt, "transaction": found[tid]["transaction"],
             "identity": found[tid]["identity"]} for tid, dt in chosen]


def send(base, key, records, batch=25, pause=1.0, progress=print, insecure=False):
    """Post records in batches; stop at the first rejected batch."""
    if not 1 <= batch <= MAX_BATCH:
        raise ValueError(f"Batch size must be 1 to {MAX_BATCH}.")
    context = ssl.create_default_context()
    if insecure:  # a self-signed certificate: encrypted, but the server is not verified
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    results = []
    for offset in range(0, len(records), batch):
        body = json.dumps({"transactions": records[offset:offset + batch]}).encode("utf-8")
        request = urllib.request.Request(base.rstrip("/") + "/api/transactions", data=body, method="POST",
                                         headers={"Content-Type": "application/json", "X-Ingest-Key": key})
        try:
            with urllib.request.urlopen(request, timeout=120, context=context) as response:
                results.extend(json.loads(response.read().decode("utf-8"))["results"])
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"Batch starting at {offset} was rejected with {error.code}: {detail}") from None
        progress(f"Sent {min(offset + batch, len(records))} of {len(records)}")
        if pause and offset + batch < len(records):
            time.sleep(pause)
    return results


def summarise(records, results, label):
    scores = pd.Series([r["fraud_score"] for r in results], dtype="float64")
    bands = pd.Series([r["risk_band"] for r in results]).value_counts()
    status = pd.Series([r["status"] for r in results]).value_counts()
    span = (records[-1]["TransactionDT"] - records[0]["TransactionDT"]) / 86_400 if records else 0.0
    lines = [
        f"Replay finished {datetime.now(timezone.utc).isoformat(timespec='seconds')} to {label}",
        f"Transactions sent: {len(results)}; created {int(status.get('created', 0))}, "
        f"already present {int(status.get('duplicate', 0))}",
        f"Test-period time covered: {span:.2f} days of transaction time, in time order",
        f"Risk bands: High {int(bands.get('High', 0))}, Medium {int(bands.get('Medium', 0))}, Low {int(bands.get('Low', 0))}",
        f"Score: median {scores.median():.4f}, 90th percentile {scores.quantile(0.9):.4f}, maximum {scores.max():.4f}",
    ]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", required=True)
    parser.add_argument("--count", type=int, default=200)
    parser.add_argument("--start", type=int, default=0, help="Offset into the test period, earliest first.")
    parser.add_argument("--batch", type=int, default=25)
    parser.add_argument("--pause", type=float, default=1.0, help="Seconds between batches.")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data/raw")
    parser.add_argument("--assignments", type=Path, default=ROOT / "data/processed/split_assignments.csv")
    parser.add_argument("--bundle", type=Path, default=ROOT / "src/models/scoring-model-v3")
    parser.add_argument("--label", default="the deployed service")
    parser.add_argument("--out", type=Path, help="Write the summary here; it contains no transaction data.")
    parser.add_argument("--insecure", action="store_true",
                        help="Accept a self-signed certificate; traffic is still encrypted.")
    args = parser.parse_args()
    key = os.environ.get("INGEST_KEY", "")
    if len(key) < 32:
        parser.error("Set the INGEST_KEY environment variable to the service's ingest key.")
    if not 1 <= args.count <= 5000 or args.start < 0:
        parser.error("Choose a count of 1 to 5000 and a non-negative start.")
    print("Choosing test-period transactions...", flush=True)
    chosen = choose(args.data_dir, args.assignments, args.start, args.count)
    print(f"Reading {len(chosen)} transactions from the source files...", flush=True)
    records = load_records(args.data_dir, chosen, args.bundle)
    try:
        results = send(args.base, key, records, args.batch, args.pause, insecure=args.insecure)
    except (RuntimeError, OSError) as error:
        print(f"Replay stopped: {error}", file=sys.stderr)
        return 1
    text = summarise(records, results, args.label)
    print(text, end="")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
        print(f"Saved: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
