"""Export the selected saved native model after full raw-record verification."""

import argparse
from datetime import datetime, timezone
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits
import xgboost as xgb

from dummy_baseline import require
from expanded_features import ExpandedPreprocessor, Partition
from split_data import ROOT, atomic_json, file_signature, sha256_file
from train_categorical_search import (
    KIND as SEARCH_KIND, ORDER, ROUNDS, CAT_PARAMETERS,
    IMPLEMENTATIONS as SEARCH_IMPLEMENTATIONS,
    NativeEncoding, load_development, check_v2, within,
)
from train_expanded import POLICY
from train_history_ablation import check_expanded_reference, equivalent
from train_logistic import evaluate_scores
from train_model_search import PACKAGES, best_by_ap, file_record

sys.path.insert(0, str(ROOT / "src"))
import fraud_scoring as shared
import fraud_scoring_native as native

KIND = "native_scoring_export"


def compile_rules(research):
    encoding = NativeEncoding.from_rules(research)
    schema = research["schema"]
    vocabulary = research["training_vocabulary"]
    require(
        set(vocabulary) == set(schema["categorical"]),
        "Training vocabulary differs from the schema.",
    )
    categories = {}
    for index, column in enumerate(schema["categorical"]):
        words = vocabulary[column]
        require(
            all(isinstance(word, str) and word and word == word.strip()
                for word in words)
            and all(type(code) is int for code in words.values())
            and words == {
                word: position + 1
                for position, word in enumerate(sorted(words))
            },
            f"Invalid canonical training vocabulary: {column}.",
        )
        mapping = research["category_maps"][index]
        require(
            len(mapping) == len(words) + 1,
            f"Vocabulary and category map differ: {column}.",
        )
        values = {word: mapping[code] for word, code in words.items()}
        require(
            all(type(value) is int for value in values.values()),
            f"Observed category has no fitted mapping: {column}.",
        )
        observed = [value for value in mapping if value is not None]
        categories[column] = {
            "column_index": encoding.prefix_width + index,
            "category_count": max(observed) + 1,
            "values": values,
            "missing": mapping[0],
            "unknown": None,
        }

    return {
        "schema_version": 1,
        "feature_set": "audited_expansion_v1",
        "encoding": "native_categorical_v1",
        "category_mode": research["mode"],
        "source_columns": schema["source_columns"],
        "numeric_columns": schema["numeric"],
        "categorical_columns": schema["categorical"],
        "medians": research["medians"],
        "means": research["means"],
        "scales": research["scales"],
        "missing_numeric_indices": research["missing_columns"],
        "categories": categories,
        "encoded_feature_count": encoding.width,
        "feature_types": encoding.feature_types,
        "numeric_transform": (
            "sign(x)*log1p(abs(x)); float64 calculation, float32 storage, "
            "then float64 imputation/scaling and float32 output"
        ),
    }


def create_manifest(directory, rounds, selection):
    files = {
        name: file_record(directory / name)
        for name in ("model.ubj", "preprocessing.json", "synthetic-request.json")
    }
    implementations = native.runtime_files()
    fingerprint = native.runtime_hash(implementations)
    manifest = {
        "schema_version": 1,
        "kind": native.KIND,
        "status": "PASS",
        "created_time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "files": files,
        "runtime_files": implementations,
        "runtime_sha256": fingerprint,
        "runtime_environment": {
            package: version(package) for package in shared.RUNTIME_PACKAGES
        },
        "model_version": shared.bundle_version(files, fingerprint),
        "boosting_rounds": rounds,
        "fit_partition": "train",
        "feature_set": "audited_expansion_v1",
        "score_kind": "uncalibrated_model_probability",
        "alert_decision_included": False,
        "selection": selection,
    }
    atomic_json(manifest, directory / "manifest.json")
    return manifest

def verify_validation(data_dir, validation, schema, encoding,
                      scorer, research_model, expected_scores):
    ids = np.asarray(validation.ids, dtype=object)
    lookup = pd.Index(ids)
    require(lookup.is_unique, "Duplicate validation IDs.")
    expected_scores = np.asarray(expected_scores, dtype=np.float64)
    require(
        expected_scores.shape == (len(ids),)
        and np.isfinite(expected_scores).all()
        and ((expected_scores >= 0) & (expected_scores <= 1)).all(),
        "Invalid saved validation predictions.",
    )
    seen = np.zeros(len(ids), dtype=bool)
    actual = np.empty(len(ids), dtype=np.float32)
    wanted = set(ids)
    identity_rows = {}
    identity_columns = schema["source_columns"]["identity"]

    with pd.read_csv(
        data_dir / "train_identity.csv",
        usecols=["TransactionID", *identity_columns],
        dtype="string", chunksize=4096,
    ) as chunks:
        for chunk in chunks:
            frame = chunk.loc[chunk["TransactionID"].isin(wanted)].astype(object)
            frame = frame.where(pd.notna(frame), None)
            for row in frame.to_dict("records"):
                identifier = row.pop("TransactionID")
                require(
                    identifier not in identity_rows,
                    "Duplicate validation identity ID.",
                )
                identity_rows[identifier] = row

    transaction_columns = schema["source_columns"]["transaction"]
    with pd.read_csv(
        data_dir / "train_transaction.csv",
        usecols=["TransactionID", *transaction_columns],
        dtype="string", chunksize=4096,
    ) as chunks:
        for chunk in chunks:
            frame = chunk.loc[chunk["TransactionID"].isin(wanted)].astype(object)
            frame = frame.where(pd.notna(frame), None)
            records = []
            for row in frame.to_dict("records"):
                identifier = row.pop("TransactionID")
                records.append({
                    "TransactionID": identifier,
                    "transaction": row,
                    "identity": identity_rows.get(identifier),
                })
            if not records:
                continue

            batch_ids, encoded = scorer.encode(records)
            positions = lookup.get_indexer(batch_ids)
            require(
                (positions >= 0).all()
                and len(np.unique(positions)) == len(positions)
                and not seen[positions].any(),
                "Unexpected or repeated validation IDs.",
            )
            part = Partition(
                ids[positions], validation.target[positions],
                validation.numeric[positions], validation.categorical[positions],
                validation.identity_present[positions],
            )
            original_encoding = encoding.block(part, 0, len(positions))
            require(
                np.array_equal(encoded, original_encoding, equal_nan=True),
                "Raw-record encoding differs from research preprocessing.",
            )
            matrix = xgb.DMatrix(
                original_encoding, feature_types=encoding.feature_types,
                enable_categorical=True, missing=np.nan, nthread=1,
            )
            before = research_model.predict(matrix)
            after = np.asarray(
                [result["fraud_score"] for result in scorer.score(records)],
                dtype=np.float32,
            )
            require(
                np.array_equal(before, after)
                and np.array_equal(
                    after.astype(np.float64), expected_scores[positions]
                ),
                "Scores differ from the saved research model or predictions.",
            )
            actual[positions] = after
            seen[positions] = True

    require(seen.all(), "Not every validation row was checked.")
    return {
        "status": "PASS",
        "rows_checked": len(ids),
        "raw_input_encoding_equal": True,
        "saved_and_reloaded_scores_exactly_equal": True,
        "saved_search_predictions_exactly_equal": True,
        "maximum_absolute_score_difference": 0.0,
    }, evaluate_scores(validation.target, actual, ids)

def execute(args, report, stage):
    research_files = [
        "manifest.json", "native_pooled.ubj", "native_unpooled.ubj",
        "native_pooled-preprocessing.json",
        "native_unpooled-preprocessing.json", "validation_predictions.csv",
    ]
    inputs = [
        args.data_dir / "train_transaction.csv",
        args.data_dir / "train_identity.csv",
        args.assignments, args.split_report, args.audit,
        args.expanded_report, args.promotion_report, args.search_report,
        args.categorical_report,
        *[args.categorical_dir / name for name in research_files],
        *[args.bundle / name for name in (
            "manifest.json", "model.ubj",
            "preprocessing.json", "synthetic-request.json",
        )],
        Path(__file__),
        *[Path(__file__).with_name(name) for name in SEARCH_IMPLEMENTATIONS],
        ROOT / "src/fraud_scoring.py",
        ROOT / "src/fraud_scoring_native.py",
    ]
    signatures = {path: file_signature(path) for path in inputs}
    comparison = shared.read_json(args.categorical_report)
    require(
        comparison.get("schema_version") == 1
        and comparison.get("kind") == SEARCH_KIND
        and comparison.get("status") == "PASS"
        and comparison.get("fit_partition") == "train"
        and comparison.get("evaluation_partition") == "validation"
        and comparison.get("test_performance_evaluated") is False
        and comparison.get("alert_policy") == POLICY
        and comparison.get("candidate_order") == list(ORDER)
        and comparison.get("categorical_parameters") == CAT_PARAMETERS
        and comparison.get("primary_metric") == "validation average precision",
        "A compatible successful categorical experiment is required.",
    )
    winner = best_by_ap(comparison["results"], ORDER)
    require(
        winner == comparison["best_candidate_by_validation_ap"]
        and winner in ORDER[1:],
        "The recorded winner is inconsistent or is not a native candidate.",
    )
    for name in SEARCH_IMPLEMENTATIONS:
        require(
            comparison["implementation_sha256"][name]
            == sha256_file(Path(__file__).with_name(name)),
            f"Categorical implementation changed: {name}.",
        )
    for package in PACKAGES:
        require(
            comparison["environment"][package] == version(package),
            f"Numerical environment changed: {package}.",
        )

    manifest_path = args.categorical_dir / "manifest.json"
    require(
        sha256_file(manifest_path) == comparison["output"]["manifest_sha256"],
        "Research manifest changed.",
    )
    research_manifest = shared.read_json(manifest_path)
    require(
        research_manifest.get("kind") == SEARCH_KIND
        and research_manifest.get("status") == "PASS"
        and research_manifest["files"] == comparison["output"]["files"]
        and research_manifest["best_candidate_by_validation_ap"] == winner,
        "Research manifest differs from its report.",
    )
    expected_names = set(research_files) - {"manifest.json"}
    require(set(research_manifest["files"]) == expected_names,
            "Unexpected research artifacts.")
    for name, fingerprint in research_manifest["files"].items():
        path = args.categorical_dir / name
        require(
            path.is_file() and not path.is_symlink()
            and file_record(path) == fingerprint,
            f"Research artifact changed: {name}.",
        )

    print("Verifying data and training-fitted preprocessing...", flush=True)
    train, validation, schema, vocabulary, provenance = load_development(args)
    with threadpool_limits(limits=1):
        preprocessing = ExpandedPreprocessor().fit(train, schema)
        summary = preprocessing.summary(train, validation)

    check_expanded_reference(
        shared.read_json(args.expanded_report), provenance, schema, summary,
        train, validation, args.audit,
    )
    old_scorer, base_parameters = check_v2(
        args, shared.read_json(args.promotion_report),
        shared.read_json(args.search_report),
        provenance, summary, train, validation,
    )
    require(
        comparison["provenance"] == provenance
        and equivalent(comparison["preprocessing_reference"], summary)
        and comparison["training_rows"] == len(train.ids)
        and comparison["validation_rows"] == len(validation.ids)
        and comparison["validation_fraud_rows"] == int(validation.target.sum()),
        "Categorical preprocessing or population differs.",
    )
    references = comparison["references"]
    for key, path in (
        ("promotion_report_sha256", args.promotion_report),
        ("search_report_sha256", args.search_report),
        ("expanded_report_sha256", args.expanded_report),
        ("audit_sha256", args.audit),
        ("model_manifest_sha256", args.bundle / "manifest.json"),
    ):
        require(references[key] == sha256_file(path),
                f"Categorical reference changed: {key}.")
    require(
        references["model_version"] == old_scorer.manifest["model_version"],
        "Reference model version changed.",
    )
    del old_scorer

    research_rules = shared.read_json(
        args.categorical_dir / f"{winner}-preprocessing.json"
    )
    mode = winner.removeprefix("native_")
    refitted_encoding = NativeEncoding.fit(preprocessing, train, mode)
    require(
        all(research_rules.get(key) == value
            for key, value in refitted_encoding.rules.items())
        and research_rules["training_vocabulary"] == vocabulary,
        "Saved categorical preprocessing differs from training-fitted rules.",
    )
    selected = comparison["results"][winner]
    require(
        selected["parameters"] == {**base_parameters, **CAT_PARAMETERS}
        and selected["completed_rounds"] == ROUNDS
        and selected["early_stopping"] is False
        and selected["encoded_feature_count"] == refitted_encoding.width
        and selected["reload_prediction_equality"] == "PASS"
        and selected["reload_rows_checked"] == len(validation.ids),
        "Selected model settings or prior reload verification differ.",
    )

    shutil.copyfile(
        args.categorical_dir / f"{winner}.ubj", stage / "model.ubj"
    )
    atomic_json(compile_rules(research_rules), stage / "preprocessing.json")
    shutil.copyfile(
        args.bundle / "synthetic-request.json", stage / "synthetic-request.json"
    )
    manifest = create_manifest(stage, ROUNDS, {
        "candidate": winner,
        "categorical_report_sha256": sha256_file(args.categorical_report),
        "research_model_sha256": sha256_file(
            args.categorical_dir / f"{winner}.ubj"
        ),
    })
    scorer = native.Scorer(stage)
    research_model = xgb.Booster(params={"nthread": 1, "device": "cpu"})
    research_model.load_model(args.categorical_dir / f"{winner}.ubj")
    research_model.set_param({"nthread": 1, "device": "cpu"})

    saved = pd.read_csv(
        args.categorical_dir / "validation_predictions.csv",
        usecols=["TransactionID", winner],
        dtype={"TransactionID": "string"},
        float_precision="round_trip",
    )
    require(
        saved["TransactionID"].is_unique
        and len(saved) == len(validation.ids)
        and set(saved["TransactionID"]) == set(validation.ids),
        "Saved prediction population differs.",
    )
    expected = saved.set_index("TransactionID").loc[
        validation.ids, winner
    ].to_numpy(dtype=np.float64)

    print(
        f"Checking raw records and saved scores for "
        f"{len(validation.ids):,} validation transactions...",
        flush=True,
    )
    verification, metrics = verify_validation(
        args.data_dir, validation, schema, refitted_encoding,
        scorer, research_model, expected,
    )
    require(equivalent(metrics, selected["metrics"]),
            "Exported metrics differ from the selected candidate.")

    # Run copied runtime files outside the repository, with no analytics path.
    with tempfile.TemporaryDirectory(prefix="native-runtime-check-") as temporary:
        isolated = Path(temporary)
        for name in native.runtime_files():
            shutil.copyfile(ROOT / "src" / name, isolated / name)
        environment = dict(os.environ)
        environment["PYTHONPATH"] = ""
        result = subprocess.run(
            [
                sys.executable, str(isolated / "fraud_scoring_native.py"),
                "--bundle", str(stage.resolve()),
                "--input", str((stage / "synthetic-request.json").resolve()),
            ],
            cwd=isolated, env=environment,
            capture_output=True, text=True, timeout=60,
        )
        require(result.returncode == 0,
                f"Standalone scoring failed: {result.stderr}")
        output = json.loads(result.stdout)
        require(
            isinstance(output, list) and len(output) == 1
            and output[0]["model_version"] == manifest["model_version"],
            "Unexpected standalone scoring result.",
        )

    require(
        all(file_signature(path) == signatures[path] for path in inputs),
        "An input or implementation changed during export.",
    )
    manifest["verification"] = verification
    manifest["standalone_synthetic_scoring"] = "PASS"
    atomic_json(manifest, stage / "manifest.json")
    report.update(
        selected_candidate=winner,
        provenance=provenance,
        training_rows=len(train.ids),
        source_feature_count=len(schema["numeric"]) + len(schema["categorical"]),
        encoded_feature_count=refitted_encoding.width,
        completed_rounds=ROUNDS,
        reference={
            "filename": args.categorical_report.name,
            "sha256": sha256_file(args.categorical_report),
        },
        reference_compatibility="PASS",
        reference_metrics_match="PASS",
        round_trip=verification,
        fresh_process_synthetic_scoring="PASS",
        validation={
            "rows": len(validation.ids),
            "fraud_rows": int(validation.target.sum()),
            "metrics": metrics,
        },
        bundle={
            "path": str(args.output),
            "model_version": manifest["model_version"],
            "files": manifest["files"],
            "manifest_sha256": sha256_file(stage / "manifest.json"),
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    defaults = {
        "data-dir": ROOT / "data/raw",
        "assignments": ROOT / "data/processed/split_assignments.csv",
        "split-report": ROOT / "evidence/data-split.json",
        "audit": ROOT / "evidence/feature-audit.json",
        "expanded-report": ROOT / "evidence/expanded-comparison.json",
        "promotion-report": ROOT / "evidence/scoring-promotion.json",
        "search-report": ROOT / "evidence/model-search.json",
        "bundle": ROOT / "src/models/scoring-model-v2",
        "categorical-dir": ROOT / "data/processed/categorical-search-v1",
        "categorical-report": ROOT / "evidence/categorical-search.json",
        "output": ROOT / "src/models/scoring-model-v3",
        "report": ROOT / "evidence/native-scoring-export.json",
    }
    for name, default in defaults.items():
        parser.add_argument(f"--{name}", type=Path, default=default)
    args = parser.parse_args()
    protected = [
        args.assignments, args.split_report, args.audit,
        args.expanded_report, args.promotion_report, args.search_report,
        args.categorical_report,
    ]
    directories = (args.data_dir, args.bundle, args.categorical_dir)
    if args.output.exists() or args.output.is_symlink():
        parser.error("Output exists; choose a new --output directory.")
    if args.report.suffix != ".json" or args.report.is_symlink():
        parser.error("Report must be a regular JSON path.")
    if (
        within(args.report, args.output)
        or any(within(args.report, directory)
               or within(args.output, directory)
               or within(directory, args.output) for directory in directories)
        or any(within(path, args.output)
               or args.report.resolve() == path.resolve()
               or args.report.exists() and path.exists()
               and args.report.samefile(path) for path in protected)
    ):
        parser.error("Outputs must be separate from protected inputs.")
    if args.report.exists():
        try:
            require(shared.read_json(args.report).get("kind") == KIND,
                    "Existing report belongs to another stage.")
        except (ValueError, OSError) as error:
            parser.error(str(error))

    report = {
        "schema_version": 1,
        "kind": KIND,
        "status": "RUNNING",
        "run_time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reproduction_command": (
            ".\\.venv\\Scripts\\python.exe analytics/export_native_scoring.py"
        ),
        "arguments": {key: str(value) for key, value in vars(args).items()},
        "python": platform.python_version(),
        "model_fitted": False,
        "preprocessing_refitted_for_verification": True,
        "fit_partition": "train",
        "evaluation_partition": "validation",
        "test_performance_evaluated": False,
        "alert_policy": POLICY,
        "implementation_sha256": sha256_file(Path(__file__)),
        "runtime_files": native.runtime_files(),
        "limitations": [
            "Reuses the saved selected model; no classifier is retrained.",
            "Preprocessing is refitted on training rows only to verify saved rules.",
            "The validation period selected the model; this is not held-out confirmation.",
            "Exact prediction parity applies to the saved categorical experiment.",
            "Scores remain uncalibrated and contain no operational alert decision.",
            "Standalone verification retains installed runtime dependencies.",
            "This step does not implement a cloud endpoint or a V3 review queue.",
        ],
    }
    started = time.perf_counter()
    try:
        atomic_json(report, args.report)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix="native-export-", dir=args.output.parent
        ) as temporary:
            stage = Path(temporary) / "bundle"
            stage.mkdir()
            execute(args, report, stage)
            require(not args.output.exists(), "Output appeared during export.")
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
        print(f"Could not save evidence: {error}", file=sys.stderr)
        return 1
    if report["status"] != "PASS":
        print(f"Native scoring export: FAIL\n{report['error']}", file=sys.stderr)
        return 1

    print("Native scoring export: PASS")
    print(f"Candidate: {report['selected_candidate']}")
    print(f"Validation rows verified: {report['validation']['rows']:,}")
    print(f"Validation AP: {report['validation']['metrics']['average_precision']:.6f}")
    print("Raw encoding and saved prediction equality: PASS")
    print("Standalone scoring: PASS; no model fitted; test not evaluated.")
    print(f"Bundle: {args.output}")
    print(f"Evidence: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())