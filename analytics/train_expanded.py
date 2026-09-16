"""Compare logistic regression and XGBoost on the same audited expansion, validation only."""

import argparse
from datetime import datetime, timezone
import gc
from importlib.metadata import version
import json
from pathlib import Path
import platform
import shlex
import subprocess
import sys
import time
import warnings

import numpy as np
from sklearn.exceptions import ConvergenceWarning
from threadpoolctl import threadpool_limits
import xgboost as xgb

from dummy_baseline import require
from expanded_features import CHUNK_ROWS, FEATURE_SET, ExpandedPreprocessor, load_expanded
from split_data import ROOT, atomic_json, file_signature, sha256_file
from train_logistic import ALERT_FRACTION, CATEGORICAL, NUMERIC, RAW_FEATURES, TIE_SEED, build_pipeline, evaluate_scores
from train_xgboost import BATCH_ROWS, PARAMETERS, ROUNDS, fit_booster, predict_batched

IMPLEMENTATIONS = ("train_expanded.py", "expanded_features.py", "profile_features.py", "train_xgboost.py",
                   "train_logistic.py", "dummy_baseline.py", "split_data.py", "inspect_data.py")
POLICY = {"fraction": ALERT_FRACTION, "count_rule": "ceil(partition_rows * fraction)",
          "ranking": "Score descending, SHA256('2006:' + TransactionID) ascending, ID ascending.",
          "tie_seed": TIE_SEED, "fixed_threshold": 0.5, "threshold_rule": "score >= threshold"}


def check_references(logistic, boosted, logistic_path, provenance, train_target, validation_target):
    """Bind copied baseline metrics to current inputs, implementations and a common policy."""
    for reference, name, implementations in (
        (logistic, "logistic_regression", IMPLEMENTATIONS[-4:]),
        (boosted, "xgboost", IMPLEMENTATIONS[-5:]),
    ):
        require(reference.get("schema_version") == 1 and reference.get("status") == "PASS"
                and reference.get("evaluation_partition") == "validation"
                and reference.get("test_performance_evaluated") is False, "Invalid baseline reference status.")
        require(reference["provenance"] == provenance, "Baseline reference provenance differs.")
        require(reference["feature_set"] == {"name": "transaction_v1", "raw_features": RAW_FEATURES,
                "numeric_model_inputs": NUMERIC, "categorical_model_inputs": CATEGORICAL},
                "Baseline reference feature set differs.")
        require(all(reference["alert_policy"].get(key) == value for key, value in POLICY.items()),
                "Baseline reference alert policy differs.")
        model, validation = reference["model"], reference["validation"]
        require(model["name"] == name and model["fit_partition"] == "train"
                and model["training_rows"] == len(train_target)
                and model["training_fraud_rows"] == int(train_target.sum()), "Baseline training counts differ.")
        require(validation["rows"] == len(validation_target)
                and validation["fraud_rows"] == int(validation_target.sum()), "Baseline validation counts differ.")
        for package in ("numpy", "pandas", "scipy", "scikit-learn", "joblib", "threadpoolctl"):
            require(reference["environment"][package] == version(package), f"Baseline environment differs: {package}.")
        for filename in implementations:
            require(reference["implementation_sha256"].get(filename) == sha256_file(Path(__file__).with_name(filename)),
                    f"Baseline implementation changed: {filename}.")
    model = logistic["model"]
    expected = {"converged": True, "solver": "lbfgs", "regularization": "L2", "C": 1.0,
                "class_weight": None, "max_iter": 1000, "tol": 1e-4}
    require(all(model.get(key) == value for key, value in expected.items()), "Logistic baseline configuration differs.")
    require(boosted["environment"]["xgboost"] == version("xgboost"), "XGBoost baseline environment differs.")
    require(boosted["model"]["parameters"] == {**PARAMETERS, "base_score": float(train_target.mean())}
            and boosted["model"]["completed_rounds"] == ROUNDS
            and boosted["model"]["boosting_rounds"] == ROUNDS
            and boosted["model"]["early_stopping"] is False, "XGBoost baseline configuration differs.")
    require(boosted["comparison_reference"]["sha256"] == sha256_file(logistic_path)
            and boosted["comparison_reference"]["compatibility_checks"] == "PASS",
            "XGBoost baseline refers to a different logistic report.")
    require(boosted["validation"]["logistic_from_reference"] == logistic["validation"]["logistic"],
            "Copied logistic baseline metrics differ.")


def fit_logistic(encoded, target):
    require(set(target) == {0, 1}, "Logistic training requires both classes.")
    model = build_pipeline().named_steps["classifier"]
    with warnings.catch_warnings(), threadpool_limits(limits=1):
        warnings.simplefilter("error", ConvergenceWarning)
        model.fit(encoded, target)
    require(np.isfinite(model.coef_).all() and np.isfinite(model.intercept_).all(), "Nonfinite logistic coefficients.")
    return model


def matrix_bytes(matrix):
    return int(matrix.data.nbytes + matrix.indices.nbytes + matrix.indptr.nbytes)


def difference(candidate, reference):
    budget, previous = candidate["at_top_1_percent"], reference["at_top_1_percent"]
    return {"average_precision": candidate["average_precision"] - reference["average_precision"],
            "roc_auc": candidate["roc_auc"] - reference["roc_auc"],
            "budget_true_positives": budget["confusion_matrix"]["tp"] - previous["confusion_matrix"]["tp"],
            "budget_precision": budget["precision"] - previous["precision"],
            "budget_recall": budget["recall"] - previous["recall"]}


def run(args, report):
    paths = [args.data_dir / "train_transaction.csv", args.data_dir / "train_identity.csv", args.assignments,
             args.split_report, args.audit, args.logistic_report, args.xgboost_report]
    signatures = {path: file_signature(path) for path in paths}
    logistic = json.loads(args.logistic_report.read_text(encoding="utf-8"))
    boosted = json.loads(args.xgboost_report.read_text(encoding="utf-8"))
    print("Verifying split, audit and baseline evidence...", flush=True)
    started = time.perf_counter()
    train, validation, schema, provenance = load_expanded(args.data_dir, args.assignments, args.split_report, args.audit)
    check_references(logistic, boosted, args.logistic_report, provenance, train.target, validation.target)
    report.update(provenance=provenance, feature_set={"name": FEATURE_SET,
                  "raw_feature_count": len(schema["numeric"]) + len(schema["categorical"]), **schema},
                  references={name: {"filename": path.name, "sha256": sha256_file(path)} for name, path in
                              (("audit", args.audit), ("logistic_baseline", args.logistic_report),
                               ("xgboost_baseline", args.xgboost_report))})
    report["loading_seconds"] = time.perf_counter() - started
    print(f"Preparing {report['feature_set']['raw_feature_count']} source features using training rows only...", flush=True)
    started = time.perf_counter()
    with threadpool_limits(limits=1):
        preprocessing = ExpandedPreprocessor().fit(train, schema)
        report["preprocessing"] = preprocessing.summary(train, validation)
        encoded_train = preprocessing.transform(train)
        encoded_validation = preprocessing.transform(validation)
    y_train, y_validation, validation_ids = train.target, validation.target, validation.ids
    del train, validation, preprocessing
    gc.collect()
    report["preprocessing"]["fit_and_transform_seconds"] = time.perf_counter() - started
    report["memory"] = {"train_csr_bytes": matrix_bytes(encoded_train),
                        "validation_csr_bytes": matrix_bytes(encoded_validation),
                        "encoded_features": encoded_train.shape[1], "csv_and_encoding_batch_rows": CHUNK_ROWS,
                        "xgboost_dense_batch_rows": BATCH_ROWS,
                        "scope": "Encoded arrays only; excludes Python, fit workspaces and XGBoost quantized matrix. Not peak process RAM."}
    prior = float(y_train.mean())
    dummy = evaluate_scores(y_validation, np.full(len(y_validation), prior), validation_ids)
    require(dummy == logistic["validation"]["dummy_same_validation_and_alert_policy"]
            == boosted["validation"]["dummy_same_validation_and_alert_policy"], "Dummy reference metrics differ.")
    report["validation"] = {"rows": len(y_validation), "fraud_rows": int(y_validation.sum()),
                            "fraud_rate": float(y_validation.mean()), "dummy": dummy,
                            "logistic_transaction_v1_from_reference": logistic["validation"]["logistic"],
                            "xgboost_transaction_v1_from_reference": boosted["validation"]["xgboost"]}
    report["models"] = {}
    atomic_json(report, args.report)
    print(f"Encoded features: {encoded_train.shape[1]:,}; train + validation CSR: "
          f"{(matrix_bytes(encoded_train) + matrix_bytes(encoded_validation)) / 2**30:.2f} GiB (not peak RAM).", flush=True)
    print("Fitting expanded logistic regression (maximum 1,000 iterations; one numerical thread)...", flush=True)
    started = time.perf_counter()
    classifier = fit_logistic(encoded_train, y_train)
    fit_seconds = time.perf_counter() - started
    with threadpool_limits(limits=1):
        scores = classifier.predict_proba(encoded_validation)[:, 1]
    report["models"]["logistic"] = {"status": "PASS", "fit_partition": "train", "training_rows": len(y_train),
        "training_fraud_rows": int(y_train.sum()), "solver": "lbfgs", "regularization": "L2", "C": 1.0,
        "class_weight": None, "max_iter": 1000, "tol": 1e-4, "converged": True,
        "iterations": int(classifier.n_iter_.max()), "fit_seconds": fit_seconds, "numerical_library_threads": 1}
    report["validation"]["logistic_expanded"] = evaluate_scores(y_validation, scores, validation_ids)
    del classifier, scores
    gc.collect()
    atomic_json(report, args.report)  # Preserve completed logistic evidence if the next fit fails.
    print(f"Logistic completed; validation AP {report['validation']['logistic_expanded']['average_precision']:.6f}.", flush=True)
    print(f"Fitting expanded XGBoost ({ROUNDS} fixed rounds; one numerical thread)...", flush=True)
    started = time.perf_counter()
    with threadpool_limits(limits=1):
        booster, parameters = fit_booster(encoded_train, y_train, progress=True)
    fit_seconds = time.perf_counter() - started
    with threadpool_limits(limits=1):
        scores = predict_batched(booster, encoded_validation)
    report["models"]["xgboost"] = {"status": "PASS", "fit_partition": "train", "training_rows": len(y_train),
        "training_fraud_rows": int(y_train.sum()), "parameters": parameters, "boosting_rounds": ROUNDS,
        "completed_rounds": booster.num_boosted_rounds(), "early_stopping": False, "matrix_and_fit_seconds": fit_seconds}
    report["validation"]["xgboost_expanded"] = evaluate_scores(y_validation, scores, validation_ids)
    results = report["validation"]
    report["differences"] = {
        "expanded_xgboost_minus_expanded_logistic": difference(results["xgboost_expanded"], results["logistic_expanded"]),
        "expanded_logistic_minus_transaction_v1_logistic": difference(results["logistic_expanded"], results["logistic_transaction_v1_from_reference"]),
        "expanded_xgboost_minus_transaction_v1_xgboost": difference(results["xgboost_expanded"], results["xgboost_transaction_v1_from_reference"])}
    require(all(file_signature(path) == signatures[path] for path in paths), "An input or reference changed during the experiment.")
    report["status"] = "PASS"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data/raw")
    parser.add_argument("--assignments", type=Path, default=ROOT / "data/processed/split_assignments.csv")
    parser.add_argument("--split-report", type=Path, default=ROOT / "evidence/data-split.json")
    parser.add_argument("--audit", type=Path, default=ROOT / "evidence/feature-audit.json")
    parser.add_argument("--logistic-report", type=Path, default=ROOT / "evidence/logistic-baseline.json")
    parser.add_argument("--xgboost-report", type=Path, default=ROOT / "evidence/xgboost-baseline.json")
    parser.add_argument("--report", type=Path, default=ROOT / "evidence/expanded-comparison.json")
    args = parser.parse_args()
    protected = [args.data_dir / "train_transaction.csv", args.data_dir / "train_identity.csv", args.assignments,
                 args.split_report, args.audit, args.logistic_report, args.xgboost_report,
                 *[Path(__file__).with_name(name) for name in IMPLEMENTATIONS],
                 *[ROOT / "evidence" / name for name in ("dummy-baseline.json", "logistic-baseline.json",
                                                         "xgboost-baseline.json", "feature-audit.json", "data-split.json")]]
    if any(args.report.resolve() == path.resolve() or (args.report.exists() and path.exists() and args.report.samefile(path))
           for path in protected):
        parser.error("The report cannot overwrite inputs, existing baseline evidence or implementation files.")
    command = ([".\\.venv\\Scripts\\python.exe"] if sys.platform == "win32" else ["python"])
    command += ["analytics/train_expanded.py", *sys.argv[1:]]
    report = {
        "schema_version": 1, "status": "RUNNING", "run_time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reproduction_command": subprocess.list2cmdline(command) if sys.platform == "win32" else shlex.join(command),
        "environment": {"python": platform.python_version(), **{name: version(name) for name in
                        ("numpy", "pandas", "scipy", "scikit-learn", "joblib", "threadpoolctl", "xgboost")}},
        "implementation_sha256": {name: sha256_file(Path(__file__).with_name(name)) for name in IMPLEMENTATIONS},
        "evaluation_partition": "validation", "test_performance_evaluated": False,
        "alert_policy": POLICY, "primary_metric": "validation average precision",
        "limitations": [
            "Feature expansion candidates are not certified as available at decision time or free of dataset leakage.",
            "All additional retained fields are added together; this does not isolate the value of each feature group.",
            "Expanded models share preprocessing, but differences from transaction_v1 also include new missingness indicators and numeric representation.",
            "Signed log compression is a declared modelling transform; it supplies no individual meaning for masked fields.",
            "Numeric source values are compressed and stored in float32; logistic encodings are float64, XGBoost inputs float32.",
            "One configuration per model; no tuning, early stopping, class weighting, resampling or probability calibration.",
            "The top-1% budget is offline whole-partition ranking; fixed threshold 0.5 is illustrative.",
            "Only training rows fit preprocessing and models; validation labels measure performance. Test bytes are read for integrity but test features are not converted or evaluated.",
            "Baseline metrics are copied from compatible reports; baseline models are not refitted in this experiment.",
            "No histories or label-derived features are added. Identity missingness is preserved; card/address codes are not verified people or accounts.",
            "Sequential fitting and batching reduce memory use; encoded byte counts do not measure peak process RAM.",
            "RUNNING or FAIL is not a completed comparison, even when it contains a completed model's intermediate metrics.",
            "Aggregate evidence only: no deployment model or transaction predictions are exported.",
        ],
    }
    try:
        atomic_json(report, args.report)
        run(args, report)
    except (Exception, KeyboardInterrupt) as error:
        report["status"] = "FAIL"
        report["error"] = f"{type(error).__name__}: {error}"
    report["finished_time_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        atomic_json(report, args.report)
    except OSError as error:
        print(f"Unable to save expanded report: {error}", file=sys.stderr)
        return 1
    if report["status"] != "PASS":
        print(f"Expanded comparison: FAIL\n{report['error']}\nSaved: {args.report}", file=sys.stderr)
        return 1
    print("Expanded comparison: PASS")
    for name in ("logistic_transaction_v1_from_reference", "xgboost_transaction_v1_from_reference", "logistic_expanded", "xgboost_expanded"):
        metrics = report["validation"][name]
        budget = metrics["at_top_1_percent"]
        print(f"{name}: AP {metrics['average_precision']:.6f}; ROC-AUC {metrics['roc_auc']:.6f}; "
              f"top 1% precision {budget['precision']:.2%}, recall {budget['recall']:.2%}, "
              f"fraud caught {budget['confusion_matrix']['tp']} / {budget['alert_count']} alerts")
    print(f"Test performance: not evaluated\nSaved: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
