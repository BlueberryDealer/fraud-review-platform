"""Bounded XGBoost search and one predefined logistic/XGBoost score blend."""

import argparse
from datetime import datetime, timezone
import gc
from importlib.metadata import version
import json
from pathlib import Path
import platform
import shutil
import sys
import tempfile
import time

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits
import xgboost as xgb

import train_expanded as expanded
from dummy_baseline import require
from expanded_features import ExpandedPreprocessor, load_expanded
from split_data import ROOT, atomic_json, file_signature, sha256_file
from train_history_ablation import check_expanded_reference, equivalent
from train_logistic import evaluate_scores
from train_xgboost import DenseBatchIterator, PARAMETERS, predict_batched

sys.path.insert(0, str(ROOT / "src"))
from fraud_scoring import Scorer, read_json

KIND = "bounded_model_search"

# Fixed before inspecting the new results.
TRIALS = (
    ("xgboost_depth4_round600", 4, 600),
    ("xgboost_depth6_round300", 6, 300),
    ("xgboost_depth6_round600", 6, 600),
)
XGB_ORDER = ("current_xgboost", *(name for name, _, _ in TRIALS))
RESULT_ORDER = (*XGB_ORDER, "logistic_expanded", "blend_50_50")
PACKAGES = (
    "numpy", "pandas", "scipy", "scikit-learn",
    "joblib", "threadpoolctl", "xgboost",
)
IMPLEMENTATIONS = (
    "train_model_search.py",
    "train_history_ablation.py",
    "build_history.py",
    *expanded.IMPLEMENTATIONS,
)


def blend_scores(xgb_scores, logistic_scores):
    left = np.asarray(xgb_scores, dtype=np.float64)
    right = np.asarray(logistic_scores, dtype=np.float64)
    require(
        left.ndim == 1 and left.size > 0 and left.shape == right.shape,
        "Blend predictions must be aligned nonempty vectors.",
    )
    require(
        np.isfinite(left).all() and np.isfinite(right).all()
        and ((left >= 0) & (left <= 1)).all()
        and ((right >= 0) & (right <= 1)).all(),
        "Blend inputs must be finite probabilities.",
    )
    return 0.5 * left + 0.5 * right


def best_by_ap(results, names):
    """An exact AP tie keeps the first entry in the predefined order."""
    require(all(name in results for name in names), "Incomplete comparison.")
    for name in names:
        require(
            np.isfinite(results[name]["metrics"]["average_precision"]),
            "Nonfinite average precision.",
        )
    return max(names, key=lambda name: results[name]["metrics"]["average_precision"])


def file_record(path):
    return {
        "size_bytes": path.stat().st_size,
        "sha256": sha256_file(path),
    }


def execute(args, report, stage):
    inputs = [
        args.data_dir / "train_transaction.csv",
        args.data_dir / "train_identity.csv",
        args.assignments,
        args.split_report,
        args.audit,
        args.expanded_report,
        args.export_report,
        *[args.bundle / name for name in (
            "model.ubj", "preprocessing.json",
            "manifest.json", "synthetic-request.json",
        )],
        *[Path(__file__).with_name(name) for name in IMPLEMENTATIONS],
        ROOT / "src/fraud_scoring.py",
    ]
    signatures = {path: file_signature(path) for path in inputs}

    print("Loading verified expanded training and validation data...", flush=True)
    reference = read_json(args.expanded_report)
    export_reference = read_json(args.export_report)
    train, validation, schema, provenance = load_expanded(
        args.data_dir, args.assignments, args.split_report, args.audit
    )

    print("Checking unchanged training-only preprocessing and references...", flush=True)
    with threadpool_limits(limits=1):
        preprocessing = ExpandedPreprocessor().fit(train, schema)
        summary = preprocessing.summary(train, validation)

    check_expanded_reference(
        reference, provenance, schema, summary,
        train, validation, args.audit,
    )
    require(
        export_reference.get("kind") == "scoring_export"
        and export_reference.get("schema_version") == 1
        and export_reference.get("status") == "PASS"
        and export_reference.get("fit_partition") == "train"
        and export_reference.get("evaluation_partition") == "validation"
        and export_reference.get("test_performance_evaluated") is False,
        "A successful validation-only scoring export is required.",
    )
    require(
        export_reference["provenance"] == provenance
        and export_reference["reference"]["sha256"]
        == sha256_file(args.expanded_report),
        "Export reference or provenance differs.",
    )
    require(
        export_reference["reference_compatibility"] == "PASS"
        and export_reference["reference_metrics_match"] == "PASS"
        and export_reference["alert_policy"] == expanded.POLICY,
        "Export compatibility or policy differs.",
    )
    require(
        sha256_file(args.bundle / "manifest.json")
        == export_reference["bundle"]["manifest_sha256"],
        "Saved bundle differs from export evidence.",
    )

    scorer = Scorer(args.bundle)
    require(
        scorer.manifest["model_version"]
        == export_reference["bundle"]["model_version"]
        and scorer.manifest["files"] == export_reference["bundle"]["files"],
        "Unexpected saved model.",
    )
    require(
        scorer.rules["encoded_feature_count"] == preprocessing.width,
        "Saved-model feature width differs.",
    )

    print("Encoding development data once for all comparisons...", flush=True)
    with threadpool_limits(limits=1):
        encoded_train = preprocessing.transform(train)
        encoded_validation = preprocessing.transform(validation)

    y_train = train.target
    y_validation = validation.target
    validation_ids = validation.ids.copy()
    del train, validation, preprocessing
    gc.collect()

    report.update(
        provenance=provenance,
        preprocessing=summary,
        training_rows=len(y_train),
        validation_rows=len(y_validation),
        validation_fraud_rows=int(y_validation.sum()),
        references={
            "expanded_report_sha256": sha256_file(args.expanded_report),
            "export_report_sha256": sha256_file(args.export_report),
            "model_manifest_sha256": sha256_file(args.bundle / "manifest.json"),
            "current_model_version": scorer.manifest["model_version"],
        },
        results={},
    )
    predictions = {}

    def record(name, scores, fit_seconds, prediction_seconds):
        require(
            np.asarray(scores).shape == (len(y_validation),),
            "Prediction population differs.",
        )
        predictions[name] = np.asarray(scores).copy()
        report["results"][name] = {
            "metrics": evaluate_scores(y_validation, scores, validation_ids),
            "fit_seconds": fit_seconds,
            "encoded_validation_prediction_seconds": prediction_seconds,
        }
        atomic_json(report, args.report)
        metric = report["results"][name]["metrics"]
        budget = metric["at_top_1_percent"]
        print(
            f"{name}: AP {metric['average_precision']:.6f}; "
            f"ROC-AUC {metric['roc_auc']:.6f}; "
            f"fraud caught {budget['confusion_matrix']['tp']} "
            f"/ {budget['alert_count']} alerts",
            flush=True,
        )

    # Current XGBoost is loaded, not retrained.
    started = time.perf_counter()
    with threadpool_limits(limits=1):
        scores = predict_batched(scorer.booster, encoded_validation)
    elapsed = time.perf_counter() - started
    require(
        equivalent(
            evaluate_scores(y_validation, scores, validation_ids),
            reference["validation"]["xgboost_expanded"],
        )
        and equivalent(
            evaluate_scores(y_validation, scores, validation_ids),
            export_reference["validation"]["metrics"],
        ),
        "Current saved-model metrics differ from the references.",
    )
    record("current_xgboost", scores, 0.0, elapsed)
    shutil.copyfile(args.bundle / "model.ubj", stage / "current_xgboost.ubj")
    shutil.copyfile(args.bundle / "preprocessing.json", stage / "preprocessing.json")
    del scorer

    # Refit the unchanged logistic configuration to obtain aligned predictions.
    print("Refitting expanded logistic regression for the blend...", flush=True)
    started = time.perf_counter()
    classifier = expanded.fit_logistic(encoded_train, y_train)
    fit_seconds = time.perf_counter() - started
    started = time.perf_counter()
    with threadpool_limits(limits=1):
        scores = classifier.predict_proba(encoded_validation)[:, 1]
    elapsed = time.perf_counter() - started
    require(
        equivalent(
            evaluate_scores(y_validation, scores, validation_ids),
            reference["validation"]["logistic_expanded"],
        ),
        "Refitted logistic metrics differ from the expanded reference.",
    )
    record("logistic_expanded", scores, fit_seconds, elapsed)
    atomic_json({
        "classes": classifier.classes_.tolist(),
        "coefficient": classifier.coef_.tolist(),
        "intercept": classifier.intercept_.tolist(),
        "encoded_feature_count": encoded_validation.shape[1],
        "purpose": "Research artifact; not a standalone deployment bundle.",
    }, stage / "logistic_parameters.json")
    del classifier
    gc.collect()

    # Quantize once, preserving observed zeros as in the original experiment.
    print("Constructing one shared XGBoost training matrix...", flush=True)
    started = time.perf_counter()
    matrix = xgb.QuantileDMatrix(
        DenseBatchIterator(encoded_train, y_train),
        max_bin=PARAMETERS["max_bin"],
        nthread=1,
    )
    require(
        matrix.num_nonmissing() == encoded_train.shape[0] * encoded_train.shape[1],
        "Encoded zeros were lost during matrix construction.",
    )
    report["shared_matrix_construction_seconds"] = time.perf_counter() - started
    del encoded_train
    gc.collect()

    for name, depth, rounds in TRIALS:
        parameters = {
            **PARAMETERS,
            "base_score": float(y_train.mean()),
            "max_depth": depth,
        }
        print(f"Training {name}: depth {depth}, {rounds} fixed rounds...", flush=True)
        started = time.perf_counter()
        with threadpool_limits(limits=1):
            booster = xgb.train(
                parameters,
                matrix,
                num_boost_round=rounds,
                evals=[(matrix, "train")],
                verbose_eval=100,
            )
        fit_seconds = time.perf_counter() - started
        require(booster.num_boosted_rounds() == rounds, "Incomplete boosting run.")

        started = time.perf_counter()
        with threadpool_limits(limits=1):
            scores = predict_batched(booster, encoded_validation)
        elapsed = time.perf_counter() - started

        booster.save_model(stage / f"{name}.ubj")
        record(name, scores, fit_seconds, elapsed)
        report["results"][name].update(
            parameters=parameters,
            completed_rounds=rounds,
            early_stopping=False,
        )
        del booster
        gc.collect()

    best_xgb = best_by_ap(report["results"], XGB_ORDER)
    started = time.perf_counter()
    scores = blend_scores(
        predictions[best_xgb], predictions["logistic_expanded"]
    )
    blend_seconds = time.perf_counter() - started
    record("blend_50_50", scores, 0.0, None)
    report["results"]["blend_50_50"].update(
        xgboost_component=best_xgb,
        logistic_component="logistic_expanded",
        weights={"xgboost": 0.5, "logistic": 0.5},
        blend_arithmetic_seconds=blend_seconds,
    )

    winner = best_by_ap(report["results"], RESULT_ORDER)
    report.update(
        best_xgboost_by_validation_ap=best_xgb,
        best_candidate_by_validation_ap=winner,
        current_model_replaced=False,
        differences={
            name: expanded.difference(
                report["results"][name]["metrics"],
                report["results"]["current_xgboost"]["metrics"],
            )
            for name in RESULT_ORDER if name != "current_xgboost"
        },
    )

    # Save per-transaction scores for review and reproducibility, without labels.
    frame = pd.DataFrame({"TransactionID": validation_ids})
    for name in RESULT_ORDER:
        frame[name] = predictions[name]
    frame.to_csv(
        stage / "validation_predictions.csv",
        index=False,
        float_format="%.17g",
        lineterminator="\n",
    )

    require(
        all(file_signature(path) == signatures[path] for path in inputs),
        "An input or implementation changed during the experiment.",
    )
    files = {
        path.name: file_record(path)
        for path in sorted(stage.iterdir()) if path.is_file()
    }
    manifest = {
        "schema_version": 1,
        "kind": KIND,
        "status": "PASS",
        "files": files,
        "prediction_columns": ["TransactionID", *RESULT_ORDER],
        "labels_in_prediction_file": False,
        "best_xgboost_by_validation_ap": best_xgb,
        "best_candidate_by_validation_ap": winner,
        "blend_weights": {"xgboost": 0.5, "logistic": 0.5},
        "blend_xgboost_component": best_xgb,
        "purpose": "Research outputs; not promoted to the scoring runtime.",
    }
    atomic_json(manifest, stage / "manifest.json")
    report["output"] = {
        "directory": str(args.output),
        "files": files,
        "manifest_sha256": sha256_file(stage / "manifest.json"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    defaults = {
        "data-dir": ROOT / "data/raw",
        "assignments": ROOT / "data/processed/split_assignments.csv",
        "split-report": ROOT / "evidence/data-split.json",
        "audit": ROOT / "evidence/feature-audit.json",
        "expanded-report": ROOT / "evidence/expanded-comparison.json",
        "export-report": ROOT / "evidence/scoring-export.json",
        "bundle": ROOT / "src/models/scoring-model-v1",
        "output": ROOT / "data/processed/model-search-v1",
        "report": ROOT / "evidence/model-search.json",
    }
    for name, default in defaults.items():
        parser.add_argument(f"--{name}", type=Path, default=default)
    args = parser.parse_args()

    protected = [
        args.data_dir / "train_transaction.csv",
        args.data_dir / "train_identity.csv",
        args.assignments, args.split_report, args.audit,
        args.expanded_report, args.export_report,
        *[args.bundle / name for name in (
            "model.ubj", "preprocessing.json",
            "manifest.json", "synthetic-request.json",
        )],
    ]
    if args.output.exists() or args.output.is_symlink():
        parser.error("Output exists; choose a new --output directory.")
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
        parser.error("Output cannot contain an input or the report.")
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
        "environment": {
            "python": platform.python_version(),
            **{name: version(name) for name in PACKAGES},
        },
        "implementation_sha256": {
            name: sha256_file(Path(__file__).with_name(name))
            for name in IMPLEMENTATIONS
        },
        "runtime_sha256": sha256_file(ROOT / "src/fraud_scoring.py"),
        "fit_partition": "train",
        "evaluation_partition": "validation",
        "test_performance_evaluated": False,
        "alert_policy": expanded.POLICY,
        "primary_metric": "validation average precision",
        "search_plan": [
            {"name": name, "max_depth": depth, "rounds": rounds}
            for name, depth, rounds in TRIALS
        ],
        "selection_tie_policy": "First candidate in the predefined order wins an exact AP tie.",
        "candidate_order": list(RESULT_ORDER),
        "limitations": [
            "A small predefined search, not exhaustive hyperparameter optimisation.",
            "The same validation period selects candidates; reported gains are exploratory selection results.",
            "No held-out test performance is evaluated.",
            "The logistic refit must match prior aggregate metrics; original logistic predictions were not saved.",
            "The 50/50 blend is uncalibrated and does not guarantee improved ranking.",
            "Prediction timings use encoded validation inputs; they are not end-to-end service latency.",
            "XGBoost timings include dense prediction batching; logistic uses sparse inputs.",
            "Shared training-matrix construction is timed separately from candidate fits.",
            "Blend arithmetic time excludes the cost of scoring both component models.",
            "No research candidate automatically replaces the verified scoring bundle or queue.",
        ],
    }
    started = time.perf_counter()

    try:
        atomic_json(report, args.report)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix="model-search-", dir=args.output.parent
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

    report["elapsed_seconds"] = time.perf_counter() - started
    report["finished_time_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        atomic_json(report, args.report)
    except OSError as error:
        print(f"Could not save search evidence: {error}", file=sys.stderr)
        return 1

    if report["status"] != "PASS":
        print(f"Model search: FAIL\n{report['error']}", file=sys.stderr)
        return 1

    print("Model search: PASS")
    print(f"Best XGBoost by validation AP: {report['best_xgboost_by_validation_ap']}")
    print(f"Best candidate by validation AP: {report['best_candidate_by_validation_ap']}")
    print("Current scoring bundle unchanged; test performance not evaluated.")
    print(f"Evidence: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())