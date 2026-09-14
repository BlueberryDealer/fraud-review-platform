"""Add four verified past-only aggregates to both expanded models; evaluate validation only."""

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import gc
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
import pandas as pd
from scipy import sparse
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits

import build_history as history
import train_expanded as expanded
from dummy_baseline import check_ids, require, verify_fingerprint
from expanded_features import ExpandedPreprocessor, Partition, load_expanded
from split_data import ROOT, atomic_json, file_signature, sha256_file
from train_logistic import evaluate_scores
from train_xgboost import BATCH_ROWS, PARAMETERS, ROUNDS, fit_booster, predict_batched

HISTORY_COLUMNS = history.FEATURE_COLUMNS[1:]
IMPLEMENTATIONS = ("train_history_ablation.py", "build_history.py", *expanded.IMPLEMENTATIONS)
ENVIRONMENT_PACKAGES = ("numpy", "pandas", "scipy", "scikit-learn", "joblib", "threadpoolctl", "xgboost")
HISTORY_CHECKS = (
    "every_development_id_preserved_once", "history_strictly_precedes_current_time",
    "history_within_inclusive_lower_boundary", "missing_groups_have_unknown_history",
    "known_empty_groups_have_zero_count_and_sum", "empty_or_unknown_means_and_maxima_are_missing",
    "nonempty_aggregates_are_finite", "no_label_or_model_score_output", "no_test_rows_output",
)


def equivalent(actual, recorded):
    if isinstance(actual, dict):
        return isinstance(recorded, dict) and actual.keys() == recorded.keys() and all(
            equivalent(value, recorded[key]) for key, value in actual.items())
    if isinstance(actual, list):
        return isinstance(recorded, list) and len(actual) == len(recorded) and all(map(equivalent, actual, recorded))
    if isinstance(actual, float):
        return isinstance(recorded, (float, int)) and math.isclose(actual, recorded, rel_tol=1e-12, abs_tol=1e-12)
    return actual == recorded


def check_expanded_reference(reference, provenance, schema, base_summary, train, validation, audit_path):
    require(reference.get("schema_version") == 1 and reference.get("status") == "PASS"
            and reference.get("evaluation_partition") == "validation"
            and reference.get("test_performance_evaluated") is False, "A successful validation-only expanded reference is required.")
    require(reference["provenance"] == provenance, "Expanded reference provenance differs.")
    expected_features = {"name": "audited_expansion_v1", "raw_feature_count": len(schema["numeric"]) + len(schema["categorical"]), **schema}
    require(reference["feature_set"] == expected_features, "Expanded reference source feature set differs.")
    require(reference["alert_policy"] == expanded.POLICY
            and reference["primary_metric"] == "validation average precision", "Expanded reference evaluation policy differs.")
    require(reference["references"]["audit"]["sha256"] == sha256_file(audit_path), "Expanded reference uses a different audit.")
    for filename in expanded.IMPLEMENTATIONS:
        require(reference["implementation_sha256"].get(filename) == sha256_file(Path(__file__).with_name(filename)),
                f"Expanded reference implementation changed: {filename}.")
    for package in ENVIRONMENT_PACKAGES:
        require(reference["environment"][package] == version(package), f"Expanded reference environment differs: {package}.")
    recorded = {key: value for key, value in reference["preprocessing"].items() if key != "fit_and_transform_seconds"}
    require(equivalent(base_summary, recorded), "Original expanded preprocessing differs; the ablation would not be matched.")
    for name in ("logistic", "xgboost"):
        model = reference["models"][name]
        require(model["status"] == "PASS" and model["fit_partition"] == "train"
                and model["training_rows"] == len(train.target)
                and model["training_fraud_rows"] == int(train.target.sum()), "Expanded reference training metadata differs.")
    expected_logistic = {"converged": True, "solver": "lbfgs", "regularization": "L2", "C": 1.0,
                        "class_weight": None, "max_iter": 1000, "tol": 1e-4, "numerical_library_threads": 1}
    require(all(reference["models"]["logistic"].get(key) == value for key, value in expected_logistic.items()),
            "Expanded logistic configuration differs.")
    booster = reference["models"]["xgboost"]
    require(booster["parameters"] == {**PARAMETERS, "base_score": float(train.target.mean())}
            and booster["boosting_rounds"] == booster["completed_rounds"] == ROUNDS
            and booster["early_stopping"] is False, "Expanded XGBoost configuration differs.")
    require(reference["validation"]["rows"] == len(validation.target)
            and reference["validation"]["fraud_rows"] == int(validation.target.sum()), "Expanded validation counts differ.")


def load_verified_history(args, provenance, train, validation):
    """Verify producer policy, bytes, row alignment, source context and history structure."""
    report = json.loads(args.history_report.read_text(encoding="utf-8"))
    require(report.get("schema_version") == 1 and report.get("status") == "PASS"
            and report.get("feature_set") == "card1_history_v1"
            and report.get("model_fitted") is False and report.get("test_performance_evaluated") is False,
            "A successful card1_history_v1 construction report is required.")
    require(report["provenance"] == provenance, "History provenance differs from expanded data.")
    for filename in history.IMPLEMENTATIONS:
        require(report["implementation_sha256"].get(filename) == sha256_file(Path(__file__).with_name(filename)),
                f"History implementation changed: {filename}.")
    expected_policy = {
        "output_partitions": ["train", "validation"],
        "grouping": "Equal nonmissing stripped card1 strings; missing keys never pooled",
        "window_TransactionDT_units": history.WINDOW,
        "window_bounds": "current_DT - 86400 <= prior_DT < current_DT",
        "same_timestamp_policy": "Every equal-time transaction is excluded from every other's history",
        "current_transaction_excluded": True, "labels_used_for_history": False,
        "validation_context": "Training events and strictly earlier validation events; no validation labels",
        "availability_assumption": "All strictly earlier supplied events are available at the current event time; ingestion delay is not modelled",
        "model_feature_columns": history.FEATURE_COLUMNS, "context_columns": history.CONTEXT_COLUMNS,
    }
    require(all(report["policy"].get(key) == value for key, value in expected_policy.items()), "History policy differs.")
    require(all(report["integrity_checks"].get(key) is True for key in HISTORY_CHECKS)
            and report["reference_check"]["status"] == "PASS", "History checks are incomplete or failed.")
    fingerprint = verify_fingerprint(args.history_csv, report["output_file"])
    require(report["output_file"]["columns"] == history.OUTPUT_COLUMNS, "History report column schema differs.")
    require(pd.read_csv(args.history_csv, nrows=0).columns.tolist() == history.OUTPUT_COLUMNS,
            "History CSV columns differ; only the fixed context/aggregate schema is allowed.")
    # Round-trip numeric parsing preserves the producer's serialized float64 aggregates.
    dtypes = {name: "string" if name in ("TransactionID", "split", "card1") else np.float64
              for name in history.OUTPUT_COLUMNS}
    frame = pd.read_csv(args.history_csv, dtype=dtypes, float_precision="round_trip")
    check_ids(frame, "History CSV")
    expected_ids = np.concatenate([train.ids, validation.ids])
    require(len(frame) == len(expected_ids) == report["output_file"]["rows"]
            and set(frame.TransactionID) == set(expected_ids), "History IDs must match development IDs exactly.")
    frame = frame.set_index("TransactionID").loc[expected_ids].reset_index()
    require(frame["split"].tolist() == ["train"] * len(train.ids) + ["validation"] * len(validation.ids),
            "History partition membership differs from the verified assignments.")

    raw, raw_provenance = history.load_history_source(args.data_dir, args.assignments, args.split_report)
    require(raw_provenance == provenance, "Source data changed during history verification.")
    source = history.normalize_source(raw).set_index("TransactionID").loc[expected_ids].reset_index()
    for name in ("TransactionDT", "TransactionAmt"):
        require(np.array_equal(frame[name].to_numpy(), source[name].to_numpy()), f"History source context differs: {name}.")
    require(frame.card1.fillna("").tolist() == source.card1.fillna("").tolist(), "History grouping codes differ from source.")
    available = frame.card1.notna().to_numpy()
    require(np.array_equal(frame.card1_group_available.to_numpy(), available.astype(float)), "Incorrect group-availability flag.")
    count = frame[HISTORY_COLUMNS[0]].to_numpy()
    total, mean, maximum = [frame[name].to_numpy() for name in HISTORY_COLUMNS[1:]]
    first, last = [frame[name].to_numpy() for name in history.CONTEXT_COLUMNS[1:]]
    known_counts = count[available]
    require(np.isfinite(known_counts).all() and (known_counts >= 0).all()
            and (known_counts == np.floor(known_counts)).all() and (known_counts < len(frame)).all(), "Invalid history counts.")
    require(all(np.isnan(values[~available]).all() for values in (count, total, mean, maximum, first, last)),
            "Missing grouping keys must have unknown aggregates.")
    empty, nonempty = count == 0, count > 0
    require((total[empty] == 0).all() and all(np.isnan(values[empty]).all() for values in (mean, maximum, first, last)),
            "Empty-window history semantics differ.")
    require(all(np.isfinite(values[nonempty]).all() for values in (total, mean, maximum, first, last))
            and (total[nonempty] >= 0).all() and (maximum[nonempty] >= 0).all(), "Invalid nonempty history aggregates.")
    require(np.allclose(mean[nonempty], total[nonempty] / count[nonempty], rtol=1e-12, atol=1e-12)
            and (maximum[nonempty] <= total[nonempty] + 1e-10).all()
            and (mean[nonempty] <= maximum[nonempty] + 1e-10).all(), "History amount relationships differ.")
    times = frame.TransactionDT.to_numpy()
    require((first[nonempty] >= times[nonempty] - history.WINDOW).all()
            and (first[nonempty] <= last[nonempty]).all() and (last[nonempty] < times[nonempty]).all(),
            "History includes current, equal-time or out-of-window events.")
    complete = (times - history.WINDOW >= times.min()).astype(float)
    require(np.array_equal(frame[history.CONTEXT_COLUMNS[0]].to_numpy(), complete), "History observation-period flag differs.")
    for name in ("train", "validation"):
        mask = frame["split"].eq(name).to_numpy()
        expected = {"rows": int(mask.sum()), "missing_group_rows": int((mask & ~available).sum()),
                    "known_group_no_prior_rows_in_window": int((mask & empty).sum()),
                    "rows_with_prior_history": int((mask & nonempty).sum()),
                    "window_starts_before_observation_period": int((mask & (complete == 0)).sum()),
                    "maximum_prior_count": int(count[mask & available].max()) if (mask & available).any() else None}
        require(report["partitions"][name] == expected, f"History partition summary differs: {name}.")
    ordered = frame.sort_values(["TransactionDT", "TransactionID"], kind="stable").reset_index(drop=True)
    reference_check = history.check_against_reference(raw, ordered)
    require(reference_check == report["reference_check"], "History direct reference check differs from the producer report.")
    numeric = frame[HISTORY_COLUMNS].to_numpy(dtype=np.float64)
    require(not np.isinf(numeric).any() and not (numeric < 0).any(), "Invalid history model inputs.")
    # All four are nonnegative; this matches the expanded numeric transform/storage convention.
    compressed = np.log1p(numeric).astype(np.float32)
    return (compressed[:len(train.ids)], compressed[len(train.ids):],
            {"status": "PASS", "csv": fingerprint, "report_sha256": sha256_file(args.history_report),
             "source_context_and_partition_alignment": "PASS", "structural_checks": "PASS",
             "repeated_direct_reference_check": reference_check,
             "training_group_availability_constant": bool(len(np.unique(available[:len(train.ids)])) == 1)})


@dataclass
class HistoryPartition(Partition):
    history_numeric: np.ndarray


def attach_history(partition, values):
    require(values.shape == (len(partition.ids), len(HISTORY_COLUMNS)), "History input rows/columns are misaligned.")
    return HistoryPartition(partition.ids, partition.target, partition.numeric, partition.categorical,
                            partition.identity_present, values)


class HistoryPreprocessor(ExpandedPreprocessor):
    """Append a small history block; preserve the base encoded columns and their order."""

    def fit(self, train, schema):
        self.base = ExpandedPreprocessor().fit(train, schema)
        values = train.history_numeric
        require(not np.isinf(values).any() and not (values < 0).any(), "Invalid compressed history values.")
        self.medians, self.means, self.scales = np.zeros(4), np.zeros(4), np.ones(4)
        self.missing_columns = np.flatnonzero(np.isnan(values).any(axis=0))
        for i in range(4):
            column = values[:, i].astype(np.float64)
            require(not np.isnan(column).all(), f"History feature is all missing in training: {HISTORY_COLUMNS[i]}.")
            self.medians[i] = np.nanmedian(column)
            column[np.isnan(column)] = self.medians[i]
            scaler = StandardScaler().fit(column.reshape(-1, 1))
            self.means[i], self.scales[i] = scaler.mean_[0], scaler.scale_[0]
        self.width = self.base.width + 4 + len(self.missing_columns)
        return self

    def block(self, partition, start, stop):
        values = partition.history_numeric[start:stop].astype(np.float64)
        missing = np.isnan(values)
        scaled = (np.where(missing, self.medians, values) - self.means) / self.scales
        require(np.isfinite(scaled).all(), "Nonfinite transformed history.")
        return sparse.hstack([self.base.block(partition, start, stop), sparse.csr_matrix(scaled),
                              sparse.csr_matrix(missing[:, self.missing_columns], dtype=np.float64)], format="csr")

    def summary(self, train, validation):
        return {"fit_partition": "train", "base": self.base.summary(train, validation),
                "encoded_feature_count": self.width, "base_encoded_feature_count": self.base.width,
                "history_encoded_feature_count": self.width - self.base.width,
                "column_order": "Unchanged expanded encoded columns, then four standardized history values, then training-selected history missingness indicators",
                "history": {"raw_columns": HISTORY_COLUMNS, "transform": "log1p computed in float64 then stored as float32",
                    "numeric_statistics": {name: {"median": float(self.medians[i]), "mean": float(self.means[i]),
                        "scale": float(self.scales[i])} for i, name in enumerate(HISTORY_COLUMNS)},
                    "missing_indicator_columns": [HISTORY_COLUMNS[i] for i in self.missing_columns],
                    "training_missing_rows": {name: int(np.isnan(train.history_numeric[:, i]).sum()) for i, name in enumerate(HISTORY_COLUMNS)},
                    "validation_missing_rows": {name: int(np.isnan(validation.history_numeric[:, i]).sum()) for i, name in enumerate(HISTORY_COLUMNS)}}}


def run(args, report):
    inputs = [args.data_dir / "train_transaction.csv", args.data_dir / "train_identity.csv", args.assignments,
              args.split_report, args.audit, args.expanded_report, args.history_csv, args.history_report]
    signatures = {path: file_signature(path) for path in inputs}
    reference = json.loads(args.expanded_report.read_text(encoding="utf-8"))
    print("Loading verified expanded development features...", flush=True)
    started = time.perf_counter()
    train, validation, schema, provenance = load_expanded(args.data_dir, args.assignments, args.split_report, args.audit)
    print("Verifying history policy, CSV fingerprint, source context and direct-reference sample...", flush=True)
    train_values, validation_values, verification = load_verified_history(args, provenance, train, validation)
    train, validation = attach_history(train, train_values), attach_history(validation, validation_values)
    report.update(provenance=provenance, history_verification=verification,
        references={"expanded_comparison": {"filename": args.expanded_report.name, "sha256": sha256_file(args.expanded_report)},
                    "feature_audit": {"filename": args.audit.name, "sha256": sha256_file(args.audit)}},
        feature_set={"name": "audited_expansion_plus_card1_history_v1",
            "source_feature_count": len(schema["numeric"]) + len(schema["categorical"]), "base_schema": schema,
            "derived_history_columns": HISTORY_COLUMNS, "combined_input_field_count": len(schema["numeric"]) + len(schema["categorical"]) + 4,
            "excluded_history_context": ["card1_group_available", *history.CONTEXT_COLUMNS]},
        loading_and_verification_seconds=time.perf_counter() - started)
    print("Fitting training-only preprocessing and checking the unchanged expanded representation...", flush=True)
    started = time.perf_counter()
    with threadpool_limits(limits=1):
        preprocessing = HistoryPreprocessor().fit(train, schema)
        summary = preprocessing.summary(train, validation)
        check_expanded_reference(reference, provenance, schema, summary["base"], train, validation, args.audit)
        encoded_train = preprocessing.transform(train)
        encoded_validation = preprocessing.transform(validation)
    report["preprocessing"] = {**summary, "fit_and_transform_seconds": time.perf_counter() - started,
                                "base_reference_compatibility": "PASS"}
    y_train, y_validation, ids = train.target, validation.target, validation.ids
    del train, validation, train_values, validation_values, preprocessing
    gc.collect()
    report["memory"] = {"train_csr_bytes": expanded.matrix_bytes(encoded_train),
                        "validation_csr_bytes": expanded.matrix_bytes(encoded_validation),
                        "scope": "Encoded arrays only, not peak process RAM", "xgboost_dense_batch_rows": BATCH_ROWS}
    dummy = evaluate_scores(y_validation, np.full(len(y_validation), float(y_train.mean())), ids)
    require(dummy == reference["validation"]["dummy"], "Expanded dummy reference metrics differ.")
    report["validation"] = {"rows": len(y_validation), "fraud_rows": int(y_validation.sum()), "dummy": dummy,
        "logistic_without_history_from_reference": reference["validation"]["logistic_expanded"],
        "xgboost_without_history_from_reference": reference["validation"]["xgboost_expanded"]}
    report["models"] = {}
    atomic_json(report, args.report)
    print(f"Encoded features: {encoded_train.shape[1]:,} ({summary['base_encoded_feature_count']:,} original + "
          f"{summary['history_encoded_feature_count']} history/indicators).", flush=True)
    print(f"Train + validation CSR: {(expanded.matrix_bytes(encoded_train)+expanded.matrix_bytes(encoded_validation))/2**30:.2f} GiB (not peak RAM).", flush=True)
    print("Fitting logistic regression with history (maximum 1,000 iterations)...", flush=True)
    started = time.perf_counter()
    model = expanded.fit_logistic(encoded_train, y_train)
    fit_seconds = time.perf_counter() - started
    with threadpool_limits(limits=1):
        scores = model.predict_proba(encoded_validation)[:, 1]
    report["models"]["logistic"] = {"status": "PASS", "fit_partition": "train", "training_rows": len(y_train),
        "training_fraud_rows": int(y_train.sum()), "solver": "lbfgs", "regularization": "L2", "C": 1.0,
        "class_weight": None, "max_iter": 1000, "tol": 1e-4, "converged": True,
        "iterations": int(model.n_iter_.max()), "fit_seconds": fit_seconds, "numerical_library_threads": 1}
    report["validation"]["logistic_with_history"] = evaluate_scores(y_validation, scores, ids)
    del model, scores
    gc.collect()
    atomic_json(report, args.report)
    print(f"Logistic completed; validation AP {report['validation']['logistic_with_history']['average_precision']:.6f}.", flush=True)
    print(f"Fitting XGBoost with history ({ROUNDS} fixed rounds)...", flush=True)
    started = time.perf_counter()
    with threadpool_limits(limits=1):
        model, parameters = fit_booster(encoded_train, y_train, progress=True)
    fit_seconds = time.perf_counter() - started
    with threadpool_limits(limits=1):
        scores = predict_batched(model, encoded_validation)
    report["models"]["xgboost"] = {"status": "PASS", "fit_partition": "train", "training_rows": len(y_train),
        "training_fraud_rows": int(y_train.sum()), "parameters": parameters, "boosting_rounds": ROUNDS,
        "completed_rounds": model.num_boosted_rounds(), "early_stopping": False, "matrix_and_fit_seconds": fit_seconds}
    report["validation"]["xgboost_with_history"] = evaluate_scores(y_validation, scores, ids)
    v = report["validation"]
    report["differences"] = {f"{name}_history_minus_no_history": expanded.difference(v[f"{name}_with_history"], v[f"{name}_without_history_from_reference"])
                              for name in ("logistic", "xgboost")}
    report["differences"]["xgboost_minus_logistic_with_history"] = expanded.difference(v["xgboost_with_history"], v["logistic_with_history"])
    require(all(file_signature(path) == signatures[path] for path in inputs), "An input or reference changed during the ablation.")
    report["status"] = "PASS"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name, default in (("data-dir", "data/raw"), ("assignments", "data/processed/split_assignments.csv"),
                          ("split-report", "evidence/data-split.json"), ("audit", "evidence/feature-audit.json"),
                          ("expanded-report", "evidence/expanded-comparison.json"), ("history-csv", "data/processed/card1-history.csv"),
                          ("history-report", "evidence/history-features.json"), ("report", "evidence/history-ablation.json")):
        parser.add_argument("--" + name, type=Path, default=ROOT / default)
    args = parser.parse_args()
    protected = [args.data_dir / "train_transaction.csv", args.data_dir / "train_identity.csv", args.assignments,
                 args.split_report, args.audit, args.expanded_report, args.history_csv, args.history_report,
                 *[Path(__file__).with_name(name) for name in IMPLEMENTATIONS],
                 *[ROOT / "evidence" / name for name in ("data-inspection.txt", "data-split.json", "feature-audit.json",
                  "dummy-baseline.json", "logistic-baseline.json", "xgboost-baseline.json", "expanded-comparison.json", "history-features.json")]]
    if any(args.report.resolve() == path.resolve() or (args.report.exists() and path.exists() and args.report.samefile(path)) for path in protected):
        parser.error("The ablation report cannot overwrite inputs, earlier evidence or implementation files.")
    command = ([".\\.venv\\Scripts\\python.exe"] if sys.platform == "win32" else ["python"]) + ["analytics/train_history_ablation.py", *sys.argv[1:]]
    report = {"schema_version": 1, "status": "RUNNING", "run_time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reproduction_command": subprocess.list2cmdline(command) if sys.platform == "win32" else shlex.join(command),
        "environment": {"python": platform.python_version(), **{name: version(name) for name in ENVIRONMENT_PACKAGES}},
        "implementation_sha256": {name: sha256_file(Path(__file__).with_name(name)) for name in IMPLEMENTATIONS},
        "evaluation_partition": "validation", "test_performance_evaluated": False,
        "alert_policy": expanded.POLICY, "primary_metric": "validation average precision",
        "limitations": [
            "Four history aggregates and their training-selected missingness indicators are added together; this does not isolate individual contributions.",
            "No-history performance is copied from a verified compatible report, not refitted; base preprocessing is refitted and checked against that report.",
            "Both models use the same combined representation and original settings, one numerical thread, no tuning, early stopping, class weighting or calibration.",
            "The history grouping is a shared card1 code, not a verified unique card, account or person.",
            "History uses training events and strictly earlier validation event facts under immediate-availability replay; no labels enter history features.",
            "Source bytes are read for integrity but test rows enter neither preprocessing, history features, model fitting nor performance metrics.",
            "Existing masked engineered features retain their decision-time availability and leakage limitations.",
            "The repeated 100-case direct-history check is sampled, not an exhaustive independent recomputation.",
            "Probability-score quality and agent usefulness require separate evaluation; no model artifact or individual predictions are exported.",
            "RUNNING or FAIL is not a complete comparison; any completed intermediate model metrics are diagnostic evidence only.",
        ]}
    started = time.perf_counter()
    try:
        atomic_json(report, args.report)
        run(args, report)
    except (Exception, KeyboardInterrupt) as error:
        report.update(status="FAIL", error=f"{type(error).__name__}: {error}")
    report.update(elapsed_seconds=time.perf_counter() - started,
                  finished_time_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    try:
        atomic_json(report, args.report)
    except OSError as error:
        print(f"Unable to save history ablation report: {error}", file=sys.stderr)
        return 1
    if report["status"] != "PASS":
        print(f"History ablation: FAIL\n{report['error']}\nSaved: {args.report}", file=sys.stderr)
        return 1
    print("History ablation: PASS")
    for name in ("logistic_without_history_from_reference", "xgboost_without_history_from_reference", "logistic_with_history", "xgboost_with_history"):
        m = report["validation"][name]
        b = m["at_top_1_percent"]
        print(f"{name}: AP {m['average_precision']:.6f}; ROC-AUC {m['roc_auc']:.6f}; top 1% precision {b['precision']:.2%}, "
              f"recall {b['recall']:.2%}; fraud caught {b['confusion_matrix']['tp']} / {b['alert_count']} alerts")
    print(f"Test performance: not evaluated\nSaved: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
