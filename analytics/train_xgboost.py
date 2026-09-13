"""Prespecified XGBoost comparison on the logistic transaction_v1 inputs."""

import argparse
from datetime import datetime, timezone
from importlib.metadata import version
import json
import math
from pathlib import Path
import platform
import shlex
import subprocess
import sys
import time

import numpy as np
from scipy import sparse
from threadpoolctl import threadpool_limits
import xgboost as xgb

from dummy_baseline import require
from split_data import ROOT, atomic_json, file_signature, sha256_file
from train_logistic import (ALERT_FRACTION, CATEGORICAL, FEATURE_SET, NUMERIC,
                            RAW_FEATURES, TIE_SEED, build_pipeline, evaluate_scores,
                            load_development, preprocessing_summary)


ROUNDS = 300
BATCH_ROWS = 8192
PARAMETERS = {
    "objective": "binary:logistic", "booster": "gbtree", "tree_method": "hist",
    "device": "cpu", "max_depth": 4, "eta": 0.05, "min_child_weight": 5,
    "subsample": 1.0, "colsample_bytree": 1.0, "lambda": 1.0, "alpha": 0.0,
    "gamma": 0.0, "max_bin": 256, "scale_pos_weight": 1.0,
    "seed": TIE_SEED, "nthread": 1, "eval_metric": "logloss",
    "validate_parameters": True,
}


def dense_batch(matrix, start, stop):
    block = matrix[start:stop]
    block = block.astype(np.float32).toarray() if sparse.issparse(block) else np.asarray(block, dtype=np.float32)
    require(np.isfinite(block).all(), "Encoded inputs must be finite after preprocessing.")
    return np.ascontiguousarray(block)


class DenseBatchIterator(xgb.DataIter):
    """Feed bounded dense blocks so encoded zeros remain observed zeros."""

    def __init__(self, matrix, target, batch_rows=BATCH_ROWS):
        # Initialize XGBoost cleanup state even if our argument validation fails.
        super().__init__(release_data=True)
        require(batch_rows > 0, "Batch size must be positive.")
        require(matrix.shape[0] == len(target) and len(target) > 0, "Training rows and labels must align.")
        self.matrix, self.target = matrix, np.asarray(target)
        self.batch_rows, self.position = batch_rows, 0

    def reset(self):
        self.position = 0

    def next(self, input_data):
        if self.position >= self.matrix.shape[0]:
            return False
        stop = min(self.position + self.batch_rows, self.matrix.shape[0])
        block = dense_batch(self.matrix, self.position, stop)
        input_data(data=block, label=self.target[self.position:stop])
        self.position = stop
        return True


def fit_booster(encoded, target, progress=False):
    require(set(target) == {0, 1}, "Training requires both binary classes.")
    parameters = {**PARAMETERS, "base_score": float(np.mean(target))}
    matrix = xgb.QuantileDMatrix(DenseBatchIterator(encoded, target),
                                max_bin=parameters["max_bin"], nthread=1)
    require(matrix.num_nonmissing() == encoded.shape[0] * encoded.shape[1],
            "Encoded zeros were lost or missing values reached XGBoost.")
    booster = xgb.train(parameters, matrix, num_boost_round=ROUNDS,
                        evals=[(matrix, "train")] if progress else [],
                        verbose_eval=50 if progress else False)
    require(booster.num_boosted_rounds() == ROUNDS, "Unexpected number of boosting rounds.")
    return booster, parameters


def predict_batched(booster, encoded, batch_rows=BATCH_ROWS):
    require(batch_rows > 0 and encoded.shape[0] > 0, "Prediction requires rows and a positive batch size.")
    predictions = [booster.inplace_predict(dense_batch(encoded, start, start + batch_rows))
                   for start in range(0, encoded.shape[0], batch_rows)]
    scores = np.concatenate(predictions)
    require(np.isfinite(scores).all() and ((scores >= 0) & (scores <= 1)).all(), "Invalid predicted probabilities.")
    return scores


def check_reference(reference, provenance, preprocessing, y_train, y_validation):
    """Reject comparisons against a different data, feature, or policy run."""
    require(reference["schema_version"] == 1 and reference["status"] == "PASS"
            and reference["evaluation_partition"] == "validation"
            and reference["test_performance_evaluated"] is False,
            "A successful validation-only logistic reference is required.")
    require(reference["feature_set"] == {"name": FEATURE_SET, "raw_features": RAW_FEATURES,
                                          "numeric_model_inputs": NUMERIC, "categorical_model_inputs": CATEGORICAL},
            "Logistic reference feature set differs.")
    require(reference["provenance"] == provenance, "Logistic reference provenance differs.")
    policy = reference["alert_policy"]
    require(policy["fraction"] == ALERT_FRACTION and policy["tie_seed"] == TIE_SEED
            and policy["count_rule"] == "ceil(partition_rows * fraction)"
            and policy["ranking"] == "Score descending, SHA256('2006:' + TransactionID) ascending, ID ascending."
            and policy["fixed_threshold"] == 0.5 and policy["threshold_rule"] == "score >= threshold",
            "Logistic reference alert policy differs.")
    model = reference["model"]
    require(model["name"] == "logistic_regression" and model["converged"] is True
            and model["fit_partition"] == "train" and model["training_rows"] == len(y_train)
            and model["training_fraud_rows"] == int(sum(y_train)), "Logistic reference training metadata differs.")
    require(reference["validation"]["rows"] == len(y_validation)
            and reference["validation"]["fraud_rows"] == int(sum(y_validation)),
            "Logistic reference validation counts differ.")
    for name, actual in preprocessing.items():
        recorded = reference["preprocessing"][name]
        same = math.isclose(actual, recorded, rel_tol=1e-12, abs_tol=1e-12) if isinstance(actual, float) else actual == recorded
        require(same, f"Logistic reference preprocessing differs: {name}.")
    for name in ("numpy", "pandas", "scipy", "scikit-learn", "joblib", "threadpoolctl"):
        require(reference["environment"][name] == version(name), f"Environment differs from logistic reference: {name}.")
    require(set(reference["implementation_sha256"]) ==
            {"train_logistic.py", "dummy_baseline.py", "split_data.py", "inspect_data.py"},
            "Logistic reference implementation fingerprints are incomplete.")
    for name, checksum in reference["implementation_sha256"].items():
        require(name in ("train_logistic.py", "dummy_baseline.py", "split_data.py", "inspect_data.py"),
                "Unexpected implementation filename in reference.")
        require(sha256_file(Path(__file__).with_name(name)) == checksum,
                f"Implementation changed since logistic reference: {name}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data/raw")
    parser.add_argument("--assignments", type=Path, default=ROOT / "data/processed/split_assignments.csv")
    parser.add_argument("--split-report", type=Path, default=ROOT / "evidence/data-split.json")
    parser.add_argument("--logistic-report", type=Path, default=ROOT / "evidence/logistic-baseline.json")
    parser.add_argument("--report", type=Path, default=ROOT / "evidence/xgboost-baseline.json")
    args = parser.parse_args()
    protected = [args.data_dir / "train_transaction.csv", args.data_dir / "train_identity.csv",
                 args.assignments, args.split_report, args.logistic_report, ROOT / "evidence/dummy-baseline.json"]
    if any(args.report.resolve() == path.resolve()
           or (args.report.exists() and path.exists() and args.report.samefile(path)) for path in protected):
        parser.error("The report cannot overwrite inputs or existing baseline evidence.")
    command = [sys.executable, *sys.argv]
    report = {
        "schema_version": 1, "status": "FAIL",
        "run_time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reproduction_command": subprocess.list2cmdline(command) if sys.platform == "win32" else shlex.join(command),
        "environment": {"python": platform.python_version(), "xgboost": xgb.__version__,
                        **{name: version(name) for name in ("numpy", "pandas", "scipy", "scikit-learn", "joblib", "threadpoolctl")}},
        "implementation_sha256": {name: sha256_file(Path(__file__).with_name(name)) for name in
                                  ("train_xgboost.py", "train_logistic.py", "dummy_baseline.py", "split_data.py", "inspect_data.py")},
        "evaluation_partition": "validation", "test_performance_evaluated": False,
        "limitations": [
            "One prespecified configuration, not an exhaustive or equally budgeted tuning study.",
            "Reuses the logistic transaction_v1 features and its rare-category pooling limits.",
            "Encoded values are cast to float32 for XGBoost; logistic uses its existing numeric precision.",
            "Dense batches preserve observed zeros; the quantized training matrix still occupies memory.",
            "No validation early stopping, resampling, class weighting or probability calibration.",
            "The 1% budget is offline whole-partition ranking, not an online daily capacity simulation.",
            "Logistic metrics are copied from a verified compatible report, not a refitted logistic model.",
            "Model superiority is conditional on this feature set, configuration and validation period.",
            "Aggregate evidence only; no deployment model or transaction predictions are exported.",
        ],
    }
    try:
        reference_signature = file_signature(args.logistic_report)
        reference_hash = sha256_file(args.logistic_report)
        reference = json.loads(args.logistic_report.read_text(encoding="utf-8"))
        print("Verifying data and loading the same transaction_v1 development rows...", flush=True)
        train, y_train, validation, y_validation, provenance = load_development(args.data_dir, args.assignments, args.split_report)
        print("Fitting the same training-only preprocessing and checking the logistic reference...", flush=True)
        wrapper = build_pipeline()
        preprocess = wrapper.named_steps["preprocess"]
        start = time.perf_counter()
        with threadpool_limits(limits=1):
            encoded_train = preprocess.fit_transform(train)
            encoded_validation = preprocess.transform(validation)
        preprocessing_seconds = time.perf_counter() - start
        summary = preprocessing_summary(wrapper, train, validation)
        check_reference(reference, provenance, summary, y_train, y_validation)
        print(f"Training XGBoost: {len(train):,} rows, {encoded_train.shape[1]:,} encoded features, {ROUNDS} fixed rounds...", flush=True)
        start = time.perf_counter()
        with threadpool_limits(limits=1):
            booster, parameters = fit_booster(encoded_train, y_train, progress=True)
        fit_seconds = time.perf_counter() - start
        with threadpool_limits(limits=1):
            scores = predict_batched(booster, encoded_validation)
        metrics = evaluate_scores(y_validation, scores, validation.index)
        logistic = reference["validation"]["logistic"]
        prior = float(np.mean(y_train))
        dummy = evaluate_scores(y_validation, np.full(len(validation), prior), validation.index)
        require(dummy == reference["validation"]["dummy_same_validation_and_alert_policy"],
                "Recomputed dummy differs from logistic reference.")
        require(file_signature(args.logistic_report) == reference_signature,
                "Logistic reference changed during the run.")
        report.update(
            status="PASS", provenance=provenance, feature_set=reference["feature_set"],
            alert_policy=reference["alert_policy"], preprocessing=summary,
            comparison_reference={"filename": args.logistic_report.name, "sha256": reference_hash,
                                  "run_time_utc": reference["run_time_utc"], "compatibility_checks": "PASS"},
            model={"name": "xgboost", "fit_partition": "train", "training_rows": len(train),
                   "training_fraud_rows": int(sum(y_train)), "parameters": parameters,
                   "boosting_rounds": ROUNDS, "completed_rounds": booster.num_boosted_rounds(),
                   "early_stopping": False, "batch_rows": BATCH_ROWS,
                   "preprocessing_seconds": preprocessing_seconds, "matrix_and_fit_seconds": fit_seconds},
            validation={"rows": len(validation), "fraud_rows": int(sum(y_validation)),
                        "fraud_rate": float(np.mean(y_validation)), "xgboost": metrics,
                        "logistic_from_reference": logistic, "dummy_same_validation_and_alert_policy": dummy,
                        "xgboost_minus_logistic_average_precision": metrics["average_precision"] - logistic["average_precision"],
                        "xgboost_minus_logistic_budget_true_positives": metrics["at_top_1_percent"]["confusion_matrix"]["tp"]
                            - logistic["at_top_1_percent"]["confusion_matrix"]["tp"]},
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError, MemoryError, xgb.core.XGBoostError) as error:
        report["error"] = f"{type(error).__name__}: {error}"
    try:
        atomic_json(report, args.report)
    except OSError as error:
        print(f"Unable to save XGBoost report: {error}", file=sys.stderr)
        return 1
    if report["status"] != "PASS":
        print(f"XGBoost status: FAIL\n{report['error']}", file=sys.stderr)
        return 1
    print("XGBoost status: PASS")
    print(f"Completed {ROUNDS} rounds; matrix construction and fit {fit_seconds:.2f}s.")
    for name, values in (("XGBoost", metrics), ("Logistic", logistic), ("Dummy", dummy)):
        budget = values["at_top_1_percent"]
        print(f"{name}: validation AP {values['average_precision']:.6f}; ROC-AUC {values['roc_auc']:.6f}")
        print(f"  Top 1%: {budget['alert_count']:,} alerts; precision {budget['precision']:.2%}; recall {budget['recall']:.2%}")
    print("Test performance: not evaluated")
    print(f"Saved: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
