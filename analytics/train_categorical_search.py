"""Compare verified V2 with pooled and unpooled native categorical XGBoost."""

import argparse
from datetime import datetime, timezone
import gc
from importlib.metadata import version
from pathlib import Path
import platform
import sys
import tempfile
import time

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits
import xgboost as xgb

import train_expanded as expanded
from train_logistic import evaluate_scores
from dummy_baseline import load_verified_labels, require
from expanded_features import (
    CHUNK_ROWS, ExpandedPreprocessor, check_audit, load_partition,
)
from split_data import ROOT, atomic_json, file_signature, sha256_file
from train_history_ablation import check_expanded_reference, equivalent
from train_model_search import (
    IMPLEMENTATIONS as SEARCH_IMPLEMENTATIONS,
    PACKAGES, best_by_ap, file_record,
)
from train_xgboost import PARAMETERS

sys.path.insert(0, str(ROOT / "src"))
from fraud_scoring import Scorer, read_json

KIND = "categorical_representation_search"
ORDER = ("current_v2", "native_pooled", "native_unpooled")
ROUNDS = 600
CAT_PARAMETERS = {"max_cat_to_onehot": 1, "max_cat_threshold": 64}
IMPLEMENTATIONS = tuple(dict.fromkeys((
    "train_categorical_search.py",
    *SEARCH_IMPLEMENTATIONS,
)))


class NativeEncoding:
    """Frozen numeric rules and explicit training-code-to-category mappings."""

    @classmethod
    def fit(cls, preprocessing, train, mode):
        require(mode in ("pooled", "unpooled"), "Unknown category mode.")
        encoder = preprocessing.encoder
        require(
            np.issubdtype(train.categorical.dtype, np.integer)
            and (train.categorical >= 0).all(),
            "Training category codes must be nonnegative integers.",
        )

        mappings = []
        offset = 0
        probe_base = np.array(
            [values[0] for values in encoder.categories_], dtype=np.int32
        )

        for index, known in enumerate(encoder.categories_):
            known = np.asarray(known, dtype=np.int32)
            require(
                np.array_equal(known, np.unique(train.categorical[:, index])),
                "Encoder categories differ from the training population.",
            )
            infrequent = encoder.infrequent_categories_[index]
            width = len(known)
            if infrequent is not None:
                width -= len(infrequent) - 1

            if mode == "pooled":
                # Obtain the actual fitted pooling, including ties at the cap.
                probes = np.tile(probe_base, (len(known), 1))
                probes[:, index] = known
                encoded = encoder.transform(probes)
                group = encoded[:, offset:offset + width].tocsr()
                require(
                    np.all(np.diff(group.indptr) == 1),
                    "Each known category must map to exactly one fitted group.",
                )
                mapped = group.indices.copy()
            else:
                mapped = np.arange(len(known), dtype=np.int32)

            lookup = [None] * (int(known.max()) + 1)
            for source, target in zip(known, mapped):
                lookup[int(source)] = int(target)
            mappings.append(lookup)
            offset += width

        rules = {
            "schema_version": 1,
            "mode": mode,
            "schema": preprocessing.schema,
            "medians": preprocessing.medians.tolist(),
            "means": preprocessing.means.tolist(),
            "scales": preprocessing.scales.tolist(),
            "missing_columns": preprocessing.missing_columns.tolist(),
            "category_maps": mappings,
            "unseen_policy": "NaN; never introduce validation categories.",
            "missing_policy": (
                "Source code 0 is a category if observed during training; "
                "otherwise NaN."
            ),
        }
        return cls.from_rules(rules)

    @classmethod
    def from_rules(cls, rules):
        require(
            rules.get("schema_version") == 1
            and rules.get("mode") in ("pooled", "unpooled"),
            "Invalid native encoding schema.",
        )
        obj = cls()
        obj.rules = rules
        obj.schema = rules["schema"]
        obj.medians = np.asarray(rules["medians"], dtype=np.float64)
        obj.means = np.asarray(rules["means"], dtype=np.float64)
        obj.scales = np.asarray(rules["scales"], dtype=np.float64)
        numeric_count = len(obj.schema["numeric"])
        for values in (obj.medians, obj.means, obj.scales):
            require(
                values.shape == (numeric_count,) and np.isfinite(values).all(),
                "Invalid numeric preprocessing statistics.",
            )
        require((obj.scales > 0).all(), "Scales must be positive.")

        missing = rules["missing_columns"]
        require(
            all(type(value) is int for value in missing)
            and missing == sorted(set(missing))
            and all(0 <= value < numeric_count for value in missing),
            "Invalid missing-indicator indices.",
        )
        obj.missing_columns = np.asarray(missing, dtype=np.int32)

        require(
            len(rules["category_maps"]) == len(obj.schema["categorical"]),
            "Category mapping count differs from the schema.",
        )
        obj.maps = []
        for mapping in rules["category_maps"]:
            require(isinstance(mapping, list) and mapping, "Empty category map.")
            observed = [value for value in mapping if value is not None]
            require(
                observed
                and all(type(value) is int and 0 <= value < 2**24
                        for value in observed),
                "Invalid or inexact category code.",
            )
            require(
                sorted(set(observed)) == list(range(max(observed) + 1)),
                "Native categories must be contiguous from zero.",
            )
            obj.maps.append(np.array(
                [np.nan if value is None else value for value in mapping],
                dtype=np.float32,
            ))

        obj.prefix_width = numeric_count + len(missing) + 1
        obj.width = obj.prefix_width + len(obj.maps)
        obj.feature_types = (
            ["q"] * obj.prefix_width + ["c"] * len(obj.maps)
        )
        return obj

    def block(self, partition, start, stop):
        numeric = partition.numeric[start:stop].astype(np.float64)
        require(
            numeric.shape[1] == len(self.medians)
            and not np.isinf(numeric).any(),
            "Invalid numeric input shape or value.",
        )
        missing = np.isnan(numeric)
        numeric = (
            np.where(missing, self.medians, numeric) - self.means
        ) / self.scales

        result = np.empty((stop - start, self.width), dtype=np.float32)
        count = len(self.medians)
        result[:, :count] = numeric
        right = count + len(self.missing_columns)
        result[:, count:right] = missing[:, self.missing_columns]
        result[:, right] = partition.identity_present[start:stop]

        codes = partition.categorical[start:stop]
        require(
            codes.shape == (stop - start, len(self.maps))
            and np.issubdtype(codes.dtype, np.integer),
            "Invalid categorical input shape or dtype.",
        )
        for index, mapping in enumerate(self.maps):
            values = codes[:, index]
            require(
                ((values >= -1) & (values < len(mapping))).all(),
                "Category code is outside the frozen training vocabulary.",
            )
            column = np.full(len(values), np.nan, dtype=np.float32)
            known = values >= 0
            column[known] = mapping[values[known]]
            result[:, self.prefix_width + index] = column

        require(
            np.isfinite(result[:, :self.prefix_width]).all()
            and not np.isinf(result).any(),
            "Nonfinite transformed numeric value.",
        )
        return result


class NativeIterator(xgb.DataIter):
    def __init__(self, partition, encoding, batch_rows=CHUNK_ROWS):
        require(batch_rows > 0, "Batch size must be positive.")
        self.partition = partition
        self.encoding = encoding
        self.batch_rows = batch_rows
        self.position = 0
        self.current = None
        super().__init__(release_data=True)

    def reset(self):
        self.position = 0
        self.current = None

    def next(self, input_data):
        if self.position >= len(self.partition.ids):
            return False
        start = self.position
        stop = min(start + self.batch_rows, len(self.partition.ids))
        self.current = self.encoding.block(self.partition, start, stop)
        input_data(
            data=self.current,
            label=self.partition.target[start:stop],
            feature_types=self.encoding.feature_types,
        )
        self.position = stop
        return True


def native_predict(booster, partition, encoding, batch_rows=CHUNK_ROWS):
    require(batch_rows > 0, "Batch size must be positive.")
    scores = np.empty(len(partition.ids), dtype=np.float32)
    for start in range(0, len(scores), batch_rows):
        stop = min(start + batch_rows, len(scores))
        matrix = xgb.DMatrix(
            encoding.block(partition, start, stop),
            feature_types=encoding.feature_types,
            enable_categorical=True,
            missing=np.nan,
            nthread=1,
        )
        scores[start:stop] = booster.predict(matrix)
    require(
        np.isfinite(scores).all() and ((scores >= 0) & (scores <= 1)).all(),
        "Invalid predicted probabilities.",
    )
    return scores


def fit_candidate(train, validation, encoding, parameters, rounds, destination):
    started = time.perf_counter()
    matrix = xgb.QuantileDMatrix(
        NativeIterator(train, encoding),
        max_bin=parameters["max_bin"],
        enable_categorical=True,
        missing=np.nan,
        nthread=1,
    )
    require(
        matrix.num_row() == len(train.ids)
        and matrix.num_col() == encoding.width
        and matrix.num_nonmissing() == len(train.ids) * encoding.width,
        "Training matrix lost observed zeros or contains unexpected missing data.",
    )
    matrix_seconds = time.perf_counter() - started

    started = time.perf_counter()
    with threadpool_limits(limits=1):
        booster = xgb.train(
            parameters, matrix, num_boost_round=rounds,
            evals=[(matrix, "train")], verbose_eval=100,
        )
    fit_seconds = time.perf_counter() - started
    require(booster.num_boosted_rounds() == rounds, "Incomplete training.")
    del matrix
    gc.collect()

    started = time.perf_counter()
    scores = native_predict(booster, validation, encoding)
    prediction_seconds = time.perf_counter() - started
    booster.save_model(destination)

    reloaded = xgb.Booster(params={"nthread": 1, "device": "cpu"})
    reloaded.load_model(destination)
    restored_encoding = NativeEncoding.from_rules(encoding.rules)
    replay = native_predict(reloaded, validation, restored_encoding)
    require(
        np.array_equal(scores, replay),
        "Saved-model predictions differ after reload.",
    )
    return scores, {
        "matrix_construction_seconds": matrix_seconds,
        "fit_seconds": fit_seconds,
        "validation_encoding_and_prediction_seconds": prediction_seconds,
        "reload_prediction_equality": "PASS",
        "reload_rows_checked": len(validation.ids),
        "completed_rounds": rounds,
        "parameters": parameters,
        "early_stopping": False,
        "encoded_feature_count": encoding.width,
    }


def load_development(args):
    labels, provenance = load_verified_labels(
        args.data_dir, args.assignments, args.split_report
    )
    audit = read_json(args.audit)
    schema = check_audit(
        audit, provenance, args.data_dir, len(labels["train"])
    )
    assignments = pd.read_csv(args.assignments, dtype="string")
    vocabulary = {column: {} for column in schema["categorical"]}
    partitions = []
    for name in ("train", "validation"):
        ids = assignments.loc[
            assignments["split"].eq(name), "TransactionID"
        ].to_numpy()
        print(f"Loading {name} features...", flush=True)
        part = load_partition(
            args.data_dir, ids, schema, vocabulary, fitting=name == "train"
        )
        require(
            len(part.target) == len(labels[name])
            and int(part.target.sum()) == int(labels[name].sum()),
            f"Label population differs: {name}.",
        )
        partitions.append(part)
    require(
        int(partitions[0].identity_present.sum())
        == audit["training_identity_matches"],
        "Training identity coverage differs from the audit.",
    )
    return *partitions, schema, vocabulary, provenance


def check_v2(args, promotion, search, provenance, summary, train, validation):
    require(
        promotion.get("schema_version") == 1
        and promotion.get("kind") == "scoring_export"
        and promotion.get("operation") == "promote_saved_xgboost"
        and promotion.get("status") == "PASS"
        and promotion.get("fit_partition") == "train"
        and promotion.get("evaluation_partition") == "validation"
        and promotion.get("test_performance_evaluated") is False,
        "A successful validation-only V2 promotion is required.",
    )
    require(
        search.get("kind") == "bounded_model_search"
        and search.get("status") == "PASS"
        and search.get("test_performance_evaluated") is False,
        "A successful model-search reference is required.",
    )
    candidate = "xgboost_depth6_round600"
    expected = {
        **PARAMETERS, "max_depth": 6,
        "base_score": float(train.target.mean()),
    }
    require(
        promotion["selected_candidate"] == candidate
        and search["best_candidate_by_validation_ap"] == candidate
        and promotion["parameters"] == expected
        and promotion["completed_rounds"] == ROUNDS
        and search["results"][candidate]["parameters"] == expected
        and search["results"][candidate]["completed_rounds"] == ROUNDS,
        "This experiment requires the verified depth-6, 600-round V2.",
    )
    require(
        promotion["provenance"] == provenance == search["provenance"]
        and promotion["reference"]["sha256"] == sha256_file(args.search_report)
        and promotion["alert_policy"] == search["alert_policy"] == expanded.POLICY
        and promotion["reference_compatibility"] == "PASS"
        and promotion["reference_metrics_match"] == "PASS",
        "Reference provenance or alert policy differs.",
    )
    require(
        equivalent(summary, promotion["preprocessing"])
        and equivalent(summary, search["preprocessing"])
        and promotion["training_rows"] == len(train.ids)
        and promotion["validation"]["rows"] == len(validation.ids)
        and promotion["validation"]["fraud_rows"] == int(validation.target.sum())
        and equivalent(
            promotion["validation"]["metrics"],
            search["results"][candidate]["metrics"],
        ),
        "Reference preprocessing or evaluation population differs.",
    )
    for name in SEARCH_IMPLEMENTATIONS:
        require(
            search["implementation_sha256"][name]
            == sha256_file(Path(__file__).with_name(name)),
            f"Search implementation changed: {name}.",
        )
    for package in PACKAGES:
        require(
            search["environment"][package] == version(package),
            f"Search numerical environment changed: {package}.",
        )

    require(
        sha256_file(args.bundle / "manifest.json")
        == promotion["bundle"]["manifest_sha256"],
        "V2 manifest differs from the promotion report.",
    )
    scorer = Scorer(args.bundle)
    require(
        scorer.manifest["model_version"] == promotion["bundle"]["model_version"]
        and scorer.manifest["files"] == promotion["bundle"]["files"]
        and scorer.rules["encoded_feature_count"] == summary["encoded_feature_count"],
        "V2 bundle differs from its reference.",
    )
    return scorer, expected


def execute(args, report, stage):
    inputs = [
        args.data_dir / "train_transaction.csv",
        args.data_dir / "train_identity.csv",
        args.assignments, args.split_report, args.audit,
        args.expanded_report, args.promotion_report, args.search_report,
        *[args.bundle / name for name in (
            "model.ubj", "preprocessing.json",
            "manifest.json", "synthetic-request.json",
        )],
        *[Path(__file__).with_name(name) for name in IMPLEMENTATIONS],
        ROOT / "src/fraud_scoring.py",
    ]
    signatures = {path: file_signature(path) for path in inputs}
    promotion = read_json(args.promotion_report)
    search = read_json(args.search_report)

    train, validation, schema, vocabulary, provenance = load_development(args)
    with threadpool_limits(limits=1):
        preprocessing = ExpandedPreprocessor().fit(train, schema)
        summary = preprocessing.summary(train, validation)

    check_expanded_reference(
        read_json(args.expanded_report), provenance, schema, summary,
        train, validation, args.audit,
    )
    scorer, parameters = check_v2(
        args, promotion, search, provenance, summary, train, validation
    )
    report.update(
        provenance=provenance,
        preprocessing_reference=summary,
        training_rows=len(train.ids),
        training_fraud_rows=int(train.target.sum()),
        validation_rows=len(validation.ids),
        validation_fraud_rows=int(validation.target.sum()),
        source_feature_count=len(schema["numeric"]) + len(schema["categorical"]),
        references={
            "promotion_report_sha256": sha256_file(args.promotion_report),
            "search_report_sha256": sha256_file(args.search_report),
            "expanded_report_sha256": sha256_file(args.expanded_report),
            "audit_sha256": sha256_file(args.audit),
            "model_manifest_sha256": sha256_file(args.bundle / "manifest.json"),
            "model_version": scorer.manifest["model_version"],
        },
        results={},
    )
    predictions = {}

    def record(name, scores, details):
        metrics = evaluate_scores(
            validation.target, scores, validation.ids
        )
        predictions[name] = np.asarray(scores).copy()
        report["results"][name] = {"metrics": metrics, **details}
        atomic_json(report, args.report)
        budget = metrics["at_top_1_percent"]
        print(
            f"{name}: AP {metrics['average_precision']:.6f}; "
            f"ROC-AUC {metrics['roc_auc']:.6f}; "
            f"fraud caught {budget['confusion_matrix']['tp']} "
            f"/ {budget['alert_count']} alerts",
            flush=True,
        )

    print("Replaying the unchanged V2 model...", flush=True)
    scores = np.empty(len(validation.ids), dtype=np.float32)
    started = time.perf_counter()
    with threadpool_limits(limits=1):
        for start in range(0, len(scores), CHUNK_ROWS):
            stop = min(start + CHUNK_ROWS, len(scores))
            block = preprocessing.block(validation, start, stop)
            dense = block.toarray().astype(np.float32)
            scores[start:stop] = scorer.booster.inplace_predict(dense)
    elapsed = time.perf_counter() - started
    require(
        equivalent(
           evaluate_scores(validation.target, scores, validation.ids),
            promotion["validation"]["metrics"],
        ),
        "Replayed V2 metrics differ from its promotion evidence.",
    )
    record("current_v2", scores, {
        "model_fitted": False,
        "fit_seconds": 0.0,
        "validation_encoding_and_prediction_seconds": elapsed,
        "encoded_feature_count": preprocessing.width,
        "reference_metrics_match": "PASS",
    })
    del scorer
    gc.collect()

    for mode in ("pooled", "unpooled"):
        name = f"native_{mode}"
        encoding = NativeEncoding.fit(preprocessing, train, mode)
        rules_path = stage / f"{name}-preprocessing.json"
        atomic_json({
            **encoding.rules,
            "training_vocabulary": vocabulary,
            "purpose": (
                "Research preprocessing for the existing compact loader; "
                "not a standalone raw-request scoring bundle."
            ),
        }, rules_path)
        encoding = NativeEncoding.from_rules(read_json(rules_path))

        print(
            f"Training {name}: {encoding.width:,} inputs, "
            f"depth 6, {ROUNDS} rounds...",
            flush=True,
        )
        scores, details = fit_candidate(
            train, validation, encoding,
            {**parameters, **CAT_PARAMETERS}, ROUNDS,
            stage / f"{name}.ubj",
        )
        details["category_counts"] = {
            column: {
                "training_source_categories": len(
                    preprocessing.encoder.categories_[index]
                ),
                "native_groups": int(
                    len(np.unique(
                        encoding.maps[index][np.isfinite(encoding.maps[index])]
                    ))
                ),
                "validation_unseen_source_values": int(
                    (validation.categorical[:, index] == -1).sum()
                ),
                "validation_missing_without_training_missing_category": int(
                    (validation.categorical[:, index] == 0).sum()
                    if np.isnan(encoding.maps[index][0]) else 0
                ),
            }
            for index, column in enumerate(schema["categorical"])
        }
        record(name, scores, details)
        del encoding
        gc.collect()

    winner = best_by_ap(report["results"], ORDER)
    report["best_candidate_by_validation_ap"] = winner
    report["differences_from_v2"] = {
        name: expanded.difference(
            report["results"][name]["metrics"],
            report["results"]["current_v2"]["metrics"],
        )
        for name in ORDER[1:]
    }
    frame = pd.DataFrame({"TransactionID": validation.ids})
    for name in ORDER:
        frame[name] = predictions[name]
    frame.to_csv(
        stage / "validation_predictions.csv",
        index=False, float_format="%.17g", lineterminator="\n",
    )

    require(
        all(file_signature(path) == signatures[path] for path in inputs),
        "An input or implementation changed during the experiment.",
    )
    files = {
        path.name: file_record(path)
        for path in sorted(stage.iterdir()) if path.is_file()
    }
    atomic_json({
        "schema_version": 1,
        "kind": KIND,
        "status": "PASS",
        "files": files,
        "prediction_columns": ["TransactionID", *ORDER],
        "labels_in_prediction_file": False,
        "best_candidate_by_validation_ap": winner,
        "purpose": "Research outputs; no scoring bundle is replaced.",
    }, stage / "manifest.json")
    report["output"] = {
        "directory": str(args.output),
        "files": files,
        "manifest_sha256": sha256_file(stage / "manifest.json"),
    }


def within(path, directory):
    path, directory = path.resolve(), directory.resolve()
    return path == directory or directory in path.parents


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
        "output": ROOT / "data/processed/categorical-search-v1",
        "report": ROOT / "evidence/categorical-search.json",
    }
    for name, default in defaults.items():
        parser.add_argument(f"--{name}", type=Path, default=default)
    args = parser.parse_args()

    protected = [
        args.data_dir / "train_transaction.csv",
        args.data_dir / "train_identity.csv",
        args.assignments, args.split_report, args.audit,
        args.expanded_report, args.promotion_report, args.search_report,
        *[args.bundle / name for name in (
            "model.ubj", "preprocessing.json",
            "manifest.json", "synthetic-request.json",
        )],
    ]
    if args.output.exists() or args.output.is_symlink():
        parser.error("Output exists; choose a new --output directory.")
    if args.report.is_symlink() or args.report.suffix != ".json":
        parser.error("Report must be a regular JSON path.")
    if any(
        args.report.resolve() == path.resolve()
        or args.report.exists() and path.exists() and args.report.samefile(path)
        for path in protected
    ):
        parser.error("Report cannot overwrite an input.")
    if (
        within(args.report, args.output)
        or any(within(path, args.output) for path in protected)
        or any(within(args.output, directory) or within(args.report, directory)
               for directory in (args.data_dir, args.bundle))
    ):
        parser.error("Outputs must be separate from protected inputs.")
    if args.report.exists():
        try:
            require(read_json(args.report).get("kind") == KIND,
                    "Existing report belongs to another stage.")
        except (ValueError, OSError) as error:
            parser.error(str(error))

    report = {
        "schema_version": 1,
        "kind": KIND,
        "status": "RUNNING",
        "run_time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reproduction_command": (
            ".\\.venv\\Scripts\\python.exe analytics/train_categorical_search.py"
        ),
        "arguments": {name: str(value) for name, value in vars(args).items()},
        "fit_partition": "train",
        "evaluation_partition": "validation",
        "test_performance_evaluated": False,
        "current_model_replaced": False,
        "primary_metric": "validation average precision",
        "alert_policy": expanded.POLICY,
        "candidate_order": list(ORDER),
        "selection_tie_policy": "First candidate wins an exact AP tie.",
        "categorical_parameters": CAT_PARAMETERS,
        "limitations": [
            "Additional exploratory selection on the existing validation period.",
            "The held-out test is not evaluated.",
            "Both native candidates map unseen categories to NaN.",
            "V2 can map unseen categories to a fitted rare group; comparisons "
            "with V2 therefore include a difference in unseen-value handling.",
            "Observed missing categories are pooled or retained according to "
            "the candidate; absent training categories are never invented.",
            "Numeric transformation, imputation, scaling and indicators are "
            "unchanged; numeric missing values are not delegated to XGBoost.",
            "No resampling, class weighting, early stopping or calibration.",
            "Timings exclude source loading unless explicitly recorded.",
            "Batching limits temporary arrays, not total peak RAM.",
            "Native research models require their categorical preprocessing; "
            "the existing scoring runtime cannot load them directly.",
        ],
    }
    started = time.perf_counter()
    try:
        atomic_json(report, args.report)
        report["environment"] = {
            "python": platform.python_version(),
            **{package: version(package) for package in PACKAGES},
        }
        report["implementation_sha256"] = {
            name: sha256_file(Path(__file__).with_name(name))
            for name in IMPLEMENTATIONS
        }
        report["runtime_sha256"] = sha256_file(ROOT / "src/fraud_scoring.py")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix="categorical-search-", dir=args.output.parent
        ) as temporary:
            stage = Path(temporary) / "output"
            stage.mkdir()
            execute(args, report, stage)
            require(not args.output.exists(), "Output appeared during the run.")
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
        print(f"Categorical search: FAIL\n{report['error']}", file=sys.stderr)
        return 1

    print("Categorical search: PASS")
    print(f"Best candidate by validation AP: {report['best_candidate_by_validation_ap']}")
    print("V2 unchanged; test performance not evaluated.")
    print(f"Evidence: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())