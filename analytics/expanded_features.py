"""Training-only, bounded-batch preprocessing for the audited feature expansion."""

from dataclasses import dataclass
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import sparse
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from dummy_baseline import load_verified_labels, require
from profile_features import candidate_kind
from split_data import file_signature, sha256_file
from train_logistic import CATEGORICAL, RAW_FEATURES

CHUNK_ROWS = 4096
FEATURE_SET = "audited_expansion_v1"


def check_audit(audit, provenance, data_dir, training_rows):
    """Reject stale reports, unreviewed values and roles outside the documented schema."""
    require(audit.get("schema_version") == 1 and audit.get("status") == "PASS",
            "The feature audit must be a successful schema-1 report.")
    require(audit.get("provenance") == provenance, "Feature audit provenance does not match inputs.")
    require(audit.get("feature_statistics_partition") == "train"
            and audit.get("heldout_feature_values_profiled") is False
            and audit.get("label_associations_computed") is False
            and audit.get("feature_review_required") is False,
            "The audit must be training-only with no unresolved numeric review.")
    require(audit.get("training_rows") == training_rows, "Audit training row count mismatch.")
    for name in ("profile_features.py", "dummy_baseline.py", "split_data.py", "inspect_data.py"):
        require(audit.get("implementation_sha256", {}).get(name) == sha256_file(Path(__file__).with_name(name)),
                f"Audit implementation mismatch: {name}. Regenerate the audit with current code.")
    schema = {"numeric": ["TransactionAmt"], "categorical": list(CATEGORICAL),
              "source_columns": {"transaction": list(RAW_FEATURES), "identity": []}, "excluded": {}}
    for source in ("transaction", "identity"):
        header = pd.read_csv(data_dir / f"train_{source}.csv", nrows=0).columns.tolist()
        if source == "transaction":
            require(set(RAW_FEATURES).issubset(header), "Missing baseline transaction features.")
        expected = {column: candidate_kind(column, source) for column in header
                    if candidate_kind(column, source) is not None}
        profiles = audit["sources"][source]["features"]
        require(set(profiles) == set(expected), f"Audit candidate columns mismatch: {source}.")
        for column, (kind, group) in expected.items():
            record = profiles[column]
            require(record["kind"] == kind and record["group"] == group
                    and record["training_rows"] == training_rows
                    and record["invalid_numeric_rows"] == 0, f"Invalid audit role/count: {column}.")
            missing, valid = record["total_missing_rows"], record["valid_nonmissing_rows"]
            require(0 <= missing <= training_rows and valid + missing == training_rows,
                    f"Invalid audit missingness counts: {column}.")
            constant = record["constant_among_valid_observed_values"]
            decision = ("exclude_all_missing_in_training" if valid == 0 else
                        "exclude_constant_in_training" if constant and missing == 0 else
                        "candidate_missingness_only" if constant else "candidate")
            require(record["decision"] == decision, f"Inconsistent audit decision: {column}.")
            if decision.startswith("exclude_"):
                schema["excluded"][column] = decision
            else:
                schema[kind].append(column)
                schema["source_columns"][source].append(column)
    require(len(schema["numeric"] + schema["categorical"]) ==
            len(set(schema["numeric"] + schema["categorical"])), "Duplicate feature names.")
    require(not {"TransactionID", "TransactionDT", "isFraud"}.intersection(
        schema["numeric"] + schema["categorical"]), "Control columns cannot be model inputs.")
    return schema


@dataclass
class Partition:
    ids: np.ndarray
    target: np.ndarray
    numeric: np.ndarray
    categorical: np.ndarray
    identity_present: np.ndarray


def numeric_values(series, column):
    text = series.astype("string").str.strip().replace("", pd.NA)
    values = pd.to_numeric(text, errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan)
    require(not (text.notna().to_numpy() & np.isnan(values)).any() and not np.isinf(values).any(),
            f"Invalid numeric values in {column}.")
    if column == "TransactionAmt":
        require(not (values < 0).any(), "Negative TransactionAmt.")
    # Stateless monotonic compression; no per-feature semantic meaning is assumed.
    return (np.sign(values) * np.log1p(np.abs(values))).astype(np.float32)


def load_partition(data_dir, ids, schema, vocabularies, *, fitting):
    """Left join by exact string ID into compact arrays; held-out rows are not converted."""
    ids = np.asarray(ids, dtype=object)
    lookup = pd.Index(ids)
    require(lookup.is_unique and len(ids) > 0, "Partition IDs must be unique and nonempty.")
    numeric = np.full((len(ids), len(schema["numeric"])), np.nan, dtype=np.float32)
    categories = np.zeros((len(ids), len(schema["categorical"])), dtype=np.int32)
    target = np.full(len(ids), -1, dtype=np.int8)
    present = np.zeros(len(ids), dtype=bool)
    numeric_index = {column: i for i, column in enumerate(schema["numeric"])}
    categorical_index = {column: i for i, column in enumerate(schema["categorical"])}
    for source in ("transaction", "identity"):
        seen = np.zeros(len(ids), dtype=bool)
        columns = schema["source_columns"][source]
        usecols = ["TransactionID", *columns, *(["isFraud"] if source == "transaction" else [])]
        for chunk in pd.read_csv(data_dir / f"train_{source}.csv", usecols=usecols,
                                 dtype="string", chunksize=CHUNK_ROWS):
            positions = lookup.get_indexer(chunk["TransactionID"])
            keep = positions >= 0
            frame, positions = chunk.loc[keep], positions[keep]
            if len(frame) == 0:
                continue
            require(len(np.unique(positions)) == len(positions) and not seen[positions].any(),
                    f"Duplicate {source} IDs in partition.")
            seen[positions] = True
            if source == "transaction":
                labels = pd.to_numeric(frame["isFraud"], errors="raise").to_numpy(dtype=float)
                require(np.isin(labels, [0, 1]).all(), "Invalid development labels.")
                target[positions] = labels.astype(np.int8)
            else:
                present[positions] = True
            for column in columns:
                if column in numeric_index:
                    numeric[positions, numeric_index[column]] = numeric_values(frame[column], column)
                else:
                    text = frame[column].str.strip().replace("", pd.NA)
                    vocabulary = vocabularies[column]
                    if fitting:
                        for value in text.dropna().unique():
                            if value not in vocabulary:
                                vocabulary[value] = len(vocabulary) + 1
                    # Missing is reserved code 0, unseen is -1. Both are nominal, never magnitudes.
                    codes = text.map(vocabulary).fillna(-1).to_numpy(dtype=np.int32)
                    codes[text.isna().to_numpy()] = 0
                    categories[positions, categorical_index[column]] = codes
        if source == "transaction":
            require(seen.all(), "A partition transaction is missing from the source.")
    if fitting:
        # Canonicalize codes to make source-file row order irrelevant to category encoding.
        for column, vocabulary in vocabularies.items():
            canonical = {value: i + 1 for i, value in enumerate(sorted(vocabulary))}
            remap = np.zeros(len(vocabulary) + 1, dtype=np.int32)
            for value, old_code in vocabulary.items():
                remap[old_code] = canonical[value]
            index = categorical_index[column]
            categories[:, index] = remap[categories[:, index]]
            vocabularies[column] = canonical
    require(set(target) == {0, 1}, "Development partition needs both label classes.")
    return Partition(ids, target, numeric, categories, present)


def load_expanded(data_dir, assignments_path, split_report, audit_path):
    paths = [data_dir / "train_transaction.csv", data_dir / "train_identity.csv",
             assignments_path, split_report, audit_path]
    signatures = {path: file_signature(path) for path in paths}
    labels, provenance = load_verified_labels(data_dir, assignments_path, split_report)
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    schema = check_audit(audit, provenance, data_dir, len(labels["train"]))
    assignments = pd.read_csv(assignments_path, dtype="string")
    vocabularies = {column: {} for column in schema["categorical"]}
    partitions = []
    for name in ("train", "validation"):
        print(f"Loading {name} features in {CHUNK_ROWS:,}-row batches...", flush=True)
        ids = assignments.loc[assignments["split"].eq(name), "TransactionID"].to_numpy()
        partition = load_partition(data_dir, ids, schema, vocabularies, fitting=name == "train")
        require(len(partition.target) == len(labels[name]) and partition.target.sum() == labels[name].sum(),
                f"Development label counts changed: {name}.")
        partitions.append(partition)
    require(int(partitions[0].identity_present.sum()) == audit["training_identity_matches"],
            "Training identity coverage differs from the audit.")
    require(all(file_signature(path) == signatures[path] for path in paths), "An input changed while loading.")
    return *partitions, schema, provenance


class ExpandedPreprocessor:
    """Shared train-fitted encoding; numeric arrays stay compact until each output batch."""

    def fit(self, train, schema):
        self.schema = schema
        count = train.numeric.shape[1]
        self.medians = np.zeros(count)
        self.means = np.zeros(count)
        self.scales = np.ones(count)
        self.missing_columns = np.flatnonzero(np.isnan(train.numeric).any(axis=0))
        for index in range(count):
            values = train.numeric[:, index].astype(np.float64)
            require(np.isfinite(values[~np.isnan(values)]).all(), "Nonfinite training numeric value.")
            require(not np.isnan(values).all(), "Selected numeric column is all missing in training.")
            self.medians[index] = np.nanmedian(values)
            values[np.isnan(values)] = self.medians[index]
            scaler = StandardScaler().fit(values.reshape(-1, 1))
            self.means[index], self.scales[index] = scaler.mean_[0], scaler.scale_[0]
        self.encoder = OneHotEncoder(handle_unknown="infrequent_if_exist", min_frequency=25,
                                     max_categories=128, sparse_output=True, dtype=np.float64)
        self.encoder.fit(train.categorical)
        self.width = count + len(self.missing_columns) + 1 + len(self.encoder.get_feature_names_out())
        return self

    def block(self, partition, start, stop):
        numeric = partition.numeric[start:stop].astype(np.float64)
        missing = np.isnan(numeric)
        numeric = (np.where(missing, self.medians, numeric) - self.means) / self.scales
        require(np.isfinite(numeric).all(), "Nonfinite transformed numeric value.")
        return sparse.hstack([
            sparse.csr_matrix(numeric), sparse.csr_matrix(missing[:, self.missing_columns], dtype=np.float64),
            sparse.csr_matrix(partition.identity_present[start:stop, None], dtype=np.float64),
            self.encoder.transform(partition.categorical[start:stop]),
        ], format="csr", dtype=np.float64)

    def transform(self, partition):
        # Two bounded passes avoid retaining blocks alongside a second concatenated matrix.
        rows = len(partition.ids)
        indptr = np.zeros(rows + 1, dtype=np.int64)
        for start in range(0, rows, CHUNK_ROWS):
            stop = min(start + CHUNK_ROWS, rows)
            block = self.block(partition, start, stop)
            indptr[start + 1:stop + 1] = np.diff(block.indptr)
        np.cumsum(indptr, out=indptr)
        nnz = int(indptr[-1])
        require(nnz < np.iinfo(np.int32).max, "Encoded matrix exceeds this implementation's int32 index limit.")
        data, indices = np.empty(nnz, dtype=np.float64), np.empty(nnz, dtype=np.int32)
        for start in range(0, rows, CHUNK_ROWS):
            stop = min(start + CHUNK_ROWS, rows)
            block = self.block(partition, start, stop)
            left, right = int(indptr[start]), int(indptr[stop])
            require(block.nnz == right - left, "Non-repeatable encoded block.")
            data[left:right], indices[left:right] = block.data, block.indices
        matrix = sparse.csr_matrix((data, indices, indptr.astype(np.int32)), shape=(rows, self.width), copy=False)
        matrix.sort_indices()
        return matrix

    def summary(self, train, validation):
        return {
            "fit_partition": "train", "encoded_feature_count": self.width,
            "numeric_transform": "sign(x) * log1p(abs(x)); computed in float64, stored in float32 before fitting",
            "numeric_imputation": "Training median in transformed units",
            "numeric_scaling": "Training mean and population standard deviation after imputation",
            "numeric_statistics": {name: {"median": float(self.medians[i]), "mean": float(self.means[i]),
                                          "scale": float(self.scales[i])} for i, name in enumerate(self.schema["numeric"])},
            "numeric_missing_indicator_columns": [self.schema["numeric"][i] for i in self.missing_columns],
            "numeric_missing_indicator_policy": "Unscaled binary indicator only for columns missing in training",
            "identity_record_indicator": "Unscaled 1 if a joined identity row exists, else 0",
            "categorical_min_frequency": 25, "categorical_max_categories": 128,
            "category_code_policy": "Training-only sorted vocabulary; missing 0 and unseen -1 are nominal tokens",
            "unknown_category_policy": "Fitted infrequent group when present; otherwise all-zero encoding",
            "validation_unseen_category_rows": {name: int((~np.isin(validation.categorical[:, i], known)).sum())
                                                for i, (name, known) in enumerate(zip(self.schema["categorical"], self.encoder.categories_))},
            "training_identity_matches": int(train.identity_present.sum()),
            "validation_identity_matches": int(validation.identity_present.sum()),
            "encoded_storage": "CSR float64 shared by both models; XGBoost receives explicit-zero float32 dense batches",
        }
