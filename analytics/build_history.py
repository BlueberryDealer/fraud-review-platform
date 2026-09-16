"""Build label-free card1 history for training and validation transactions."""

import argparse
from collections import deque
from datetime import datetime, timezone
from decimal import Decimal, DecimalException, Inexact, localcontext
import hashlib
import json
import math
from pathlib import Path
import platform
import shlex
import subprocess
import sys
import time

import numpy as np
import pandas as pd

from dummy_baseline import check_ids, load_verified_labels, require
from split_data import ROOT, atomic_csv, atomic_json, file_signature, sha256_file

WINDOW = 86_400
CHUNK_ROWS = 100_000
DECIMAL_PRECISION = 50
SOURCE_COLUMNS = ["TransactionID", "TransactionDT", "TransactionAmt", "card1"]
FEATURE_COLUMNS = ["card1_group_available", "card1_prior_24h_count", "card1_prior_24h_amount_sum",
                   "card1_prior_24h_amount_mean", "card1_prior_24h_amount_max"]
CONTEXT_COLUMNS = ["history_window_within_observed_period", "card1_prior_24h_first_DT", "card1_prior_24h_last_DT"]
OUTPUT_COLUMNS = ["TransactionID", "split", "TransactionDT", "TransactionAmt", "card1",
                  *FEATURE_COLUMNS, *CONTEXT_COLUMNS]
IMPLEMENTATIONS = ("build_history.py", "dummy_baseline.py", "split_data.py", "inspect_data.py")


def display_path(path):
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.name


def normalize_source(frame):
    """Convert only explicitly allowed fields; labels and other features never enter the calculation."""
    require(set(SOURCE_COLUMNS + ["split"]).issubset(frame.columns), "Missing history source columns.")
    source = frame[SOURCE_COLUMNS + ["split"]].copy()
    source["TransactionID"] = source["TransactionID"].astype("string")
    check_ids(source, "History source")
    require(len(source) > 0, "History source is empty.")
    require(source["split"].isin(["train", "validation"]).all(), "History source must contain development rows only.")
    times = pd.to_numeric(source["TransactionDT"], errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan)
    require(np.isfinite(times).all(), "TransactionDT must be finite and present.")
    require((times - WINDOW < times).all(), "TransactionDT precision cannot represent the history window.")
    text = source["TransactionAmt"].astype("string").str.strip()
    values = pd.to_numeric(text, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan)
    require(np.isfinite(values).all() and (values >= 0).all(), "TransactionAmt must be finite, nonnegative and present.")
    amounts = [Decimal(value) for value in text]
    require(all(value.is_finite() and value >= 0 for value in amounts), "Invalid exact amount representation.")
    source["TransactionDT"] = times
    source["TransactionAmt"] = values
    source["card1"] = source["card1"].astype("string").str.strip().replace("", pd.NA)
    source["_amount_decimal"] = amounts
    source = source.sort_values(["TransactionDT", "TransactionID"], kind="stable").reset_index(drop=True)
    if set(source["split"]) == {"train", "validation"}:
        require(source.loc[source["split"].eq("train"), "TransactionDT"].max()
                < source.loc[source["split"].eq("validation"), "TransactionDT"].min(),
                "Training must strictly precede validation.")
    return source


def finite_total(total):
    value = float(total)
    require(math.isfinite(value) and value >= 0, "History amount sum is not representable as a finite nonnegative float.")
    return value


def compute_history(frame):
    """Per-group sliding window [t-86400,t), with every equal-time row queried before insertion."""
    source = normalize_source(frame)
    size = len(source)
    times = source["TransactionDT"].to_numpy()
    amounts = source["_amount_decimal"].to_numpy()
    is_validation = source["split"].eq("validation").to_numpy()
    available = source["card1"].notna().to_numpy()
    count = np.full(size, -1, dtype=np.int64)
    total_out, mean_out, max_out, first_out, last_out = [np.full(size, np.nan) for _ in range(5)]
    validation_with_validation_history = 0
    groups = source.groupby("card1", sort=False, dropna=True).indices
    with localcontext() as context:
        context.prec = DECIMAL_PRECISION
        context.traps[Inexact] = True  # Fail rather than silently round running additions/subtractions.
        for indices in groups.values():
            group_times = times[indices]
            left = start = validation_in_window = 0
            total = Decimal(0)
            maximum = deque()
            while start < len(indices):
                current_time = group_times[start]
                stop = start + 1
                while stop < len(indices) and group_times[stop] == current_time:
                    stop += 1
                while left < start and group_times[left] < current_time - WINDOW:
                    old = indices[left]
                    total -= amounts[old]
                    validation_in_window -= int(is_validation[old])
                    left += 1
                while maximum and maximum[0] < left:
                    maximum.popleft()
                if left == start:
                    total = Decimal(0)
                query_rows = indices[start:stop]
                prior_count = start - left
                count[query_rows] = prior_count
                total_out[query_rows] = finite_total(total)
                if prior_count:
                    mean_out[query_rows] = total_out[query_rows] / prior_count
                    max_out[query_rows] = float(amounts[indices[maximum[0]]])
                    first_out[query_rows] = group_times[left]
                    last_out[query_rows] = group_times[start - 1]
                    require(current_time - WINDOW <= group_times[left] <= group_times[start - 1] < current_time,
                            "A history row violated the time window.")
                    if validation_in_window:
                        validation_with_validation_history += int(is_validation[query_rows].sum())
                # Only after all equal-time rows have their results may any enter future history.
                for position in range(start, stop):
                    row = indices[position]
                    total += amounts[row]
                    validation_in_window += int(is_validation[row])
                    while maximum and amounts[indices[maximum[-1]]] <= amounts[row]:
                        maximum.pop()
                    maximum.append(position)
                start = stop
    result = source[["TransactionID", "split", "TransactionDT", "TransactionAmt", "card1"]].copy()
    result["card1_group_available"] = available.astype(np.int8)
    result["card1_prior_24h_count"] = pd.Series(count).mask(count < 0).astype("Int64")
    for column, values in zip(FEATURE_COLUMNS[2:] + CONTEXT_COLUMNS[1:],
                              (total_out, mean_out, max_out, first_out, last_out)):
        result[column] = values
    # Describes the supplied observation period only, not completeness of a person's history.
    result[CONTEXT_COLUMNS[0]] = (times - WINDOW >= times.min()).astype(np.int8)
    result = result[OUTPUT_COLUMNS]
    present = count > 0
    empty = count == 0
    integrity = {
        "every_development_id_preserved_once": len(result) == len(frame) and result.TransactionID.is_unique,
        "history_strictly_precedes_current_time": bool((last_out[present] < times[present]).all()),
        "history_within_inclusive_lower_boundary": bool((first_out[present] >= times[present] - WINDOW).all()),
        "missing_groups_have_unknown_history": bool(np.isnan(total_out[~available]).all() and (count[~available] == -1).all()),
        "known_empty_groups_have_zero_count_and_sum": bool((total_out[empty] == 0).all()),
        "empty_or_unknown_means_and_maxima_are_missing": bool(np.isnan(mean_out[~present]).all() and np.isnan(max_out[~present]).all()),
        "nonempty_aggregates_are_finite": bool(all(np.isfinite(values[present]).all() for values in (total_out, mean_out, max_out))),
        "no_label_or_model_score_output": "isFraud" not in result and "score" not in result,
        "no_test_rows_output": bool(result["split"].isin(["train", "validation"]).all()),
    }
    require(all(integrity.values()), "History integrity check failed.")
    partitions = {}
    for name in ("train", "validation"):
        mask = source["split"].eq(name).to_numpy()
        partitions[name] = {
            "rows": int(mask.sum()), "missing_group_rows": int((mask & ~available).sum()),
            "known_group_no_prior_rows_in_window": int((mask & empty).sum()),
            "rows_with_prior_history": int((mask & present).sum()),
            "window_starts_before_observation_period": int((mask & (times - WINDOW < times.min())).sum()),
            "maximum_prior_count": int(count[mask & available].max()) if (mask & available).any() else None,
        }
    return result, {"integrity_checks": integrity, "partitions": partitions,
                    "group_count": len(groups), "observed_period_start_DT": float(times.min()),
                    "validation_rows_using_prior_validation_events": validation_with_validation_history}


def check_against_reference(frame, result, limit=100):
    """Independent direct filtering of a deterministic sample; never use labels for sampling."""
    source = normalize_source(frame).set_index("TransactionID")
    actual = result.set_index("TransactionID")
    require(source.index.equals(actual.index), "Reference check ID ordering differs.")
    # Include period boundaries and highest count, then fill by a deterministic ID hash.
    selected = []
    for name in ("train", "validation"):
        ids = source.index[source["split"].eq(name)].tolist()
        if ids:
            selected.extend([ids[0], ids[-1]])
    known = actual["card1_prior_24h_count"].dropna()
    if len(known):
        selected.append(known.idxmax())
    missing = actual.index[actual["card1_group_available"].eq(0)].tolist()
    if missing:
        selected.append(missing[0])
    ranked = sorted(source.index, key=lambda value: (hashlib.sha256(f"2006:{value}".encode()).hexdigest(), value))
    selected = list(dict.fromkeys(selected + ranked))[:limit]
    times = source["TransactionDT"]
    for transaction_id in selected:
        row = source.loc[transaction_id]
        recorded = actual.loc[transaction_id]
        if pd.isna(row.card1):
            require(recorded[FEATURE_COLUMNS[1:] + CONTEXT_COLUMNS[1:]].isna().all(), "Reference: missing group was pooled.")
            continue
        matches = source.loc[source.card1.eq(row.card1).fillna(False)
                             & times.ge(row.TransactionDT - WINDOW) & times.lt(row.TransactionDT)]
        with localcontext() as context:
            context.prec = DECIMAL_PRECISION
            context.traps[Inexact] = True
            total = sum(matches["_amount_decimal"], Decimal(0))
        expected = {"card1_prior_24h_count": len(matches), "card1_prior_24h_amount_sum": finite_total(total),
                    "card1_prior_24h_amount_mean": finite_total(total) / len(matches) if len(matches) else None,
                    "card1_prior_24h_amount_max": float(max(matches["_amount_decimal"])) if len(matches) else None,
                    "card1_prior_24h_first_DT": float(matches.TransactionDT.min()) if len(matches) else None,
                    "card1_prior_24h_last_DT": float(matches.TransactionDT.max()) if len(matches) else None}
        for field, value in expected.items():
            require(pd.isna(recorded[field]) if value is None else float(recorded[field]) == value,
                    f"History disagrees with direct reference calculation: {field}.")
    return {"status": "PASS", "rows_checked": len(selected),
            "method": "Direct same-code filtering with inclusive lower and exclusive upper time bounds; no labels",
            "sample_policy": "Period endpoints, largest prior count, a missing group if available; fill by SHA256('2006:' + TransactionID), cap 100",
            "selected_ids_sha256": hashlib.sha256("\n".join(selected).encode()).hexdigest()}


def load_history_source(data_dir, assignments_path, split_report):
    labels, provenance = load_verified_labels(data_dir, assignments_path, split_report)
    del labels  # Integrity validation only: no labels are passed to history construction.
    assignments = pd.read_csv(assignments_path, dtype="string")
    development = assignments.loc[assignments["split"].isin(["train", "validation"])]
    ids = set(development.TransactionID)
    pieces = []
    for chunk in pd.read_csv(data_dir / "train_transaction.csv", usecols=SOURCE_COLUMNS,
                             dtype="string", chunksize=CHUNK_ROWS):
        pieces.append(chunk.loc[chunk.TransactionID.isin(ids)])
    source = pd.concat(pieces, ignore_index=True)
    check_ids(source, "Development history source")
    require(set(source.TransactionID) == ids, "Development history IDs differ from assignments.")
    source = source.merge(development, on="TransactionID", validate="one_to_one")
    return source, provenance


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data/raw")
    parser.add_argument("--assignments", type=Path, default=ROOT / "data/processed/split_assignments.csv")
    parser.add_argument("--split-report", type=Path, default=ROOT / "evidence/data-split.json")
    parser.add_argument("--output", type=Path, default=ROOT / "data/processed/card1-history.csv")
    parser.add_argument("--report", type=Path, default=ROOT / "evidence/history-features.json")
    args = parser.parse_args()
    inputs = [args.data_dir / "train_transaction.csv", args.data_dir / "train_identity.csv", args.assignments, args.split_report]
    protected = [*inputs, *[ROOT / "analytics" / filename for filename in IMPLEMENTATIONS],
                 *[ROOT / "evidence" / name for name in ("data-inspection.txt", "data-split.json", "feature-audit.json",
                  "dummy-baseline.json", "logistic-baseline.json", "xgboost-baseline.json", "expanded-comparison.json")]]
    def aliases(left, right):
        return left.resolve() == right.resolve() or (left.exists() and right.exists() and left.samefile(right))
    if aliases(args.output, args.report) or any(aliases(destination, path) for destination in (args.output, args.report) for path in protected):
        parser.error("History outputs cannot overwrite inputs, prior evidence, implementation files or each other.")
    command = ([".\\.venv\\Scripts\\python.exe"] if sys.platform == "win32" else ["python"])
    command += ["analytics/build_history.py", *sys.argv[1:]]
    report = {
        "schema_version": 1, "status": "RUNNING", "run_time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reproduction_command": subprocess.list2cmdline(command) if sys.platform == "win32" else shlex.join(command),
        "environment": {"python": platform.python_version(), "pandas": pd.__version__, "numpy": np.__version__},
        "implementation_sha256": {name: sha256_file(Path(__file__).with_name(name)) for name in IMPLEMENTATIONS},
        "feature_set": "card1_history_v1", "model_fitted": False, "test_performance_evaluated": False,
        "output_file": None,
        "policy": {
            "output_partitions": ["train", "validation"], "grouping": "Equal nonmissing stripped card1 strings; missing keys never pooled",
            "entity_interpretation": "Shared card-related code; not a verified unique card, account or person",
            "window_TransactionDT_units": WINDOW, "window_bounds": "current_DT - 86400 <= prior_DT < current_DT",
            "time_interpretation": "24-hour window under the TransactionDT seconds convention; no calendar dates inferred",
            "same_timestamp_policy": "Every equal-time transaction is excluded from every other's history",
            "current_transaction_excluded": True, "labels_used_for_history": False,
            "validation_context": "Training events and strictly earlier validation events; no validation labels",
            "availability_assumption": "All strictly earlier supplied events are available at the current event time; ingestion delay is not modelled",
            "observation_boundary": "No unseen pre-dataset history; flag windows whose lower bound precedes the earliest training event",
            "missing_group": "group_available=0; count, sum, mean, max, first_DT and last_DT are missing",
            "known_empty_window": "count=0 and sum=0; mean, max, first_DT and last_DT are missing",
            "amount_arithmetic": "Decimal running sums with precision 50 and inexact-operation rejection; aggregate values serialized as float64",
            "chunk_rows": CHUNK_ROWS, "model_feature_columns": FEATURE_COLUMNS, "context_columns": CONTEXT_COLUMNS,
        },
        "limitations": [
            "This validates history construction, not predictive usefulness, an agent implementation or fraud reasoning quality.",
            "Shared card1 codes can combine unrelated transactions; absence of a matching event means none observed under this grouping and window.",
            "The observation-period flag does not prove complete coverage of any person's or card's activity.",
            "Earlier validation events may update feature state in this replay; model weights and preprocessing must still be fitted only on training data.",
            "No prior-fraud rates, account histories, label propagation assumptions or model scores are used.",
            "The integrity loader reads labels to verify the saved split; history source selection and calculations do not use labels.",
            "Source bytes are fingerprinted in full; test rows are excluded from the history source and outputs.",
            "The 100-row direct reference check is a sampled implementation check, not an exhaustive independent recomputation.",
            "RUNNING or FAIL makes any older output CSV invalid for the attempted run; consumers must verify a PASS report and its output hash.",
        ],
    }
    started = time.perf_counter()
    try:
        atomic_json(report, args.report)
        signatures = {path: file_signature(path) for path in inputs}
        print("Verifying source fingerprints and chronological assignments...", flush=True)
        source, provenance = load_history_source(args.data_dir, args.assignments, args.split_report)
        print(f"Building strictly earlier card1 history for {len(source):,} development transactions...", flush=True)
        result, evidence = compute_history(source)
        print("Checking history against an independent direct-filter sample...", flush=True)
        reference_check = check_against_reference(source, result)
        require(all(file_signature(path) == signatures[path] for path in inputs), "An input changed during history construction.")
        checksum = atomic_csv(result, args.output)
        report.update(status="PASS", provenance=provenance, **evidence, reference_check=reference_check,
                      output_file={"path": display_path(args.output), "rows": len(result), "columns": OUTPUT_COLUMNS,
                                   "size_bytes": args.output.stat().st_size, "sha256": checksum})
    except (Exception, KeyboardInterrupt) as error:
        report["status"] = "FAIL"
        report["output_file"] = None
        report["error"] = f"{type(error).__name__}: {error}"
    report["elapsed_seconds"] = time.perf_counter() - started
    report["finished_time_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        atomic_json(report, args.report)
    except OSError as error:
        print(f"Unable to save history evidence: {error}", file=sys.stderr)
        return 1
    if report["status"] != "PASS":
        print(f"History build: FAIL\n{report['error']}", file=sys.stderr)
        return 1
    print("History build: PASS")
    for name, part in report["partitions"].items():
        print(f"{name}: {part['rows']:,} rows; with prior history {part['rows_with_prior_history']:,}; "
              f"known group / empty window {part['known_group_no_prior_rows_in_window']:,}; "
              f"missing group {part['missing_group_rows']:,}")
    print(f"Direct reference check: PASS ({reference_check['rows_checked']} rows)")
    print("No model fitted; no test performance evaluated.")
    print(f"Features: {display_path(args.output)}\nEvidence: {display_path(args.report)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
