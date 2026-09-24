"""Evaluate the selected scoring model once on the held-out test partition.

This is the only code in the repository that reads test labels. It scores the
exact bundle shipped in the container, first confirms that bundle reproduces its
recorded validation metrics, and records that test labels have been read before
reading them, so a second run is refused unless a reason for repeating is given.
"""

import argparse
from contextlib import closing
from datetime import datetime, timezone
from importlib.metadata import version
import math
import platform
from pathlib import Path
import sys

import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, roc_auc_score

from build_native_validation_queue import raw_validation_batches, validation_labels
from dummy_baseline import load_verified_labels, require
from split_data import ROOT, atomic_json, file_signature, sha256_file
from train_expanded import POLICY
from train_history_ablation import equivalent
from train_logistic import evaluate_scores

sys.path.insert(0, str(ROOT / "src"))
from fraud_scoring import read_json
from fraud_scoring_native import Scorer, runtime_files

KIND = "held_out_test_evaluation"
BOOTSTRAP_SEED = 2006
BUNDLE_FILES = ("manifest.json", "model.ubj", "preprocessing.json", "synthetic-request.json")


class AlreadyEvaluated(Exception):
    """Test labels were read by an earlier run; refuse without writing anything."""


def check_previous(report_path, repeat_reason):
    """Return a record of the previous run, or refuse if test labels were already read."""
    if not report_path.exists():
        return None
    previous = read_json(report_path)
    require(previous.get("kind") == KIND, "Existing report belongs to another stage.")
    if not previous.get("test_labels_read"):
        return None  # an earlier attempt failed before seeing any test label
    if not repeat_reason:
        raise AlreadyEvaluated(
            f"Test labels were already read at {previous.get('test_labels_read_utc', 'an earlier run')}. "
            "Evaluating again would let the test set influence decisions. If this repeat is "
            "deliberate, pass --repeat-reason explaining why; it is recorded in the report.")
    return {"previous_report_sha256": sha256_file(report_path),
            "previous_status": previous.get("status"),
            "previous_test_labels_read_utc": previous.get("test_labels_read_utc"),
            "reason": repeat_reason}


def score_partition(scorer, data_dir, ids):
    """Score raw records through the standalone runtime, aligned to ids."""
    lookup = pd.Index(ids)
    require(lookup.is_unique and len(ids) > 0, "Invalid partition IDs.")
    scores = np.full(len(ids), np.nan, dtype=np.float32)
    seen = np.zeros(len(ids), dtype=bool)
    schema = {"source_columns": scorer.rules["source_columns"]}
    with closing(raw_validation_batches(data_dir, ids, schema)) as batches:
        for records in batches:
            requested = [record["TransactionID"] for record in records]
            results = scorer.score(records)
            require([row["TransactionID"] for row in results] == requested,
                    "Scorer returned misaligned transaction IDs.")
            require(all(row["model_version"] == scorer.manifest["model_version"] for row in results),
                    "Scorer returned an unexpected model version.")
            positions = lookup.get_indexer(requested)
            require((positions >= 0).all() and not seen[positions].any(),
                    "Duplicate or unknown scored transaction.")
            scores[positions] = [row["fraud_score"] for row in results]
            seen[positions] = True
    require(seen.all(), "Some transactions were not scored.")
    return scores


def identity_coverage(data_dir, ids):
    matched = pd.read_csv(data_dir / "train_identity.csv", usecols=["TransactionID"], dtype="string")
    count = int(pd.Index(ids).isin(matched["TransactionID"]).sum())
    return {"rows_with_identity": count, "rows": len(ids), "coverage": count / len(ids)}


def bootstrap_intervals(target, scores, samples, seed, fraction=POLICY["fraction"]):
    """Percentile intervals from resampling transactions with replacement.

    Within each resample the alert budget is recomputed as ceil(rows * fraction)
    and alerts are the highest scores; ties are rare for continuous model scores
    and are broken by position.
    """
    require(samples >= 10, "At least 10 bootstrap samples are required.")
    rng = np.random.default_rng(seed)
    target = np.asarray(target, dtype=np.int8)
    scores = np.asarray(scores, dtype=np.float64)
    n = len(target)
    budget = math.ceil(n * fraction)
    values = {name: [] for name in ("average_precision", "average_precision_minus_prevalence",
                                    "roc_auc", "precision_at_budget", "recall_at_budget")}
    skipped = 0
    for _ in range(samples):
        index = rng.integers(0, n, n)
        t, s = target[index], scores[index]
        positives = int(t.sum())
        if positives in (0, n):
            skipped += 1
            continue
        ap = float(average_precision_score(t, s))
        top = np.argsort(-s, kind="stable")[:budget]
        caught = int(t[top].sum())
        values["average_precision"].append(ap)
        values["average_precision_minus_prevalence"].append(ap - positives / n)
        values["roc_auc"].append(float(roc_auc_score(t, s)))
        values["precision_at_budget"].append(caught / budget)
        values["recall_at_budget"].append(caught / positives)
    require(skipped < samples, "Every bootstrap sample contained a single class.")
    return {
        "method": "percentile bootstrap over transactions, 95% interval",
        "samples_requested": samples, "samples_used": samples - skipped,
        "samples_skipped_single_class": skipped, "seed": seed, "alert_budget_rows": budget,
        "intervals": {name: {"lower": float(np.percentile(v, 2.5)),
                             "upper": float(np.percentile(v, 97.5))}
                      for name, v in values.items()},
    }


def execute(args, report, save):
    inputs = [args.data_dir / "train_transaction.csv", args.data_dir / "train_identity.csv",
              args.assignments, args.split_report, args.export_report,
              *[args.bundle / name for name in BUNDLE_FILES], Path(__file__),
              *[ROOT / "src" / name for name in runtime_files()]]
    signatures = {path: file_signature(path) for path in inputs}

    print("Verifying source data, split, export evidence and saved bundle...", flush=True)
    labels, provenance = load_verified_labels(args.data_dir, args.assignments, args.split_report)
    reference = read_json(args.export_report)
    require(reference.get("schema_version") == 1 and reference.get("kind") == "native_scoring_export"
            and reference.get("status") == "PASS" and reference.get("model_fitted") is False
            and reference.get("fit_partition") == "train"
            and reference.get("evaluation_partition") == "validation"
            and reference.get("test_performance_evaluated") is False,
            "A successful validation-only native scoring export is required.")
    require(reference["provenance"] == provenance, "Export provenance differs from the verified split.")
    require(reference["alert_policy"] == POLICY, "Export alert policy differs.")
    require(sha256_file(args.bundle / "manifest.json") == reference["bundle"]["manifest_sha256"],
            "Bundle manifest differs from export evidence.")
    scorer = Scorer(args.bundle)
    require(scorer.manifest["model_version"] == reference["bundle"]["model_version"]
            and scorer.manifest["files"] == reference["bundle"]["files"]
            and scorer.manifest["selection"]["candidate"] == reference["selected_candidate"],
            "Bundle does not match the recorded model selection.")

    assignments = pd.read_csv(args.assignments, dtype="string")
    validation_ids = assignments.loc[assignments["split"].eq("validation"), "TransactionID"].tolist()
    test_ids = assignments.loc[assignments["split"].eq("test"), "TransactionID"].tolist()
    require(len(validation_ids) == reference["validation"]["rows"] == len(labels["validation"]),
            "Validation population differs.")
    require(len(test_ids) > 0 and not set(test_ids) & set(validation_ids), "Invalid test partition.")

    # The evaluated artefact must be the selected one: reproduce its validation result first.
    print(f"Reproducing validation metrics on {len(validation_ids):,} transactions...", flush=True)
    validation_scores = score_partition(scorer, args.data_dir, validation_ids)
    validation_target = validation_labels(args.data_dir, validation_ids)
    validation_metrics = evaluate_scores(validation_target, validation_scores,
                                         np.asarray(validation_ids, dtype=object))
    require(equivalent(validation_metrics, reference["validation"]["metrics"]),
            "The bundle does not reproduce its recorded validation metrics.")

    print(f"Scoring {len(test_ids):,} held-out test transactions; no training...", flush=True)
    test_scores = score_partition(scorer, args.data_dir, test_ids)
    coverage = {"validation": identity_coverage(args.data_dir, validation_ids),
                "test": identity_coverage(args.data_dir, test_ids)}
    score_summary = {name: {"mean": float(values.mean()), "median": float(np.median(values)),
                            "p99": float(np.percentile(values, 99))}
                     for name, values in (("validation", validation_scores), ("test", test_scores))}

    # From here on the test set has been seen. Record that first, so even a crash
    # part-way through leaves evidence that blocks a silent second attempt.
    report["test_labels_read"] = True
    report["test_labels_read_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    save()

    target = validation_labels(args.data_dir, test_ids)
    require(set(np.unique(target)) == {0, 1}, "The test partition must contain both classes.")
    ids = np.asarray(test_ids, dtype=object)
    metrics = evaluate_scores(target, test_scores, ids)
    prevalence = float(labels["train"].mean())
    baseline = evaluate_scores(target, np.full(len(test_ids), prevalence, dtype=np.float64), ids)
    print(f"Bootstrapping {args.bootstrap_samples:,} resamples...", flush=True)
    intervals = bootstrap_intervals(target, test_scores, args.bootstrap_samples, BOOTSTRAP_SEED)

    require(all(file_signature(path) == signatures[path] for path in inputs),
            "An input changed during evaluation.")
    report.update(
        provenance=provenance,
        model_version=scorer.manifest["model_version"],
        selected_candidate=reference["selected_candidate"],
        bundle_manifest_sha256=sha256_file(args.bundle / "manifest.json"),
        export_report_sha256=sha256_file(args.export_report),
        validation_reproduction="PASS",
        test_performance_evaluated=True,
        partitions={
            "train": {"rows": len(labels["train"]), "fraud_rows": int(labels["train"].sum()),
                      "fraud_rate": prevalence},
            "validation": {"rows": len(validation_ids), "fraud_rows": int(validation_target.sum()),
                           "fraud_rate": float(validation_target.mean())},
            "test": {"rows": len(test_ids), "fraud_rows": int(target.sum()),
                     "fraud_rate": float(target.mean())},
        },
        identity_coverage=coverage,
        score_distribution=score_summary,
        validation_metrics=validation_metrics,
        test_metrics=metrics,
        test_constant_prior_baseline={"constant_score": prevalence, "metrics": baseline},
        test_bootstrap=intervals,
        validation_minus_test_average_precision=(
            validation_metrics["average_precision"] - metrics["average_precision"]),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data/raw")
    parser.add_argument("--assignments", type=Path, default=ROOT / "data/processed/split_assignments.csv")
    parser.add_argument("--split-report", type=Path, default=ROOT / "evidence/data-split.json")
    parser.add_argument("--export-report", type=Path, default=ROOT / "evidence/native-scoring-export.json")
    parser.add_argument("--bundle", type=Path, default=ROOT / "src/models/scoring-model-v3")
    parser.add_argument("--report", type=Path, default=ROOT / "evidence/test-evaluation.json")
    parser.add_argument("--bootstrap-samples", type=int, default=1000)
    parser.add_argument("--repeat-reason", default="",
                        help="Required to evaluate again after test labels were read; recorded in the report.")
    args = parser.parse_args()

    protected = [args.data_dir / "train_transaction.csv", args.data_dir / "train_identity.csv",
                 args.assignments, args.split_report, args.export_report,
                 *[args.bundle / name for name in BUNDLE_FILES]]
    if args.report.is_symlink() or args.report.suffix != ".json" or any(
            args.report.resolve() == path.resolve() for path in protected):
        parser.error("Report must be a separate JSON file, not an input.")

    try:
        repeat = check_previous(args.report, args.repeat_reason.strip())
    except AlreadyEvaluated as error:
        print(f"Held-out test evaluation: REFUSED\n{error}", file=sys.stderr)
        return 1
    except (ValueError, OSError) as error:
        parser.error(str(error))

    report = {
        "schema_version": 1, "kind": KIND, "status": "RUNNING",
        "run_time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reproduction_command": "python analytics/evaluate_test.py",
        "model_fitted": False,
        "test_labels_read": False,
        "test_performance_evaluated": False,
        "repeat": repeat,
        "alert_policy": POLICY,
        "limitations": [
            "Evaluated once, after model selection was frozen on validation data.",
            "The model is trained on the training partition only; it is not refitted on training plus validation.",
            "Bootstrap intervals describe sampling variation within this test period, not drift into later periods.",
            "Test labels are the latest in the dataset and have had the least time to mature under the 120-day chargeback rule.",
            "Scores are uncalibrated model outputs and are compared by ranking, not as probabilities.",
            "Dataset fraud labels are not independently verified outcomes.",
        ],
        "implementation_sha256": {
            name: sha256_file(Path(__file__).with_name(name))
            for name in ("evaluate_test.py", "build_native_validation_queue.py", "dummy_baseline.py",
                         "split_data.py", "train_logistic.py", "train_expanded.py",
                         "train_history_ablation.py")},
        "runtime_files": runtime_files(),
        "environment": {"python": platform.python_version(),
                        **{package: version(package) for package in
                           ("numpy", "pandas", "xgboost", "scikit-learn")}},
    }

    def save():
        atomic_json(report, args.report)

    try:
        save()
        execute(args, report, save)
        report["status"] = "PASS"
    except (Exception, KeyboardInterrupt) as error:
        report["status"] = "FAIL"
        report["error"] = f"{type(error).__name__}: {error}"
    report["finished_time_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        save()
    except OSError as error:
        print(f"Could not save evaluation evidence: {error}", file=sys.stderr)
        return 1

    if report["status"] != "PASS":
        read = "were" if report["test_labels_read"] else "were not"
        print(f"Held-out test evaluation: FAIL\n{report['error']}\nTest labels {read} read.",
              file=sys.stderr)
        return 1

    test, val = report["test_metrics"], report["validation_metrics"]
    ci = report["test_bootstrap"]["intervals"]
    print("Held-out test evaluation: PASS")
    print(f"Test transactions: {report['partitions']['test']['rows']:,}; "
          f"labelled fraud rate {report['partitions']['test']['fraud_rate']:.4%}")
    print(f"Average precision  test {test['average_precision']:.4f} "
          f"[{ci['average_precision']['lower']:.4f}, {ci['average_precision']['upper']:.4f}]  "
          f"validation {val['average_precision']:.4f}")
    print(f"ROC-AUC            test {test['roc_auc']:.4f} "
          f"[{ci['roc_auc']['lower']:.4f}, {ci['roc_auc']['upper']:.4f}]  validation {val['roc_auc']:.4f}")
    budget = test["at_top_1_percent"]
    print(f"Top 1% budget      {budget['alert_count']:,} alerts, precision {budget['precision']:.2%} "
          f"[{ci['precision_at_budget']['lower']:.2%}, {ci['precision_at_budget']['upper']:.2%}], "
          f"recall {budget['recall']:.2%}")
    print(f"Constant-prior baseline AP {report['test_constant_prior_baseline']['metrics']['average_precision']:.4f}")
    print(f"Identity coverage  validation {report['identity_coverage']['validation']['coverage']:.2%}, "
          f"test {report['identity_coverage']['test']['coverage']:.2%}")
    print(f"Evidence: {args.report}\nThe test set has now been used. Do not change the model on the basis of this result.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
