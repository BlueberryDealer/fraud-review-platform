"""Package the selected saved XGBoost candidate without retraining."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import numpy as np
import pandas as pd
import xgboost as xgb

from build_validation_queue import validation_labels
from dummy_baseline import load_verified_labels, require
from export_scoring_model import raw_validation_batches
from split_data import ROOT, atomic_json, file_signature, sha256_file
from train_expanded import POLICY
from train_history_ablation import equivalent
from train_logistic import evaluate_scores
from train_model_search import (
    IMPLEMENTATIONS as SEARCH_IMPLEMENTATIONS,
    RESULT_ORDER,
    TRIALS,
    XGB_ORDER,
    best_by_ap,
)
from train_xgboost import PARAMETERS

sys.path.insert(0, str(ROOT / "src"))
from fraud_scoring import Scorer, RUNTIME_PACKAGES, bundle_version, read_json
from importlib.metadata import version

OPERATION = "promote_saved_xgboost"


def fingerprint(path):
    return {"size_bytes": path.stat().st_size, "sha256": sha256_file(path)}


def verify_file(path, recorded):
    require(path.is_file(), f"Missing artifact: {path.name}.")
    require(fingerprint(path) == recorded, f"Artifact mismatch: {path.name}.")


def execute(args, report, stage):
    search = read_json(args.search_report)
    original = read_json(args.original_export_report)
    require(
        search.get("schema_version") == 1
        and search.get("kind") == "bounded_model_search"
        and search.get("status") == "PASS"
        and search.get("fit_partition") == "train"
        and search.get("evaluation_partition") == "validation"
        and search.get("test_performance_evaluated") is False,
        "A successful validation-only model search is required.",
    )
    require(
        search["primary_metric"] == "validation average precision"
        and search["alert_policy"] == POLICY
        and search["candidate_order"] == list(RESULT_ORDER),
        "Search evaluation policy differs.",
    )
    expected_plan = [
        {"name": name, "max_depth": depth, "rounds": rounds}
        for name, depth, rounds in TRIALS
    ]
    require(search["search_plan"] == expected_plan, "Search plan differs.")

    candidate = best_by_ap(search["results"], RESULT_ORDER)
    require(
        candidate == search["best_candidate_by_validation_ap"]
        and candidate in XGB_ORDER,
        "The recorded winner is inconsistent or is not a single XGBoost model.",
    )
    require(
        search["best_xgboost_by_validation_ap"]
        == best_by_ap(search["results"], XGB_ORDER),
        "Recorded XGBoost selection differs.",
    )
    for name in SEARCH_IMPLEMENTATIONS:
        require(
            search["implementation_sha256"][name]
            == sha256_file(Path(__file__).with_name(name)),
            f"Search implementation changed: {name}.",
        )

    require(
        original.get("kind") == "scoring_export"
        and original.get("status") == "PASS"
        and original.get("test_performance_evaluated") is False,
        "Original scoring-export evidence is invalid.",
    )
    require(
        search["references"]["export_report_sha256"]
        == sha256_file(args.original_export_report)
        and search["references"]["model_manifest_sha256"]
        == sha256_file(args.source_bundle / "manifest.json"),
        "Search references differ from the supplied original export.",
    )

    search_manifest_path = args.search_dir / "manifest.json"
    require(
        sha256_file(search_manifest_path)
        == search["output"]["manifest_sha256"],
        "Search manifest differs.",
    )
    search_manifest = read_json(search_manifest_path)
    require(
        search_manifest["status"] == "PASS"
        and search_manifest["files"] == search["output"]["files"]
        and search_manifest["best_candidate_by_validation_ap"] == candidate,
        "Search manifest is inconsistent.",
    )

    model_name = f"{candidate}.ubj"
    required_names = [
        model_name, "preprocessing.json", "validation_predictions.csv"
    ]
    for name in required_names:
        verify_file(args.search_dir / name, search["output"]["files"][name])

    require(
        sha256_file(args.search_dir / "preprocessing.json")
        == sha256_file(args.source_bundle / "preprocessing.json"),
        "Candidate preprocessing differs from the verified original bundle.",
    )

    source_scorer = Scorer(args.source_bundle)
    require(
        source_scorer.manifest["model_version"]
        == original["bundle"]["model_version"]
        == search["references"]["current_model_version"],
        "Original bundle version differs.",
    )
    require(
        original["bundle"]["manifest_sha256"]
        == sha256_file(args.source_bundle / "manifest.json"),
        "Original export manifest differs.",
    )

    inputs = [
        args.data_dir / "train_transaction.csv",
        args.data_dir / "train_identity.csv",
        args.assignments, args.split_report,
        args.search_report, args.original_export_report,
        search_manifest_path,
        *[args.search_dir / name for name in required_names],
        *[args.source_bundle / name for name in (
            "manifest.json", "model.ubj",
            "preprocessing.json", "synthetic-request.json",
        )],
    ]
    signatures = {path: file_signature(path) for path in inputs}

    print("Verifying source data and chronological assignments...", flush=True)
    labels, provenance = load_verified_labels(
        args.data_dir, args.assignments, args.split_report
    )
    require(
        provenance == search["provenance"] == original["provenance"],
        "Source or split provenance differs.",
    )
    require(
        search["training_rows"] == len(labels["train"])
        and search["validation_rows"] == len(labels["validation"]),
        "Search population differs.",
    )
    require(
        equivalent(search["preprocessing"], original["preprocessing"]),
        "Search preprocessing differs from the original export.",
    )

    configurations = {
        "current_xgboost": (4, 300),
        **{name: (depth, rounds) for name, depth, rounds in TRIALS},
    }
    depth, rounds = configurations[candidate]
    parameters = {
        **PARAMETERS,
        "max_depth": depth,
        "base_score": float(labels["train"].mean()),
    }
    if candidate == "current_xgboost":
        require(original["parameters"] == parameters, "Original parameters differ.")
        require(original["completed_rounds"] == rounds, "Original rounds differ.")
    else:
        selected = search["results"][candidate]
        require(
            selected["parameters"] == parameters
            and selected["completed_rounds"] == rounds
            and selected["early_stopping"] is False,
            "Selected candidate configuration differs.",
        )

    shutil.copyfile(args.search_dir / model_name, stage / "model.ubj")
    shutil.copyfile(
        args.source_bundle / "preprocessing.json", stage / "preprocessing.json"
    )
    shutil.copyfile(
        args.source_bundle / "synthetic-request.json",
        stage / "synthetic-request.json",
    )

    files = {
        name: fingerprint(stage / name)
        for name in ("model.ubj", "preprocessing.json", "synthetic-request.json")
    }
    runtime_hash = sha256_file(ROOT / "src/fraud_scoring.py")
    manifest = {
        "schema_version": 1,
        "kind": "expanded_xgboost_scoring_bundle",
        "status": "PASS",
        "created_time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "files": files,
        "runtime_sha256": runtime_hash,
        "runtime_environment": {
            name: version(name) for name in RUNTIME_PACKAGES
        },
        "model_version": bundle_version(files, runtime_hash),
        "boosting_rounds": rounds,
        "fit_partition": "train",
        "feature_set": "audited_expansion_v1",
        "score_kind": "uncalibrated_model_probability",
        "alert_decision_included": False,
        "selected_candidate": candidate,
        "search_report_sha256": sha256_file(args.search_report),
        "original_model_version": source_scorer.manifest["model_version"],
    }
    atomic_json(manifest, stage / "manifest.json")
    scorer = Scorer(stage)

    source_model = xgb.Booster(params={"nthread": 1, "device": "cpu"})
    source_model.load_model(args.search_dir / model_name)
    source_model.set_param({"nthread": 1, "device": "cpu"})

    assignments = pd.read_csv(args.assignments, dtype="string")
    ids = assignments.loc[
        assignments["split"].eq("validation"), "TransactionID"
    ].tolist()
    lookup = pd.Index(ids)

    recorded = pd.read_csv(
        args.search_dir / "validation_predictions.csv",
        usecols=["TransactionID", candidate],
        dtype={"TransactionID": "string"},
        float_precision="round_trip",
    )
    require(
        recorded.TransactionID.is_unique
        and len(recorded) == len(ids)
        and set(recorded.TransactionID) == set(ids),
        "Saved prediction IDs differ from validation assignments.",
    )
    expected = (
        recorded.set_index("TransactionID").loc[ids, candidate]
        .to_numpy(dtype=np.float64)
    )
    require(
        np.isfinite(expected).all()
        and ((expected >= 0) & (expected <= 1)).all(),
        "Saved predictions are invalid.",
    )

    scores = np.full(len(ids), np.nan, dtype=np.float32)
    seen = np.zeros(len(ids), dtype=bool)
    schema = {"source_columns": scorer.rules["source_columns"]}

    print(
        f"Checking {candidate} against {len(ids):,} saved validation predictions...",
        flush=True,
    )
    for records in raw_validation_batches(args.data_dir, ids, schema):
        batch_ids, encoded = scorer.encode(records)
        original_ids, original_encoded = source_scorer.encode(records)
        require(
            batch_ids == original_ids
            and np.array_equal(encoded, original_encoded),
            "Packaging changed the verified preprocessing.",
        )
        positions = lookup.get_indexer(batch_ids)
        require(
            (positions >= 0).all()
            and len(np.unique(positions)) == len(positions)
            and not seen[positions].any(),
            "Duplicate or unknown validation transaction.",
        )
        before = source_model.inplace_predict(encoded)
        after = np.asarray(
            [row["fraud_score"] for row in scorer.score(records)],
            dtype=np.float32,
        )
        require(
            np.array_equal(before, after),
            "Packaged model predictions differ from the saved candidate.",
        )
        require(
            np.array_equal(after.astype(np.float64), expected[positions]),
            "Runtime predictions differ from the saved search predictions.",
        )
        scores[positions] = after
        seen[positions] = True

    require(seen.all(), "Incomplete validation replay.")
    target = validation_labels(args.data_dir, ids)
    require(
        int(target.sum()) == int(labels["validation"].sum()),
        "Validation label counts differ.",
    )
    metrics = evaluate_scores(target, scores, np.asarray(ids, dtype=object))
    require(
        equivalent(metrics, search["results"][candidate]["metrics"]),
        "Promoted-model metrics differ from search evidence.",
    )
    require(
        all(file_signature(path) == signatures[path] for path in inputs),
        "An input changed during verification.",
    )

    verification = {
        "status": "PASS",
        "rows_checked": len(ids),
        "raw_input_encoding_equal": True,
        "saved_and_reloaded_scores_exactly_equal": True,
        "saved_search_predictions_exactly_equal": True,
        "maximum_absolute_score_difference": 0.0,
        "scope": (
            "All validation rows. Encoding compared with the verified original "
            "runtime; scores compared with the saved research model and its "
            "recorded validation predictions. No model refitted."
        ),
    }
    manifest["verification"] = verification
    atomic_json(manifest, stage / "manifest.json")

    result = subprocess.run(
        [
            sys.executable, str(ROOT / "src/fraud_scoring.py"),
            "--bundle", str(stage),
            "--input", str(stage / "synthetic-request.json"),
        ],
        capture_output=True, text=True, timeout=60,
    )
    require(result.returncode == 0, f"Standalone scoring failed: {result.stderr}")
    output = json.loads(result.stdout)
    require(
        len(output) == 1
        and output[0]["model_version"] == manifest["model_version"],
        "Standalone scoring returned an unexpected version.",
    )

    report.update(
        selected_candidate=candidate,
        provenance=provenance,
        parameters=parameters,
        completed_rounds=rounds,
        training_rows=len(labels["train"]),
        training_fraud_rows=int(labels["train"].sum()),
        source_feature_count=len(scorer.numeric) + len(scorer.categorical),
        encoded_feature_count=scorer.rules["encoded_feature_count"],
        preprocessing=search["preprocessing"],
        reference={
            "filename": args.search_report.name,
            "sha256": sha256_file(args.search_report),
        },
        reference_compatibility="PASS",
        reference_metrics_match="PASS",
        round_trip=verification,
        fresh_process_synthetic_scoring="PASS",
        validation={
            "rows": len(ids),
            "fraud_rows": int(target.sum()),
            "metrics": metrics,
        },
        bundle={
            "path": str(args.output),
            "model_version": manifest["model_version"],
            "files": files,
            "manifest_sha256": sha256_file(stage / "manifest.json"),
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    defaults = {
        "data-dir": ROOT / "data/raw",
        "assignments": ROOT / "data/processed/split_assignments.csv",
        "split-report": ROOT / "evidence/data-split.json",
        "search-dir": ROOT / "data/processed/model-search-v1",
        "search-report": ROOT / "evidence/model-search.json",
        "original-export-report": ROOT / "evidence/scoring-export.json",
        "source-bundle": ROOT / "src/models/scoring-model-v1",
        "output": ROOT / "src/models/scoring-model-v2",
        "report": ROOT / "evidence/scoring-promotion.json",
    }
    for name, default in defaults.items():
        parser.add_argument(f"--{name}", type=Path, default=default)
    args = parser.parse_args()

    protected = [
        args.data_dir / "train_transaction.csv",
        args.data_dir / "train_identity.csv",
        args.assignments, args.split_report,
        args.search_report, args.original_export_report,
    ]
    if args.output.exists() or args.output.is_symlink():
        parser.error("Output exists; choose a new --output directory.")
    if any(
        root.resolve() == args.output.resolve()
        or root.resolve() in args.output.resolve().parents
        for root in (args.source_bundle, args.search_dir)
    ):
        parser.error("Output must be outside the source bundle and search directory.")
    if (
        args.report.suffix != ".json"
        or any(
            args.report.resolve() == path.resolve()
            or args.report.exists() and path.exists() and args.report.samefile(path)
            for path in protected
        )
        or any(
            root.resolve() == args.report.resolve()
            or root.resolve() in args.report.resolve().parents
            for root in (args.source_bundle, args.search_dir, args.output)
        )
        or any(args.output.resolve() in path.resolve().parents for path in protected)
    ):
        parser.error("Report/output paths conflict with protected inputs.")
    if args.report.exists():
        try:
            require(
                read_json(args.report).get("operation") == OPERATION,
                "Existing report belongs to a different operation.",
            )
        except (ValueError, OSError) as error:
            parser.error(str(error))

    report = {
        "schema_version": 1,
        "kind": "scoring_export",
        "operation": OPERATION,
        "status": "RUNNING",
        "run_time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model_fitted": False,
        "fit_partition": "train",
        "evaluation_partition": "validation",
        "test_performance_evaluated": False,
        "alert_policy": POLICY,
        "implementation_sha256": sha256_file(Path(__file__)),
        "limitations": [
            "Validation selected the model; these are not independent test results.",
            "No model is trained during promotion.",
            "Scores remain uncalibrated.",
            "Preprocessing parity refers to the verified original scoring runtime.",
            "This packages a local scoring component, not a deployed cloud service.",
        ],
    }

    try:
        atomic_json(report, args.report)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix="scoring-promotion-", dir=args.output.parent
        ) as temporary:
            stage = Path(temporary) / "bundle"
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
        print(f"Could not save promotion evidence: {error}", file=sys.stderr)
        return 1

    if report["status"] != "PASS":
        print(f"Scoring promotion: FAIL\n{report['error']}", file=sys.stderr)
        return 1

    print("Scoring promotion: PASS")
    print(f"Candidate: {report['selected_candidate']}")
    print(f"Verified validation rows: {report['validation']['rows']:,}")
    print(f"Validation AP: {report['validation']['metrics']['average_precision']:.6f}")
    print("Saved prediction equality: PASS; standalone scoring: PASS")
    print(f"No model fitted; test performance not evaluated.\nBundle: {args.output}")
    print(f"Evidence: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())