# Scoring export and runtime verification

## Objective

Verify that the selected expanded XGBoost configuration can be saved with its training-fitted preprocessing and reloaded for raw-record scoring. Preserve exact encoded values and scores across the export boundary. Reject malformed requests, changed artifacts and incompatible references; publish no bundle after a failed verification.

## Setup and command

Use the existing analytics environment. The suite creates synthetic source data and runs the actual split, logistic baseline, XGBoost baseline, feature audit, expanded comparison and scoring-export CLIs. It requires no Kaggle download, cloud credentials or LLM API call.

Run from the repository root:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_export_scoring_model.py -v
```

## Expected outcomes

| Area | Expected outcome |
| --- | --- |
| Raw preprocessing parity | Known, rare, unseen, missing and whitespace-padded categories reproduce the fitted encoder, including leading-zero codes and missing identity rows. |
| Invalid input | Reject omitted or extra feature keys, labels, malformed numerics, nonfinite values, negative amounts, numeric categories, invalid IDs and invalid batch sizes. |
| Batch independence | Row order and batch size do not change encodings or fitted rules. |
| Complete export | Refit uses 168 training fixture rows; all 36 validation rows have exact encoding and reload-score equality; test-only invalid feature values are never converted. |
| Independent runtime | A copied scoring module can load the bundle in a fresh process without the analytics modules. |
| Stale source | Replace old export PASS evidence with FAIL and publish no new bundle. |
| Output protection | Reject existing bundle destinations and report collisions; preserve prior artifacts. |
| Reference incompatibility | Reject changed alert policy, preprocessing or recorded validation metrics. |
| Artifact integrity | Reject altered model, preprocessing and example bytes. |
| Structural/runtime validation | Reject invalid scaling rules even after a matching hash update, and reject incompatible runtime versions. |
| Reload failure | A simulated reload mismatch prevents publication; only training rows reach fitting. |
| JSON parsing | Reject duplicate object keys and nonstandard NaN JSON values. |

The classifier and full dataset are not assumed to have the synthetic fixture's performance. Matching the original experiment's aggregate metrics is separate from matching scores before and after saving the newly refitted model.

## Actual development execution

Date: **2026-09-14 UTC**.

Environment: Linux, Python **3.12.14**, NumPy **2.3.5**, pandas **2.2.3**, SciPy **1.17.0**, scikit-learn **1.8.0**, XGBoost **3.0.5**, joblib **1.5.3** and threadpoolctl **3.6.0**.

```text
python -m unittest discover -s tests -p test_export_scoring_model.py -v
Ran 11 tests in 16.310s
OK
```

All eleven tests passed, including the synthetic CLI chain and replay of all 36 synthetic validation rows.

The standalone test copies only the runtime module to an isolated directory, clears PYTHONPATH and runs with Python's safe-path flag while retaining installed runtime dependencies. This checks independence from analytics imports without hiding user-installed packages.

Full Kaggle source CSVs were unavailable in the Linux development environment. The full-dataset execution was performed separately on Windows.

## Actual Windows execution

The Windows test suite completed successfully:

```text
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_export_scoring_model.py -v
Ran 11 tests in 19.904s
OK
```

The full-dataset export was then run from the repository root:

```powershell
.\.venv\Scripts\python.exe analytics/export_scoring_model.py
$LASTEXITCODE
```

Actual result: **PASS**, exit code **0**.

| Check | Actual result |
| --- | --- |
| Training population | 413,378 transactions |
| Validation population | 88,581 transactions |
| Source features | 430 |
| Encoded model inputs | 2,061 |
| XGBoost training | Completed 300 fixed rounds |
| Reference compatibility | PASS |
| Validation average precision | 0.517478 |
| Reference metrics | PASS; matched the selected expanded XGBoost reference |
| Raw-input encoding equality | PASS across all 88,581 validation transactions |
| Saved/reloaded score equality | PASS across all 88,581 validation transactions |
| Maximum absolute score difference | 0.0 |
| Fresh-process synthetic scoring | PASS |
| Test performance | Not evaluated |

The exporter created `data/processed/scoring-model-v1` and wrote the execution evidence to `evidence/scoring-export.json`.

The verified bundle was subsequently copied to `src/models/scoring-model-v1`. Scoring from that location also completed successfully:

```powershell
.\.venv\Scripts\python.exe src/fraud_scoring.py --bundle src/models/scoring-model-v1 --input src/models/scoring-model-v1/synthetic-request.json
$LASTEXITCODE
```

Observed output:

```json
[
  {
    "TransactionID": "synthetic-example-001",
    "fraud_score": 0.015661943703889847,
    "model_version": "258583d029156356795b3a2eb5514d7f3f600aa396ffccd49ec6ea8198d007d3",
    "feature_set": "audited_expansion_v1",
    "score_kind": "uncalibrated_model_probability"
  }
]
```

Exit code: **0**.

The synthetic example demonstrates that the included bundle can be loaded and called. Its score is not evidence of fraud-detection accuracy or a calibrated fraud probability.

## Verification method

Reference compatibility includes the current audit's SHA-256, source/split provenance, numerical package versions, original code hashes and fitted preprocessing statistics.

The exporter replays every validation transaction through the runtime's raw-input preprocessing and compares its dense float32 vector exactly with the training preprocessor. It compares the in-memory and reloaded model's scores exactly, then checks all validation metrics against the selected expanded reference using the existing 1e-12 absolute/relative numeric comparison.

It also invokes scoring in a fresh process with a synthetic request. Test rows do not enter fitting or performance evaluation.

## Failure handling

Failure evidence is not a successful export. Partial diagnostic fields can remain in a FAIL report.

Existing bundle destinations are rejected before execution. A failed attempt at a new destination preserves earlier verified exports. An abrupt termination can leave RUNNING evidence or a temporary staging directory.

A failure to save the final report can leave a verified bundle alongside incomplete evidence. The command then exits with failure and must be investigated.

## Evidence and limitations

| Artifact | Location |
| --- | --- |
| Export implementation | `analytics/export_scoring_model.py` |
| Scoring implementation | `src/fraud_scoring.py` |
| Automated tests | `tests/test_export_scoring_model.py` |
| Runtime contract | `src/README.md` |
| Full-run evidence | `evidence/scoring-export.json` |
| Included scoring bundle | `src/models/scoring-model-v1/` |

The original experiment saved aggregate metrics, not model bytes or prediction arrays. This export refits the chosen configuration on training data only. Exact reload parity applies to this new fit; agreement with earlier aggregate metrics cannot establish equality with every earlier prediction.

Hashes verify bytes relative to a manifest, not the trustworthiness of its author. The synthetic scoring check is not a benchmark of production latency or memory.

No cloud endpoint, operational review threshold, calibration, investigation agent or held-out test evaluation is implemented by this step.