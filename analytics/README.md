# Analytics: data validation, chronological partitions and scoring export

The inspection and split scripts validate the training inputs and assign transactions to fixed training, validation and test periods. Subsequent model experiments reuse those assignments. The scoring exporter saves the selected expanded XGBoost configuration with its fitted preprocessing and verifies that the saved bundle reproduces scores.

Source data is the IEEE-CIS Fraud Detection competition dataset supplied by Vesta Corporation. Obtain `train_transaction.csv` and `train_identity.csv` and place them in `data/raw/`.

The scripts read these files without modifying them. The competition's separate test files are not used in this workflow. The project's held-out test partition comes from the latest period of the labelled training transaction file.

Run all commands from the repository root. The Windows workflow uses Python 3.13 and the dependencies in `analytics/requirements.txt`.

## Setup

On Windows PowerShell:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r analytics/requirements.txt
.\.venv\Scripts\python.exe -m pip check
```

On Linux or macOS with Python 3.13 installed:

```bash
python3.13 -m venv .venv
./.venv/bin/python -m pip install -r analytics/requirements.txt
./.venv/bin/python -m pip check
```

The remaining commands use Windows PowerShell. On Linux or macOS, substitute `./.venv/bin/python` for `.\.venv\Scripts\python.exe` and use `echo $?` to inspect the exit code.

## Run the data checks

```powershell
.\.venv\Scripts\python.exe analytics/inspect_data.py
$LASTEXITCODE
```

The inspector checks four transaction columns (`TransactionID`, `isFraud`, `TransactionAmt`, `TransactionDT`) and the identity join key. It requires valid labels, finite numeric amounts and times, unique nonmissing IDs, and no identity references to transactions absent from the input.

Transactions without an identity record are allowed. Other feature columns are not validated at this stage.

The script writes `evidence/data-inspection.txt`. Exit code `0` indicates success. Input validation failure returns `1` and writes a fresh failure report.

## Create chronological partitions

```powershell
.\.venv\Scripts\python.exe analytics/split_data.py
$LASTEXITCODE
```

The splitter reuses the input validation before assigning any rows. It sorts by `TransactionDT`, with `TransactionID` used only to make the order within a timestamp repeatable.

It targets the earliest 70% of rows for training, the next 15% for validation and the latest 15% for the final test.

Transactions sharing a timestamp always stay together, so the realised fractions are approximate and large timestamp groups can cause substantial deviation. Each boundary is the eligible timestamp-group end nearest its cumulative row target: 70% and 85%.

An equal-distance tie chooses the earlier boundary, and at least one timestamp group is reserved for each remaining period. At least three distinct timestamps are required. The report records the actual fractions achieved.

The script verifies that:

- Every input transaction ID is assigned exactly once.
- All three periods are nonempty.
- The latest training time is strictly earlier than the earliest validation time.
- The latest validation time is strictly earlier than the earliest test time.

It does not shuffle rows or stratify by fraud label. Fraud counts are calculated only after membership has been fixed; labels never select the boundaries.

### Outputs

| Output | Purpose |
| --- | --- |
| `data/processed/split_assignments.csv` | One `TransactionID,split` row per transaction |
| `evidence/data-split.json` | Dated settings, source fingerprints, actual period statistics and integrity results |

The CSV contains membership only, without copied features or labels. The JSON records SHA-256 fingerprints for both input files and the assignment CSV, so a later training run can verify that it is using the intended data and partitions.

Source size and modification time are also checked for changes during the run. `evidence/data-split.json` is the artifact referenced for the chronological partition verification record.

Exit code `0` writes a PASS report. Input or split failures return `1` and attempt to replace any previous report with a fresh FAIL report.

An old assignment CSV may remain after a failed rerun and must not be used with that failure report. Invalid CLI options or unsafe output paths return `2` before any output is written. Output files cannot overwrite either input CSV or each other.

Downstream training loaders must require a successful report and verify the source and assignment fingerprints before use.

## Automated checks without the dataset

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_inspect_data.py -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_split_data.py -v
```

These tests create small synthetic CSVs in temporary folders. Once dependencies are installed, they run offline without a Kaggle download, cloud service or paid API, and do not modify `data/raw/`.

The split tests exercise timestamp ties, coverage, label independence, repeatability after input reordering, report fingerprints, custom fractions and failure handling.

Passing them demonstrates these behaviours on the tested cases. Results on the real dataset come from running the scripts against the full training inputs.

## Methodology constraints for modelling

The partitions are fixed. The dummy baseline, logistic regression and XGBoost experiments reuse the same assignments so comparisons are consistent. Model selection follows measured validation results.

- Fit imputers, encoders, scalers, feature selection and any resampling on the training partition only. Validation and test rows must not influence these fits.
- Choose model settings and the review policy using development data. Evaluate the held-out test only after those decisions are fixed.
- Do not alter split boundaries to improve scores or rebalance test labels.
- Preserve transactions without identity records when adding identity features, using a left join on `TransactionID`.
- Construct history-derived features using only information available before the transaction being scored.

After the expanded comparison and history ablation (`evidence/expanded-comparison.json`, `evidence/history-ablation.json`), expanded XGBoost on `audited_expansion_v1` without the four history aggregates became the first scoring candidate, exported below as v1. Later stages replaced it: see [Full pipeline](#full-pipeline). The deployed model is v3.

This selection is conditional on the compared feature sets, configurations and validation period. It does not establish that XGBoost is universally superior or that other history features would be unhelpful.

## Export the first scoring model (v1)

This section records the first export, kept because later stages are compared with it. The exporter refits the selected expanded XGBoost configuration on training rows only. It preserves the existing feature schema, preprocessing configuration and 300 fixed boosting rounds.

It does not refit logistic regression, add the four history aggregates, tune settings or combine training and validation.

Run the synthetic export tests first:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_export_scoring_model.py -v
```

Then run the full export using the existing source data, split, current feature audit and expanded-comparison report:

```powershell
.\.venv\Scripts\python.exe analytics/export_scoring_model.py
$LASTEXITCODE
```

The exporter checks reference compatibility, including source/split provenance, audit fingerprints, implementation hashes, numerical package versions and fitted preprocessing statistics.

It saves the XGBoost model and explicit preprocessing rules, then replays every validation transaction through the scoring runtime. Encoded float32 inputs must match the fitted preprocessor exactly, and scores from the saved/reloaded model must match the in-memory model exactly.

The resulting validation metrics must also match the selected expanded reference. A fresh process scores a synthetic request before the bundle is published.

### Export outputs

| Output | Purpose |
| --- | --- |
| `src/models/scoring-model-v1/model.ubj` | Saved XGBoost model |
| `src/models/scoring-model-v1/preprocessing.json` | Fitted transformations, categorical mappings and required source-field schema |
| `src/models/scoring-model-v1/manifest.json` | Model version, file fingerprints, runtime environment and verification |
| `src/models/scoring-model-v1/synthetic-request.json` | Generated input for standalone smoke scoring |
| `evidence/scoring-export.json` | Export provenance, reference comparison and execution results |

Existing bundle directories are not overwritten. An intentional repeat export requires a new destination using `--bundle`.

A failed verification does not publish the staged bundle. RUNNING or FAIL evidence must not be treated as a completed export.

### Verified Windows results

The Windows export tests passed: **11 tests in 19.904 seconds**.

The full-dataset export completed with **PASS** and exit code **0**.

| Check | Result |
| --- | --- |
| Training rows | 413,378 |
| Validation rows checked | 88,581 |
| Source features | 430 |
| Encoded model inputs | 2,061 |
| Boosting rounds | 300 |
| Validation average precision | 0.517478 |
| Selected reference compatibility | PASS |
| Selected reference metrics | Matched |
| Raw-input preprocessing equality | Exact across all validation rows |
| Saved/reloaded score equality | Exact across all validation rows |
| Maximum absolute score difference | 0.0 |
| Fresh-process synthetic scoring | PASS |
| Test performance | Not evaluated at this stage; see `evidence/test-data-ai.md` |

Detailed verification is recorded in `evidence/test-scoring-export.md` and `evidence/scoring-export.json`.

## Run the v1 scoring bundle

A verified copy of the first bundle is kept at `src/models/scoring-model-v1`; the service ships only v3. It can be used for scoring without retraining or accessing the full raw dataset.

```powershell
.\.venv\Scripts\python.exe src/fraud_scoring.py --bundle src/models/scoring-model-v1 --input src/models/scoring-model-v1/synthetic-request.json
$LASTEXITCODE
```

This command completed successfully on Windows with exit code `0`, returning:

- Transaction ID: `synthetic-example-001`
- Score: `0.015661943703889847`
- Model version: `258583d029156356795b3a2eb5514d7f3f600aa396ffccd49ec6ea8198d007d3`

The synthetic example demonstrates execution, not fraud accuracy. The output is an uncalibrated model score used for ranking and does not automatically assign a fraud label or review action.

The runtime requires the selected feature keys, with missing values represented explicitly. Its full input contract is documented in `src/README.md`.

The offline top-1% review budget ranks an entire evaluation partition. It is not a per-request threshold that can be inferred from a single score.

## Known limitations

Chronological separation alone does not rule out every kind of leakage. The split applies no enforced gap or embargo and does not keep cards or devices exclusive to one period.

`TransactionDT` is retained in its original units. It is a time delta from an unspecified reference point, not a calendar timestamp. The splitter does not infer calendar dates; relative ordering is sufficient for assigning periods.

The competition host describes `isFraud` as marking reported chargebacks, with later transactions linked by user account, email address or billing address also labelled fraudulent, and transactions with nothing reported beyond 120 days treated as legitimate.

Labels are therefore partly propagated across linked entities rather than independently observed. Any feature derived from prior labels on linked entities is related to the labelling rule itself. Transaction time alone also does not establish when a historical label became available.

The 120-day condition raises a label-maturation concern. However, the follow-up available to transactions late in the dataset is not established here. This remains an unquantified timing limitation, not an observed difference in label reliability across periods.

The original expanded experiment saved aggregate metrics, not model bytes or prediction arrays. The export refits the chosen configuration. Exact save/reload equality applies to that new fit; matching earlier aggregate metrics does not prove equality with every earlier prediction.

Masked engineered fields may be useful predictors without having interpretable individual meanings. Their availability at a real payment decision time has not been established.

Artifact hashes detect changed bytes relative to recorded references; they do not authenticate an untrusted artifact author. Scoring verification does not establish probability calibration, production latency, cloud readiness or investigation-agent usefulness.

The held-out test partition was read once, after the v3 model was selected: `evidence/test-data-ai.md`.

## Full pipeline

Every result in `evidence/` comes from one script below, run from the repository root with
`.\.venv\Scripts\python.exe analytics/<script>` (Windows) or `./.venv/bin/python analytics/<script>`.
Each writes a report with its own run time, input fingerprints and environment; later
stages check the earlier reports they build on and stop if one is missing or does not match. Steps 1–14 need the
Kaggle files in `data/raw/`; step 15 needs only the repository.

| Step | Script | What it does | Writes | Record |
| ---: | --- | --- | --- | --- |
| 1 | `inspect_data.py` | Validates the source files | `evidence/data-inspection.txt` | `test-data-validation.md` |
| 2 | `split_data.py` | Chronological 70/15/15 split | `evidence/data-split.json` | `test-data-validation.md` |
| 3 | `dummy_baseline.py` | Constant-prior floor | `evidence/dummy-baseline.json` | `test-dummy-baseline.md` |
| 4 | `train_logistic.py` | Logistic regression, 12 fields | `evidence/logistic-baseline.json` | `test-logistic-baseline.md` |
| 5 | `train_xgboost.py` | XGBoost, same 12 fields | `evidence/xgboost-baseline.json` | `test-xgboost-baseline.md` |
| 6 | `profile_features.py` | Training-only audit of candidate fields | `evidence/feature-audit.json` | `test-feature-audit.md` |
| 7 | `train_expanded.py` | Matched logistic and XGBoost on 430 fields | `evidence/expanded-comparison.json` | `test-expanded-comparison.md` |
| 8 | `build_history.py` | Strictly-earlier `card1` history | `evidence/history-features.json` | `test-history-features.md` |
| 9 | `train_history_ablation.py` | Whether history helps | `evidence/history-ablation.json` | `test-history-ablation.md` |
| 10 | `export_scoring_model.py` | First bundle, v1 | `evidence/scoring-export.json` | `test-scoring-export.md` |
| 11 | `train_model_search.py`, `promote_scoring_model.py` | Bounded tuning; promotion to v2 | `evidence/model-search.json`, `evidence/scoring-promotion.json` | `test-scoring-export.md` |
| 12 | `train_categorical_search.py`, `export_native_scoring.py` | Native categorical encoding; deployed bundle v3 | `evidence/categorical-search.json`, `evidence/native-scoring-export.json` | `test-categorical-search.md` |
| 13 | `build_native_validation_queue.py`, `build_investigation_context.py`, `build_template_summaries.py` | v3 review queue, evidence store and deterministic summaries on validation | `evidence/validation-queue-v3.json`, `evidence/investigation-context.json`, `evidence/template-summaries.json` | `test-native-validation-queue.md`, `test-investigation-tools.md`, `test-case-summary.md` |
| 14 | `evaluate_test.py` | One-time held-out test evaluation of v3; refuses a second run without a stated reason | `evidence/test-evaluation.json` | `test-data-ai.md` |
| 15 | `plot_confusion_matrix.py` | Test confusion matrices from step 14's report | `evidence/confusion-matrix-test.png` | `test-data-ai.md` |

`build_validation_queue.py` built the earlier v1 queue (`evidence/validation-queue.json`,
`test-validation-queue.md`); `expanded_features.py` is a shared module, not a step. Each
script's tests run offline with synthetic data: `python -m unittest discover -s tests`.

## Draw the test confusion matrices

```powershell
.\.venv\Scripts\python.exe analytics/plot_confusion_matrix.py
```

The script reads only `evidence/test-evaluation.json`, so it needs no data download and
never reads labels itself. It writes `evidence/confusion-matrix-test.png`: the held-out
test results under the review budget (top 1%, 886 alerts) and under a fixed 0.5
threshold. Cells are shaded by the share of each actual class, because legitimate
transactions outnumber fraud about 28 to 1. Rerunning it produces an identical file.
