"""Refit the selected expanded XGBoost configuration and verify a portable scoring bundle."""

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
import tempfile
import time

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from dummy_baseline import load_verified_labels, require
from expanded_features import CHUNK_ROWS, ExpandedPreprocessor, Partition, check_audit, load_partition
from split_data import ROOT, atomic_json, file_signature, sha256_file
from train_expanded import IMPLEMENTATIONS as EXPANDED_IMPLEMENTATIONS, POLICY, matrix_bytes
from train_history_ablation import check_expanded_reference, equivalent
from train_logistic import evaluate_scores
from train_xgboost import ROUNDS, fit_booster

sys.path.insert(0, str(ROOT / "src"))
from fraud_scoring import Scorer, RUNTIME_PACKAGES, bundle_version, digest

PACKAGES = ("numpy", "pandas", "scipy", "scikit-learn", "joblib", "threadpoolctl", "xgboost")
IMPLEMENTATIONS = ("export_scoring_model.py", "train_history_ablation.py", "build_history.py", *EXPANDED_IMPLEMENTATIONS)


def load_development_with_vocabulary(args):
    """Use the existing verified loader operations, retaining its fitted text vocabulary."""
    labels, provenance = load_verified_labels(args.data_dir, args.assignments, args.split_report)
    audit = json.loads(args.audit.read_text(encoding="utf-8"))
    schema = check_audit(audit, provenance, args.data_dir, len(labels["train"]))
    assignments = pd.read_csv(args.assignments, dtype="string")
    vocabulary = {column: {} for column in schema["categorical"]}
    partitions = []
    for name in ("train", "validation"):
        print(f"Loading {name} features and preserving training category vocabulary...", flush=True)
        ids = assignments.loc[assignments["split"].eq(name), "TransactionID"].to_numpy()
        partition = load_partition(args.data_dir, ids, schema, vocabulary, fitting=name == "train")
        require(len(partition.target) == len(labels[name]) and partition.target.sum() == labels[name].sum(),
                f"Development label counts changed: {name}.")
        partitions.append(partition)
    require(int(partitions[0].identity_present.sum()) == audit["training_identity_matches"], "Training identity count differs.")
    return *partitions, schema, provenance, vocabulary


def export_rules(preprocessor, vocabulary):
    """Compile the fitted one-hot encoder into explicit text-to-output lookup tables."""
    encoder, schema = preprocessor.encoder, preprocessor.schema
    require(encoder.drop is None, "Export supports the fitted no-drop encoding only.")
    offset = len(schema["numeric"]) + len(preprocessor.missing_columns) + 1
    start, categories = 0, {}
    seed = np.array([values[0] for values in encoder.categories_], dtype=np.int32)
    for j, column in enumerate(schema["categorical"]):
        observed, infrequent = encoder.categories_[j], encoder.infrequent_categories_[j]
        width = len(observed) - (len(infrequent) - 1 if infrequent is not None else 0)
        codes = sorted(set([0, -1, *vocabulary[column].values()]))
        mapping = {}
        for batch_start in range(0, len(codes), CHUNK_ROWS):
            batch_codes = codes[batch_start:batch_start + CHUNK_ROWS]
            probe = np.tile(seed, (len(batch_codes), 1))
            probe[:, j] = batch_codes
            block = encoder.transform(probe)[:, start:start + width].tocsr()
            require((np.diff(block.indptr) <= 1).all() and (block.data == 1).all(), "Unexpected one-hot representation.")
            for i, code in enumerate(batch_codes):
                mapping[code] = int(block.indices[block.indptr[i]]) if block.indptr[i + 1] > block.indptr[i] else -1
        categories[column] = {"offset": offset, "width": int(width), "missing": mapping[0], "unknown": mapping[-1],
                              "values": {value: mapping[code] for value, code in vocabulary[column].items()}}
        offset += width
        start += width
    require(offset == preprocessor.width, "Exported encoder width differs.")
    return {"schema_version": 1, "feature_set": "audited_expansion_v1", "source_columns": schema["source_columns"],
            "numeric_columns": schema["numeric"], "categorical_columns": schema["categorical"],
            "medians": preprocessor.medians.tolist(), "means": preprocessor.means.tolist(), "scales": preprocessor.scales.tolist(),
            "missing_numeric_indices": preprocessor.missing_columns.tolist(), "categories": categories,
            "encoded_feature_count": preprocessor.width}


def raw_validation_batches(data_dir, ids, schema):
    """Yield only selected validation facts, preserving source text and absent identity rows."""
    wanted, identity_rows = set(ids), {}
    identity_columns = schema["source_columns"]["identity"]
    for chunk in pd.read_csv(data_dir / "train_identity.csv", usecols=["TransactionID", *identity_columns],
                             dtype="string", chunksize=CHUNK_ROWS):
        frame = chunk.loc[chunk.TransactionID.isin(wanted)].astype(object)
        frame = frame.where(pd.notna(frame), None)
        for row in frame.to_dict("records"):
            identifier = row.pop("TransactionID")
            require(identifier not in identity_rows, "Duplicate validation identity ID.")
            identity_rows[identifier] = row
    tx_columns = schema["source_columns"]["transaction"]
    for chunk in pd.read_csv(data_dir / "train_transaction.csv", usecols=["TransactionID", *tx_columns],
                             dtype="string", chunksize=CHUNK_ROWS):
        frame = chunk.loc[chunk.TransactionID.isin(wanted)].astype(object)
        frame = frame.where(pd.notna(frame), None)
        batch = []
        for row in frame.to_dict("records"):
            identifier = row.pop("TransactionID")
            batch.append({"TransactionID": identifier, "transaction": row, "identity": identity_rows.get(identifier)})
        if batch:
            yield batch


def synthetic_request(schema):
    row = {column: None for column in schema["source_columns"]["transaction"]}
    if "TransactionAmt" in row:
        row["TransactionAmt"] = "10.00"
    return [{"TransactionID": "synthetic-example-001", "transaction": row, "identity": None}]


def write_bundle(stage, booster, rules, report):
    booster.save_model(stage / "model.ubj")
    atomic_json(rules, stage / "preprocessing.json")
    atomic_json(synthetic_request({"source_columns": rules["source_columns"]}), stage / "synthetic-request.json")
    files = {name: {"size_bytes": (stage / name).stat().st_size, "sha256": digest(stage / name)}
             for name in ("model.ubj", "preprocessing.json", "synthetic-request.json")}
    runtime_hash = digest(ROOT / "src/fraud_scoring.py")
    manifest = {"schema_version": 1, "kind": "expanded_xgboost_scoring_bundle", "status": "PASS",
                "created_time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "model_version": bundle_version(files, runtime_hash), "files": files,
                "runtime_sha256": runtime_hash, "runtime_environment": {name: version(name) for name in RUNTIME_PACKAGES},
                "boosting_rounds": ROUNDS, "fit_partition": "train", "feature_set": "audited_expansion_v1",
                "expanded_reference_sha256": report["reference"]["sha256"],
                "score_kind": "uncalibrated_model_probability", "alert_decision_included": False}
    atomic_json(manifest, stage / "manifest.json")
    return manifest


def verify_reloaded(stage, booster, preprocessor, validation, args):
    scorer = Scorer(stage)
    lookup = pd.Index(validation.ids)
    scores = np.full(len(lookup), np.nan, dtype=np.float32)
    seen = np.zeros(len(lookup), dtype=bool)
    max_difference = 0.0
    for records in raw_validation_batches(args.data_dir, validation.ids, preprocessor.schema):
        ids, actual = scorer.encode(records)
        positions = lookup.get_indexer(ids)
        require((positions >= 0).all() and not seen[positions].any(), "Duplicate or unknown validation ID while replaying.")
        subset = Partition(validation.ids[positions], validation.target[positions], validation.numeric[positions],
                           validation.categorical[positions], validation.identity_present[positions])
        expected = preprocessor.block(subset, 0, len(ids)).astype(np.float32).toarray()
        require(np.array_equal(actual, expected), "Exported raw-input preprocessing differs from fitted preprocessing.")
        before = booster.inplace_predict(np.ascontiguousarray(expected))
        after = np.asarray([row["fraud_score"] for row in scorer.score(records)], dtype=np.float32)
        max_difference = max(max_difference, float(np.max(np.abs(before - after))))
        require(np.array_equal(before, after), "Reloaded scores differ from in-memory scores.")
        scores[positions] = after
        seen[positions] = True
    require(seen.all() and np.isfinite(scores).all(), "Incomplete validation replay.")
    return scores, {"status": "PASS", "rows_checked": len(scores), "raw_input_encoding_equal": True,
                    "saved_and_reloaded_scores_exactly_equal": True, "maximum_absolute_score_difference": max_difference,
                    "scope": "All validation rows in this export refit; original experiment predictions were not saved."}


def run(args, report, stage):
    paths = [args.data_dir / "train_transaction.csv", args.data_dir / "train_identity.csv",
             args.assignments, args.split_report, args.audit, args.expanded_report,
             *[Path(__file__).with_name(name) for name in IMPLEMENTATIONS], ROOT / "src/fraud_scoring.py"]
    signatures = {path: file_signature(path) for path in paths}
    reference = json.loads(args.expanded_report.read_text(encoding="utf-8"))
    report["reference"] = {"filename": args.expanded_report.name, "sha256": sha256_file(args.expanded_report)}
    train, validation, schema, provenance, vocabulary = load_development_with_vocabulary(args)
    with threadpool_limits(limits=1):
        preprocessing = ExpandedPreprocessor().fit(train, schema)
        summary = preprocessing.summary(train, validation)
        check_expanded_reference(reference, provenance, schema, summary, train, validation, args.audit)
        rules = export_rules(preprocessing, vocabulary)
        print("Reference verified. Encoding training rows for the unchanged XGBoost configuration...", flush=True)
        encoded_train = preprocessing.transform(train)
    target = train.target
    del train, vocabulary
    gc.collect()
    report.update(provenance=provenance, preprocessing=summary, reference_compatibility="PASS",
                  training_rows=len(target), training_fraud_rows=int(target.sum()),
                  source_feature_count=len(schema["numeric"]) + len(schema["categorical"]),
                  encoded_feature_count=preprocessing.width, train_csr_bytes=matrix_bytes(encoded_train))
    print(f"Fitting selected XGBoost: {len(target):,} rows, {preprocessing.width:,} encoded features, {ROUNDS} fixed rounds...", flush=True)
    started = time.perf_counter()
    with threadpool_limits(limits=1):
        booster, parameters = fit_booster(encoded_train, target, progress=True)
    report["matrix_and_fit_seconds"] = time.perf_counter() - started
    report["parameters"] = parameters
    report["completed_rounds"] = booster.num_boosted_rounds()
    del encoded_train
    gc.collect()
    manifest = write_bundle(stage, booster, rules, report)
    print("Checking saved preprocessing and reloaded scores against every validation transaction...", flush=True)
    scores, verification = verify_reloaded(stage, booster, preprocessing, validation, args)
    metrics = evaluate_scores(validation.target, scores, validation.ids)
    require(equivalent(metrics, reference["validation"]["xgboost_expanded"]), "Refitted validation metrics differ from the selected reference.")
    require(all(file_signature(path) == signatures[path] for path in paths), "An input or implementation changed during export.")
    report.update(validation={"rows": len(scores), "fraud_rows": int(validation.target.sum()), "metrics": metrics},
                  round_trip=verification, reference_metrics_match="PASS",
                  bundle={"path": str(args.bundle), "model_version": manifest["model_version"], "files": manifest["files"],
                          "manifest_sha256": digest(stage / "manifest.json")})
    manifest["verification"] = {**verification, "reference_metrics_match": "PASS"}
    atomic_json(manifest, stage / "manifest.json")
    report["bundle"]["manifest_sha256"] = digest(stage / "manifest.json")
    # Validate final bytes and scoring in an isolated process without analytics on sys.path.
    completed = subprocess.run([sys.executable, str(ROOT / "src/fraud_scoring.py"), "--bundle", str(stage),
                                "--input", str(stage / "synthetic-request.json")], capture_output=True, text=True, timeout=60)
    require(completed.returncode == 0, f"Fresh-process scoring failed: {completed.stderr}")
    output = json.loads(completed.stdout)
    require(len(output) == 1 and output[0]["model_version"] == manifest["model_version"], "Fresh-process output mismatch.")
    report["fresh_process_synthetic_scoring"] = "PASS"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data/raw")
    parser.add_argument("--assignments", type=Path, default=ROOT / "data/processed/split_assignments.csv")
    parser.add_argument("--split-report", type=Path, default=ROOT / "evidence/data-split.json")
    parser.add_argument("--audit", type=Path, default=ROOT / "evidence/feature-audit.json")
    parser.add_argument("--expanded-report", type=Path, default=ROOT / "evidence/expanded-comparison.json")
    parser.add_argument("--bundle", type=Path, default=ROOT / "data/processed/scoring-model-v1")
    parser.add_argument("--report", type=Path, default=ROOT / "evidence/scoring-export.json")
    args = parser.parse_args()
    protected = [args.data_dir / "train_transaction.csv", args.data_dir / "train_identity.csv", args.assignments,
                 args.split_report, args.audit, args.expanded_report, ROOT / "src/fraud_scoring.py",
                 *[Path(__file__).with_name(name) for name in IMPLEMENTATIONS]]
    if args.bundle.exists() or args.bundle.is_symlink():
        parser.error("Bundle path already exists. Existing exports are immutable; choose a new --bundle path.")
    if args.report.suffix != ".json" or any(args.report.resolve() == p.resolve()
            or args.report.exists() and p.exists() and args.report.samefile(p) for p in protected):
        parser.error("Report must be a separate JSON file, not an input or implementation.")
    if args.bundle.resolve() == args.report.resolve() or args.bundle.resolve() in args.report.resolve().parents \
            or any(args.bundle.resolve() in p.resolve().parents for p in protected):
        parser.error("Bundle cannot contain an input or the report.")
    if args.report.exists():
        try:
            previous = json.loads(args.report.read_text(encoding="utf-8"))
            require(previous.get("kind") == "scoring_export", "Existing report belongs to a different stage.")
        except (ValueError, OSError) as error:
            parser.error(str(error))
    command = ([".\\.venv\\Scripts\\python.exe"] if sys.platform == "win32" else ["python"])
    command += ["analytics/export_scoring_model.py", *sys.argv[1:]]
    report = {"schema_version": 1, "kind": "scoring_export", "status": "RUNNING",
              "run_time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "reproduction_command": subprocess.list2cmdline(command) if sys.platform == "win32" else shlex.join(command),
              "environment": {"python": platform.python_version(), **{name: version(name) for name in PACKAGES}},
              "implementation_sha256": {name: sha256_file(Path(__file__).with_name(name)) for name in IMPLEMENTATIONS},
              "runtime_sha256": digest(ROOT / "src/fraud_scoring.py"), "evaluation_partition": "validation",
              "test_performance_evaluated": False, "fit_partition": "train", "alert_policy": POLICY,
              "selection": "Previously selected audited_expansion_v1 XGBoost; excludes the four added history aggregates.",
              "limitations": ["Refits the chosen configuration because original model bytes and predictions were not exported.",
                  "Reference aggregate agreement does not prove equality with every original experiment prediction.",
                  "Exact round-trip checks compare the export refit's in-memory and saved model on all validation rows.",
                  "Raw test bytes are hashed/read for integrity; test rows do not fit transformations or enter performance metrics.",
                  "Score is an uncalibrated model probability; this interface makes no automatic fraud or review decision.",
                  "Offline top-1% ranking is not an online per-request threshold or measured staffing capacity.",
                  "All selected masked source fields are required as keys; real-time availability is not established.",
                  "Bundle hashes detect byte changes relative to the manifest, not authenticity of an untrusted bundle.",
                  "Training storage and synthetic smoke scoring do not measure production memory, latency or cloud readiness."]}
    started = time.perf_counter()
    try:
        atomic_json(report, args.report)
        args.bundle.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="scoring-export-", dir=args.bundle.parent) as temporary:
            stage = Path(temporary) / "bundle"
            stage.mkdir()
            run(args, report, stage)
            require(not args.bundle.exists(), "Bundle destination appeared during export.")
            stage.rename(args.bundle)
        report["status"] = "PASS"
    except (Exception, KeyboardInterrupt) as error:
        report["status"] = "FAIL"
        report["error"] = f"{type(error).__name__}: {error}"
    report["elapsed_seconds"] = time.perf_counter() - started
    report["finished_time_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        atomic_json(report, args.report)
    except OSError as error:
        print(f"Could not save export evidence: {error}", file=sys.stderr)
        return 1
    if report["status"] != "PASS":
        print(f"Scoring export: FAIL\n{report['error']}\nEvidence: {args.report}", file=sys.stderr)
        return 1
    print(f"Scoring export: PASS\nEncoded features: {report['encoded_feature_count']:,}")
    print(f"Validation AP: {report['validation']['metrics']['average_precision']:.6f}; selected reference matches.")
    print(f"Reload equality: PASS ({report['round_trip']['rows_checked']:,} validation rows)")
    print(f"Fresh-process synthetic scoring: PASS\nTest performance: not evaluated\nBundle: {args.bundle}\nEvidence: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
