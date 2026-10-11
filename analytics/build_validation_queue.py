"""Score validation transactions with the saved model and build a fixed-budget queue."""

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import sys
import tempfile

import numpy as np
import pandas as pd

from dummy_baseline import load_verified_labels, require
from export_scoring_model import raw_validation_batches
from split_data import ROOT, atomic_json, file_signature, sha256_file
from train_expanded import POLICY
from train_history_ablation import equivalent
from train_logistic import evaluate_scores

sys.path.insert(0, str(ROOT / "src"))
from fraud_scoring import Scorer, read_json

KIND = "validation_review_queue"
COLUMNS = ["TransactionID", "rank", "fraud_score", "model_version"]


def rank_scores(ids, scores):
    """Score descending, then the existing seeded hash and string ID."""
    scores = np.asarray(scores, dtype=np.float64)
    require(len(ids) > 0 and scores.shape == (len(ids),), "Invalid score shape.")
    require(all(isinstance(value, str) and value for value in ids), "Invalid IDs.")
    require(len(set(ids)) == len(ids), "Duplicate IDs.")
    require(
        np.isfinite(scores).all() and ((scores >= 0) & (scores <= 1)).all(),
        "Scores must be finite and between zero and one.",
    )
    return sorted(
        range(len(ids)),
        key=lambda i: (
            -float(scores[i]),
            hashlib.sha256(f"2006:{ids[i]}".encode("utf-8")).hexdigest(),
            ids[i],
        ),
    )


def validation_labels(data_dir, ids):
    """Align validation labels by exact ID; do not return other periods."""
    lookup = pd.Index(ids)
    target = np.full(len(ids), -1, dtype=np.int8)
    seen = np.zeros(len(ids), dtype=bool)

    for chunk in pd.read_csv(
        data_dir / "train_transaction.csv",
        usecols=["TransactionID", "isFraud"],
        dtype="string",
        chunksize=65536,
    ):
        positions = lookup.get_indexer(chunk.TransactionID)
        keep = positions >= 0
        positions = positions[keep]
        require(
            len(np.unique(positions)) == len(positions) and not seen[positions].any(),
            "Duplicate validation label IDs.",
        )
        values = pd.to_numeric(chunk.loc[keep, "isFraud"], errors="raise")
        values = values.to_numpy(dtype=np.float64)
        require(np.isin(values, [0, 1]).all(), "Invalid validation labels.")
        target[positions] = values.astype(np.int8)
        seen[positions] = True

    require(seen.all(), "Missing validation labels.")
    return target


def write_scores(path, ids, scores, order, model_version):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(COLUMNS)
        for rank, position in enumerate(order, start=1):
            writer.writerow([
                ids[position],
                rank,
                format(float(scores[position]), ".17g"),
                model_version,
            ])


def execute(args, report, stage):
    bundle_files = [
        args.bundle / name
        for name in (
            "manifest.json", "model.ubj",
            "preprocessing.json", "synthetic-request.json",
        )
    ]
    inputs = [
        args.data_dir / "train_transaction.csv",
        args.data_dir / "train_identity.csv",
        args.assignments,
        args.split_report,
        args.export_report,
        *bundle_files,
    ]
    signatures = {path: file_signature(path) for path in inputs}

    print("Verifying source data, split, export evidence and saved bundle...", flush=True)
    labels, provenance = load_verified_labels(
        args.data_dir, args.assignments, args.split_report
    )
    reference = read_json(args.export_report)

    require(
        reference.get("schema_version") == 1
        and reference.get("kind") == "scoring_export"
        and reference.get("status") == "PASS"
        and reference.get("fit_partition") == "train"
        and reference.get("evaluation_partition") == "validation"
        and reference.get("test_performance_evaluated") is False,
        "A successful validation-only scoring export is required.",
    )
    require(reference["provenance"] == provenance, "Export provenance differs.")
    require(
        reference["reference_compatibility"] == "PASS"
        and reference["reference_metrics_match"] == "PASS",
        "Export reference checks did not pass.",
    )
    require(reference["alert_policy"] == POLICY, "Export alert policy differs.")
    require(
        sha256_file(args.bundle / "manifest.json")
        == reference["bundle"]["manifest_sha256"],
        "Bundle manifest differs from export evidence.",
    )

    scorer = Scorer(args.bundle)
    require(
        scorer.manifest["model_version"] == reference["bundle"]["model_version"]
        and scorer.manifest["files"] == reference["bundle"]["files"],
        "Bundle does not match the recorded export.",
    )

    assignments = pd.read_csv(args.assignments, dtype="string")
    ids = assignments.loc[
        assignments["split"].eq("validation"), "TransactionID"
    ].tolist()
    lookup = pd.Index(ids)

    require(
        len(ids) == len(labels["validation"]) == reference["validation"]["rows"],
        "Validation population differs.",
    )
    require(
        reference["training_rows"] == len(labels["train"])
        and reference["training_fraud_rows"] == int(labels["train"].sum()),
        "Export training counts differ.",
    )
    require(
        reference["encoded_feature_count"] == scorer.rules["encoded_feature_count"]
        and reference["source_feature_count"]
        == len(scorer.numeric) + len(scorer.categorical),
        "Export feature counts differ.",
    )
    parity = reference["round_trip"]
    require(
        parity["status"] == "PASS"
        and parity["rows_checked"] == len(ids)
        and parity["raw_input_encoding_equal"] is True
        and parity["saved_and_reloaded_scores_exactly_equal"] is True
        and parity["maximum_absolute_score_difference"] == 0,
        "Export reload verification is incomplete.",
    )

    scores = np.full(len(ids), np.nan, dtype=np.float32)
    seen = np.zeros(len(ids), dtype=bool)
    schema = {"source_columns": scorer.rules["source_columns"]}

    print(f"Scoring {len(ids):,} validation transactions; no training...", flush=True)
    for records in raw_validation_batches(args.data_dir, ids, schema):
        requested_ids = [record["TransactionID"] for record in records]
        results = scorer.score(records)
        require(
            [row["TransactionID"] for row in results] == requested_ids,
            "Scorer returned misaligned transaction IDs.",
        )
        positions = lookup.get_indexer(requested_ids)
        require(
            (positions >= 0).all()
            and len(np.unique(positions)) == len(positions)
            and not seen[positions].any(),
            "Duplicate or unknown scored transaction.",
        )
        require(
            all(
                row["model_version"] == scorer.manifest["model_version"]
                for row in results
            ),
            "Scorer returned an unexpected model version.",
        )
        scores[positions] = [row["fraud_score"] for row in results]
        seen[positions] = True

    require(seen.all(), "Some validation transactions were not scored.")
    order = rank_scores(ids, scores)
    alert_count = math.ceil(len(ids) * POLICY["fraction"])
    selected = order[:alert_count]

    # Labels are used only here for aggregate evaluation; never written to CSV.
    target = validation_labels(args.data_dir, ids)
    require(
        int(target.sum()) == int(labels["validation"].sum())
        == reference["validation"]["fraud_rows"],
        "Validation fraud counts differ.",
    )
    metrics = evaluate_scores(target, scores, np.asarray(ids, dtype=object))
    require(
        equivalent(metrics, reference["validation"]["metrics"]),
        "Saved-model validation metrics differ from export evidence.",
    )
    budget = metrics["at_top_1_percent"]
    require(
        budget["alert_count"] == alert_count
        and budget["confusion_matrix"]["tp"] == int(target[selected].sum()),
        "Queue selection differs from the evaluation budget.",
    )
    require(
        all(file_signature(path) == signatures[path] for path in inputs),
        "An input changed while building the queue.",
    )

    model_version = scorer.manifest["model_version"]
    write_scores(stage / "validation_scores.csv", ids, scores, order, model_version)
    write_scores(stage / "review_queue.csv", ids, scores, selected, model_version)

    files = {
        name: {
            "rows": len(ids) if name == "validation_scores.csv" else alert_count,
            "size_bytes": (stage / name).stat().st_size,
            "sha256": sha256_file(stage / name),
        }
        for name in ("validation_scores.csv", "review_queue.csv")
    }
    manifest = {
        "schema_version": 1,
        "kind": KIND,
        "status": "PASS",
        "partition": "validation",
        "model_version": model_version,
        "columns": COLUMNS,
        "labels_in_csv": False,
        "alert_policy": POLICY,
        "files": files,
        "export_report_sha256": sha256_file(args.export_report),
        "model_manifest_sha256": sha256_file(args.bundle / "manifest.json"),
    }
    atomic_json(manifest, stage / "manifest.json")
    report.update(
        provenance=provenance,
        model_version=model_version,
        export_report_sha256=manifest["export_report_sha256"],
        reference_metrics_match="PASS",
        validation_rows=len(ids),
        alert_count=alert_count,
        validation_metrics=metrics,
        files=files,
        output_directory=str(args.output),
        output_manifest_sha256=sha256_file(stage / "manifest.json"),
        labels_in_csv=False,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data/raw")
    parser.add_argument(
        "--assignments", type=Path,
        default=ROOT / "data/processed/split_assignments.csv",
    )
    parser.add_argument(
        "--split-report", type=Path, default=ROOT / "evidence/data-split.json",
    )
    parser.add_argument(
        "--export-report", type=Path, default=ROOT / "evidence/scoring-export.json",
    )
    parser.add_argument(
        "--bundle", type=Path, default=ROOT / "src/models/scoring-model-v1",
    )
    parser.add_argument(
        "--output", type=Path, default=ROOT / "data/processed/validation-review-v1",
    )
    parser.add_argument(
        "--report", type=Path, default=ROOT / "evidence/validation-queue.json",
    )
    args = parser.parse_args()

    protected = [
        args.data_dir / "train_transaction.csv",
        args.data_dir / "train_identity.csv",
        args.assignments, args.split_report, args.export_report,
        *[args.bundle / name for name in (
            "manifest.json", "model.ubj",
            "preprocessing.json", "synthetic-request.json",
        )],
    ]
    if args.output.exists() or args.output.is_symlink():
        parser.error("Output already exists; choose a new --output directory.")
    if args.report.suffix != ".json" or any(
        args.report.resolve() == path.resolve()
        or args.report.exists() and path.exists() and args.report.samefile(path)
        for path in protected
    ):
        parser.error("Report must be a separate JSON file, not an input.")
    if (
        args.output.resolve() == args.report.resolve()
        or args.output.resolve() in args.report.resolve().parents
        or any(args.output.resolve() in path.resolve().parents for path in protected)
    ):
        parser.error("Output directory cannot contain an input or the report.")
    if args.report.exists():
        try:
            require(
                read_json(args.report).get("kind") == KIND,
                "Existing report belongs to another stage.",
            )
        except (ValueError, OSError) as error:
            parser.error(str(error))

    report = {
        "schema_version": 1,
        "kind": KIND,
        "status": "RUNNING",
        "run_time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "implementation_sha256": {
            name: sha256_file(Path(__file__).with_name(name))
            for name in (
                "build_validation_queue.py", "export_scoring_model.py",
                "dummy_baseline.py", "split_data.py", "inspect_data.py",
                "train_logistic.py", "train_history_ablation.py",
            )
        },
        "runtime_sha256": sha256_file(ROOT / "src/fraud_scoring.py"),
        "model_fitted": False,
        "test_performance_evaluated": False,
        "alert_policy": POLICY,
        "limitations": [
            "The queue ranks the complete validation period, not an online daily stream.",
            "Labels are used for aggregate evaluation but are absent from both CSVs.",
            "Scores, ranks and queue membership must be hidden from the evidence-only agent condition.",
            "Dataset fraud labels are not independently verified outcomes.",
            "This step does not implement access controls, investigation tools or an LLM agent.",
        ],
    }

    try:
        atomic_json(report, args.report)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix="validation-queue-", dir=args.output.parent
        ) as temporary:
            stage = Path(temporary) / "output"
            stage.mkdir()
            execute(args, report, stage)
            require(not args.output.exists(), "Output destination appeared during run.")
            stage.rename(args.output)
        report["status"] = "PASS"
    except (Exception, KeyboardInterrupt) as error:
        report["status"] = "FAIL"
        report["error"] = f"{type(error).__name__}: {error}"

    report["finished_time_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        atomic_json(report, args.report)
    except OSError as error:
        print(f"Could not save queue evidence: {error}", file=sys.stderr)
        return 1

    if report["status"] != "PASS":
        print(f"Validation queue: FAIL\n{report['error']}", file=sys.stderr)
        return 1

    budget = report["validation_metrics"]["at_top_1_percent"]
    print("Validation queue: PASS")
    print(f"Validation transactions: {report['validation_rows']:,}")
    print(f"Review cases: {report['alert_count']:,}")
    print(f"Labelled fraud in queue: {budget['confusion_matrix']['tp']:,}")
    print(f"Labelled non-fraud in queue: {budget['confusion_matrix']['fp']:,}")
    print("Reference metrics: PASS; labels absent from CSV outputs")
    print(f"No model fitted; no test performance evaluated.\nEvidence: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())