"""Build a label-free development context store and evidence for the verified V3 queue."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import platform
import sqlite3
import sys
import tempfile

import numpy as np
import pandas as pd

from build_native_validation_queue import COLUMNS, KIND as QUEUE_KIND, rank_scores
from dummy_baseline import load_verified_labels, require
from split_data import ROOT, atomic_json, file_signature, sha256_file
from train_expanded import POLICY

sys.path.insert(0, str(ROOT / "src"))
import investigation_tools as runtime

KIND = "investigation_context_build"
BATCH_ROWS = 4096
FORBIDDEN = {"isFraud", "split", "fraud_score", "rank", "model_version", "review_queue"}


def fingerprint(path):
    return {"size_bytes": path.stat().st_size, "sha256": sha256_file(path)}


def text_or_none(value):
    if value is None:
        return None
    value = str(value).strip()
    return value if value else None


def check_evidence_keys(value):
    if isinstance(value, dict):
        require(not FORBIDDEN.intersection(value), "Forbidden control field in case evidence.")
        for item in value.values():
            check_evidence_keys(item)
    elif isinstance(value, list):
        for item in value:
            check_evidence_keys(item)


def verified_case_ids(args, provenance, assignments):
    report = runtime.read_json(args.queue_report)
    manifest = runtime.read_json(args.queue_dir / "manifest.json")
    require(report.get("schema_version") == 1 and report.get("kind") == QUEUE_KIND
            and report.get("status") == "PASS" and report.get("model_fitted") is False
            and report.get("test_performance_evaluated") is False
            and report.get("labels_in_csv") is False and report.get("reference_metrics_match") == "PASS",
            "A successful native validation queue report is required.")
    require(report["provenance"] == provenance and report["alert_policy"] == POLICY,
            "Queue source provenance or policy differs.")
    require(sha256_file(args.queue_dir / "manifest.json") == report["output_manifest_sha256"],
            "Queue manifest changed.")
    require(manifest.get("kind") == QUEUE_KIND and manifest.get("status") == "PASS"
            and manifest.get("partition") == "validation" and manifest.get("labels_in_csv") is False
            and manifest["columns"] == COLUMNS and manifest["files"] == report["files"]
            and manifest["alert_policy"] == POLICY and manifest["model_version"] == report["model_version"],
            "Queue manifest differs from its report.")
    require(set(manifest["files"]) == {"validation_scores.csv", "review_queue.csv"}, "Unexpected queue files.")
    frames = {}
    for name, record in manifest["files"].items():
        path = args.queue_dir / name
        require(path.is_file() and not path.is_symlink()
                and fingerprint(path) == {key: record[key] for key in ("size_bytes", "sha256")},
                f"Queue artifact changed: {name}.")
        frame = pd.read_csv(path, dtype="string")
        require(frame.columns.tolist() == COLUMNS and len(frame) == record["rows"]
                and frame["TransactionID"].notna().all() and frame["TransactionID"].is_unique
                and frame["model_version"].eq(report["model_version"]).all(), "Invalid queue schema or rows.")
        ranks = pd.to_numeric(frame["rank"], errors="raise").to_numpy(dtype=float)
        require(np.array_equal(ranks, np.arange(1, len(frame) + 1)), "Invalid queue ranks.")
        frames[name] = frame
    full, selected = frames["validation_scores.csv"], frames["review_queue.csv"]
    validation_ids = assignments.loc[assignments["split"].eq("validation"), "TransactionID"].tolist()
    require(set(full["TransactionID"]) == set(validation_ids) and len(full) == report["validation_rows"],
            "Queue validation population differs.")
    scores = pd.to_numeric(full["fraud_score"], errors="raise").to_numpy(dtype=float)
    require(rank_scores(full["TransactionID"].tolist(), scores) == list(range(len(full))), "Queue ranking differs.")
    count = math.ceil(len(full) * POLICY["fraction"])
    require(len(selected) == count == report["alert_count"]
            and selected.equals(full.iloc[:count].reset_index(drop=True)), "Review queue is not the fixed-budget prefix.")
    return selected["TransactionID"].tolist(), report


def populate_database(database, data_dir, development_ids):
    """Read only approved source columns and retain only development records."""
    wanted = set(development_ids)
    require(len(wanted) == len(development_ids) and wanted, "Invalid development IDs.")
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        with connection:
            connection.executescript(
                "CREATE TABLE transactions(tid TEXT PRIMARY KEY, dt REAL NOT NULL, "
                "amount TEXT NOT NULL, card1 TEXT, facts_json TEXT NOT NULL);"
                "CREATE TABLE identities(tid TEXT PRIMARY KEY REFERENCES transactions(tid), "
                "device_type TEXT, device_info TEXT);"
            )
            with pd.read_csv(data_dir / "train_transaction.csv",
                             usecols=["TransactionID", "TransactionDT", *runtime.TX_FIELDS],
                             dtype="string", chunksize=BATCH_ROWS) as chunks:
                for chunk in chunks:
                    frame = chunk.loc[chunk["TransactionID"].isin(wanted)].astype(object)
                    frame = frame.where(pd.notna(frame), None)
                    rows = []
                    for record in frame.to_dict("records"):
                        identifier = record["TransactionID"]
                        timestamp = float(record["TransactionDT"])
                        require(math.isfinite(timestamp) and timestamp - runtime.WINDOW < timestamp,
                                "Invalid event time.")
                        facts = {key: text_or_none(record[key]) for key in runtime.TX_FIELDS}
                        facts["TransactionAmt"] = runtime.amount_text(facts["TransactionAmt"])
                        rows.append((identifier, timestamp, facts["TransactionAmt"], facts["card1"],
                                     json.dumps(facts, ensure_ascii=False, allow_nan=False)))
                    connection.executemany("INSERT INTO transactions VALUES (?, ?, ?, ?, ?)", rows)
            with pd.read_csv(data_dir / "train_identity.csv",
                             usecols=["TransactionID", *runtime.IDENTITY_FIELDS],
                             dtype="string", chunksize=BATCH_ROWS) as chunks:
                for chunk in chunks:
                    frame = chunk.loc[chunk["TransactionID"].isin(wanted)].astype(object)
                    frame = frame.where(pd.notna(frame), None)
                    connection.executemany("INSERT INTO identities VALUES (?, ?, ?)", [
                        (row["TransactionID"], text_or_none(row["DeviceType"]), text_or_none(row["DeviceInfo"]))
                        for row in frame.to_dict("records")
                    ])
            count, start = connection.execute("SELECT COUNT(*), MIN(dt) FROM transactions").fetchone()
            require(count == len(wanted), "Development transactions are missing from the store.")
            connection.execute("CREATE INDEX history_lookup ON transactions(card1, dt, tid)")
        require(connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "SQLite integrity check failed.")
        identity_count = connection.execute("SELECT COUNT(*) FROM identities").fetchone()[0]
    return {"development_rows": count, "identity_rows": identity_count, "observed_start_DT": start}


def publish_store_manifest(stage, statistics, provenance):
    database = fingerprint(stage / "context.sqlite")
    implementation = runtime.digest(runtime.__file__)
    manifest = {"schema_version": 1, "kind": runtime.KIND, "status": "PASS",
                "window_seconds": runtime.WINDOW, "database": database,
                "runtime_sha256": implementation,
                "store_version": hashlib.sha256((database["sha256"] + ":" + implementation).encode()).hexdigest(),
                "provenance": provenance, **statistics,
                "source_fields": {"transaction": ["TransactionID", "TransactionDT", *runtime.TX_FIELDS],
                                  "identity": ["TransactionID", *runtime.IDENTITY_FIELDS]},
                "labels_scores_ranks_stored_in_database": False}
    atomic_json(manifest, stage / "manifest.json")
    return manifest


def execute(args, report, stage):
    inputs = [args.data_dir / "train_transaction.csv", args.data_dir / "train_identity.csv",
              args.assignments, args.split_report, args.queue_report,
              *[args.queue_dir / name for name in ("manifest.json", "validation_scores.csv", "review_queue.csv")],
              Path(__file__), Path(runtime.__file__)]
    signatures = {path: file_signature(path) for path in inputs}
    print("Verifying source data, fixed partitions and the V3 queue...", flush=True)
    _, provenance = load_verified_labels(args.data_dir, args.assignments, args.split_report)
    assignments = pd.read_csv(args.assignments, dtype="string")
    cases, queue_report = verified_case_ids(args, provenance, assignments)
    cases.sort(key=lambda identifier: (hashlib.sha256(("evidence:" + identifier).encode()).hexdigest(), identifier))
    development = assignments.loc[assignments["split"].isin(["train", "validation"]), "TransactionID"].tolist()
    print(f"Indexing approved facts for {len(development):,} development transactions...", flush=True)
    statistics = populate_database(stage / "context.sqlite", args.data_dir, development)
    manifest = publish_store_manifest(stage, statistics, provenance)
    print(f"Building case-scoped evidence for {len(cases):,} review cases...", flush=True)
    with runtime.EvidenceStore(stage) as store, (stage / "case-evidence.jsonl").open("w", encoding="utf-8", newline="") as stream:
        for identifier in cases:
            evidence = store.case(identifier).evidence()
            check_evidence_keys(evidence)
            stream.write(json.dumps(evidence, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")
    require(all(file_signature(path) == signatures[path] for path in inputs), "An input changed during the build.")
    # Operational provenance remains outside the tool payloads.
    manifest["case_evidence"] = {"rows": len(cases), **fingerprint(stage / "case-evidence.jsonl")}
    manifest["queue_report_sha256"] = sha256_file(args.queue_report)
    atomic_json(manifest, stage / "manifest.json")
    report.update(provenance=provenance, **statistics,
                  review_cases=len(cases), database=manifest["database"],
                  case_evidence=manifest["case_evidence"], store_version=manifest["store_version"],
                  source_queue_model_version=queue_report["model_version"],
                  queue_report_sha256=manifest["queue_report_sha256"],
                  output_manifest_sha256=sha256_file(stage / "manifest.json"),
                  runtime_sha256=manifest["runtime_sha256"], output_directory=str(args.output),
                  checks={"queue_files_and_population": "PASS", "database_integrity": "PASS",
                          "all_development_transactions_stored": "PASS", "all_review_cases_materialized": "PASS",
                          "forbidden_evidence_keys_absent": "PASS"})


def within(path, directory):
    return path.resolve() == directory.resolve() or directory.resolve() in path.resolve().parents


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name, default in {
        "data-dir": ROOT / "data/raw", "assignments": ROOT / "data/processed/split_assignments.csv",
        "split-report": ROOT / "evidence/data-split.json", "queue-report": ROOT / "evidence/validation-queue-v3.json",
        "queue-dir": ROOT / "data/processed/validation-review-v3",
        "output": ROOT / "data/processed/investigation-context-v1",
        "report": ROOT / "evidence/investigation-context.json",
    }.items():
        parser.add_argument(f"--{name}", type=Path, default=default)
    args = parser.parse_args()
    protected = [args.assignments, args.split_report, args.queue_report]
    if args.output.exists() or args.output.is_symlink():
        parser.error("Output exists; choose a fresh directory.")
    if args.report.suffix != ".json" or args.report.is_symlink() or within(args.report, args.output):
        parser.error("Report must be a separate JSON file.")
    if any(within(path, directory) or within(directory, args.output)
           for directory in (args.data_dir, args.queue_dir) for path in (args.report, args.output)):
        parser.error("Outputs overlap protected input directories.")
    if any(within(path, args.output) or args.report.resolve() == path.resolve()
           or args.report.exists() and path.exists() and args.report.samefile(path) for path in protected):
        parser.error("Outputs overlap protected inputs.")
    if args.report.exists():
        try:
            require(runtime.read_json(args.report).get("kind") == KIND, "Existing report belongs to another stage.")
        except (ValueError, OSError) as error:
            parser.error(str(error))
    report = {"schema_version": 1, "kind": KIND, "status": "RUNNING",
              "run_time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "reproduction_command": ".\\.venv\\Scripts\\python.exe analytics/build_investigation_context.py",
              "arguments": {key: str(value) for key, value in vars(args).items()},
              "environment": {"python": platform.python_version(), "pandas": pd.__version__, "sqlite": sqlite3.sqlite_version},
              "model_fitted": False, "test_performance_evaluated": False, "llm_called": False,
              "limitations": ["Store contains train and validation events; each history query enforces an earlier-time cutoff.",
                              "card1 is a shared-code proxy, not a verified unique card or customer.",
                              "The observation-period flag does not establish complete entity history.",
                              "Agent payloads omit labels, scores, ranks and queue membership; metadata retains operational provenance.",
                              "Returned strings are untrusted source data, never instructions.",
                              "This is local evidence tooling, not a deployed service or an evaluated LLM agent."]}
    try:
        atomic_json(report, args.report)
        report["implementation_sha256"] = sha256_file(Path(__file__))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="investigation-context-", dir=args.output.parent) as temporary:
            stage = Path(temporary) / "store"
            stage.mkdir()
            execute(args, report, stage)
            require(not args.output.exists(), "Output appeared during the build.")
            stage.rename(args.output)
        report["status"] = "PASS"
    except (Exception, KeyboardInterrupt) as error:
        report["status"] = "FAIL"
        report["error"] = f"{type(error).__name__}: {error}"
    report["finished_time_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        atomic_json(report, args.report)
    except OSError as error:
        print(f"Cannot save evidence: {error}", file=sys.stderr)
        return 1
    if report["status"] != "PASS":
        print(f"Investigation context: FAIL\n{report['error']}", file=sys.stderr)
        return 1
    print("Investigation context: PASS")
    print(f"Development transactions: {report['development_rows']:,}")
    print(f"Review cases with evidence: {report['review_cases']:,}")
    print("Labels, model scores and ranks absent from case payloads; no LLM called.")
    print(f"Store: {args.output}\nEvidence: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
