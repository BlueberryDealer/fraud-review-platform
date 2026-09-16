"""Train the transaction_v1 logistic baseline and evaluate validation only."""

import argparse
from datetime import datetime, timezone
import hashlib
from importlib.metadata import version
import math
from pathlib import Path
import platform
import shlex
import subprocess
import sys
import time
import warnings

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.exceptions import ConvergenceWarning
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, log_loss, roc_auc_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from threadpoolctl import threadpool_limits

from dummy_baseline import load_verified_labels, require
from split_data import ROOT, atomic_json, file_signature, sha256_file


NUMERIC = ["log1p_TransactionAmt"]
CATEGORICAL = ["ProductCD", "card1", "card2", "card3", "card4", "card5", "card6",
               "addr1", "addr2", "P_emaildomain", "R_emaildomain"]
RAW_FEATURES = ["TransactionAmt", *CATEGORICAL]
FEATURE_SET = "transaction_v1"
ALERT_FRACTION = 0.01
TIE_SEED = 2006


def prepare_features(raw):
    """Stateless conversion; no learned statistics and no target/ID columns."""
    require(set(RAW_FEATURES).issubset(raw.columns), "Missing required transaction_v1 features.")
    amount_text = raw["TransactionAmt"].astype("string").str.strip().replace("", pd.NA)
    amount = pd.to_numeric(amount_text, errors="coerce").to_numpy(dtype=float, na_value=np.nan)
    require(not (amount_text.notna().to_numpy() & np.isnan(amount)).any()
            and not np.isinf(amount).any() and not (amount < 0).any(),
            "TransactionAmt must be missing or a finite, nonnegative number.")
    features = pd.DataFrame({NUMERIC[0]: np.log1p(amount)}, index=raw.index)
    for column in CATEGORICAL:
        values = raw[column].astype("string").str.strip().replace("", pd.NA)
        # Prefix observed values so a real category cannot collide with the missing token.
        features[column] = ("value:" + values).fillna("missing:").astype(object)
    return features


def load_development(data_dir, assignments_path, split_report):
    paths = [data_dir / "train_transaction.csv", data_dir / "train_identity.csv",
             assignments_path, split_report]
    signatures = {path: file_signature(path) for path in paths}
    _, provenance = load_verified_labels(data_dir, assignments_path, split_report)
    assignments = pd.read_csv(assignments_path, dtype="string")
    development = assignments.loc[assignments["split"].isin(["train", "validation"])]
    chunks = []
    for chunk in pd.read_csv(paths[0], usecols=["TransactionID", "isFraud", *RAW_FEATURES],
                             dtype="string", chunksize=100_000):
        # Exclude test rows before feature conversion, fitting, or metric calculation.
        chunks.append(chunk.loc[chunk["TransactionID"].isin(development["TransactionID"])])
    raw = pd.concat(chunks, ignore_index=True).set_index("TransactionID")
    require(raw.index.is_unique and len(raw) == len(development), "Development IDs do not match.")
    raw = raw.loc[development["TransactionID"].tolist()]
    features = prepare_features(raw)
    target = pd.to_numeric(raw["isFraud"], errors="raise").to_numpy(dtype=int)
    train_mask = development["split"].eq("train").to_numpy()
    require(all(file_signature(path) == signatures[path] for path in paths),
            "An input changed during loading; rerun with stable files.")
    return (features.loc[train_mask], target[train_mask], features.loc[~train_mask],
            target[~train_mask], provenance)


def build_pipeline():
    preprocessing = ColumnTransformer([
        ("amount", Pipeline([
            ("imputer", SimpleImputer(strategy="median", keep_empty_features=True)),
            ("scaler", StandardScaler()),
        ]), NUMERIC),
        ("categories", OneHotEncoder(handle_unknown="infrequent_if_exist", min_frequency=25,
                                      max_categories=128, sparse_output=True), CATEGORICAL),
    ], remainder="drop", sparse_threshold=1.0)
    return Pipeline([
        ("preprocess", preprocessing),
        ("classifier", LogisticRegression(solver="lbfgs", l1_ratio=0.0, C=1.0,
                                          class_weight=None, max_iter=1000, tol=1e-4)),
    ])


def fit_model(features, target):
    require(set(target) == {0, 1}, "Training requires both binary classes.")
    pipeline = build_pipeline()
    # A nonconverged fit is a failed experiment, not an accepted candidate.
    with warnings.catch_warnings():
        warnings.simplefilter("error", ConvergenceWarning)
        with threadpool_limits(limits=1):
            pipeline.fit(features, target)
    classifier = pipeline.named_steps["classifier"]
    require(np.isfinite(classifier.coef_).all() and np.isfinite(classifier.intercept_).all(),
            "Nonfinite fitted coefficients.")
    return pipeline


def select_alerts(ids, scores, fraction=ALERT_FRACTION):
    """Select an exact offline review budget without consulting labels."""
    require(math.isfinite(fraction) and 0 < fraction <= 1, "Invalid alert fraction.")
    scores = np.asarray(scores, dtype=float)
    ids = [str(value) for value in ids]
    require(len(ids) == len(scores) > 0 and len(set(ids)) == len(ids), "Alert IDs must be unique and aligned.")
    require(np.isfinite(scores).all() and ((scores >= 0) & (scores <= 1)).all(), "Invalid probability scores.")
    count = math.ceil(len(ids) * fraction)
    keys = [hashlib.sha256(f"{TIE_SEED}:{value}".encode("utf-8")).hexdigest() for value in ids]
    order = sorted(range(len(ids)), key=lambda i: (-float(scores[i]), keys[i], ids[i]))
    selected = np.zeros(len(ids), dtype=bool)
    selected[order[:count]] = True
    return selected


def decision_metrics(target, selected):
    target = np.asarray(target, dtype=int)
    selected = np.asarray(selected, dtype=bool)
    tp = int(((target == 1) & selected).sum())
    fp = int(((target == 0) & selected).sum())
    fn = int(((target == 1) & ~selected).sum())
    tn = int(((target == 0) & ~selected).sum())
    return {"alert_count": tp + fp, "accuracy": (tp + tn) / len(target),
            "precision": tp / (tp + fp) if tp + fp else None,
            "recall": tp / (tp + fn), "f1": 2 * tp / (2 * tp + fp + fn),
            "confusion_matrix": {"tn": tn, "fp": fp, "fn": fn, "tp": tp}}


def evaluate_scores(target, scores, ids):
    target, scores = np.asarray(target), np.asarray(scores, dtype=float)
    require(set(target) == {0, 1} and len(target) == len(scores), "Evaluation requires aligned binary labels and both classes.")
    selected = select_alerts(ids, scores)
    return {
        "average_precision": float(average_precision_score(target, scores)),
        "roc_auc": float(roc_auc_score(target, scores)),
        "brier_score": float(brier_score_loss(target, scores)),
        "log_loss": float(log_loss(target, scores, labels=[0, 1])),
        "at_threshold_0_5": decision_metrics(target, scores >= 0.5),
        "at_top_1_percent": decision_metrics(target, selected),
    }


def preprocessing_summary(pipeline, train, validation):
    preprocess = pipeline.named_steps["preprocess"]
    encoder = preprocess.named_transformers_["categories"]
    amount = preprocess.named_transformers_["amount"]
    return {
        "fit_partition": "train", "encoded_feature_count": len(preprocess.get_feature_names_out()),
        "log_amount_imputation_median": float(amount.named_steps["imputer"].statistics_[0]),
        "log_amount_scaler_mean": float(amount.named_steps["scaler"].mean_[0]),
        "log_amount_scaler_scale": float(amount.named_steps["scaler"].scale_[0]),
        "categorical_min_frequency": 25, "categorical_max_categories": 128,
        "unknown_category_policy": "Map to fitted infrequent group if present; otherwise all-zero encoding.",
        "missing_category_token": "missing:",
        "training_category_counts": {name: len(values) for name, values in zip(CATEGORICAL, encoder.categories_)},
        "validation_unseen_category_rows": {name: int((~validation[name].isin(values)).sum())
                                            for name, values in zip(CATEGORICAL, encoder.categories_)},
        "training_missing_amount_rows": int(train[NUMERIC[0]].isna().sum()),
        "validation_missing_amount_rows": int(validation[NUMERIC[0]].isna().sum()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data/raw")
    parser.add_argument("--assignments", type=Path, default=ROOT / "data/processed/split_assignments.csv")
    parser.add_argument("--split-report", type=Path, default=ROOT / "evidence/data-split.json")
    parser.add_argument("--report", type=Path, default=ROOT / "evidence/logistic-baseline.json")
    args = parser.parse_args()
    protected = [args.data_dir / "train_transaction.csv", args.data_dir / "train_identity.csv",
                 args.assignments, args.split_report, ROOT / "evidence/dummy-baseline.json"]
    if any(args.report.resolve() == path.resolve()
           or (args.report.exists() and path.exists() and args.report.samefile(path)) for path in protected):
        parser.error("The report cannot overwrite an input or the existing dummy report.")
    command = [sys.executable, *sys.argv]
    report = {
        "schema_version": 1, "status": "FAIL",
        "run_time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reproduction_command": subprocess.list2cmdline(command) if sys.platform == "win32" else shlex.join(command),
        "environment": {"python": platform.python_version(), **{name: version(name) for name in
                        ("numpy", "pandas", "scipy", "scikit-learn", "joblib", "threadpoolctl")}},
        "implementation_sha256": {name: sha256_file(Path(__file__).with_name(name)) for name in
                                  ("train_logistic.py", "dummy_baseline.py", "split_data.py", "inspect_data.py")},
        "evaluation_partition": "validation", "test_performance_evaluated": False,
        "feature_set": {"name": FEATURE_SET, "raw_features": RAW_FEATURES,
                        "numeric_model_inputs": NUMERIC, "categorical_model_inputs": CATEGORICAL},
        "alert_policy": {"fraction": ALERT_FRACTION, "count_rule": "ceil(partition_rows * fraction)",
                         "ranking": "Score descending, SHA256('2006:' + TransactionID) ascending, ID ascending.",
                         "tie_seed": TIE_SEED, "purpose": "Predeclared simulated offline review budget, not measured staffing capacity.",
                         "fixed_threshold": 0.5, "threshold_rule": "score >= threshold"},
        "limitations": [
            "Initial transaction-only feature set; excludes identity, C/D/V/M groups and history features.",
            "card and address codes remain nominal categories; individual meanings are not inferred.",
            "card1 is a shared-code grouping, not a verified unique card or customer identifier.",
            "Compare XGBoost on this same feature set first; richer features require a separate matched comparison.",
            "No resampling, class weighting, tuning or probability calibration in this first experiment.",
            "Top-1% selection is an offline whole-partition ranking, not an online daily capacity simulation.",
            "Dummy budget results depend on the fixed tie policy; its scores contain no ranking signal.",
            "Inputs include test bytes for integrity checks, but test rows do not enter preprocessing, fitting or performance metrics.",
            "Only aggregate evidence is saved; a deployment model and transaction predictions are not exported at this stage.",
        ],
    }
    try:
        print("Verifying split fingerprints and loading transaction_v1 features...", flush=True)
        train, y_train, validation, y_validation, provenance = load_development(args.data_dir, args.assignments, args.split_report)
        print(f"Training on {len(train):,} rows; validation has {len(validation):,} rows.", flush=True)
        print("Fitting training-only preprocessing and logistic regression...", flush=True)
        start = time.perf_counter()
        pipeline = fit_model(train, y_train)
        fit_seconds = time.perf_counter() - start
        with threadpool_limits(limits=1):
            scores = pipeline.predict_proba(validation)[:, 1]
        logistic = evaluate_scores(y_validation, scores, validation.index)
        prior = float(y_train.mean())
        dummy = evaluate_scores(y_validation, np.full(len(validation), prior), validation.index)
        classifier = pipeline.named_steps["classifier"]
        report.update(
            status="PASS", provenance=provenance,
            model={"name": "logistic_regression", "fit_partition": "train", "training_rows": len(train),
                   "training_fraud_rows": int(y_train.sum()), "solver": "lbfgs", "regularization": "L2",
                   "C": 1.0, "class_weight": None, "max_iter": 1000, "tol": 1e-4,
                   "iterations": int(classifier.n_iter_[0]), "converged": True, "fit_seconds": fit_seconds,
                   "numerical_library_threads": 1},
            preprocessing=preprocessing_summary(pipeline, train, validation),
            validation={"rows": len(validation), "fraud_rows": int(y_validation.sum()),
                        "fraud_rate": float(y_validation.mean()), "logistic": logistic,
                        "dummy_same_validation_and_alert_policy": dummy,
                        "logistic_minus_dummy_average_precision": logistic["average_precision"] - dummy["average_precision"]},
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ConvergenceWarning) as error:
        report["error"] = str(error)
    try:
        atomic_json(report, args.report)
    except OSError as error:
        print(f"Unable to save logistic report: {error}", file=sys.stderr)
        return 1
    if report["status"] != "PASS":
        print(f"Logistic status: FAIL\n{report['error']}", file=sys.stderr)
        return 1
    print("Logistic status: PASS")
    print(f"Converged in {report['model']['iterations']} iterations; fit {fit_seconds:.2f}s.")
    for name, metrics in (("Logistic", logistic), ("Dummy", dummy)):
        budget = metrics["at_top_1_percent"]
        print(f"{name}: validation AP {metrics['average_precision']:.6f}; ROC-AUC {metrics['roc_auc']:.6f}")
        print(f"  Top 1%: {budget['alert_count']:,} alerts; precision {budget['precision']:.2%}; recall {budget['recall']:.2%}")
    print("Test performance: not evaluated")
    print(f"Saved: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
