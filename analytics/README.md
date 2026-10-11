# Analytics: data validation, chronological partitions and fraud scoring

This pipeline validates the IEEE-CIS inputs, creates chronological partitions and compares fraud models on the same development data. The deployed model is V3: XGBoost with native categorical handling over 430 source fields and 755 model inputs, trained for 600 boosting rounds.

The earlier baselines and V1/V2 bundles are retained to show how the final model was selected. To check the final held-out results, use [Reproduce the held-out metrics](#reproduce-the-held-out-metrics). Reproduction uses the saved V3 bundle and does not retrain it.

## Data

The source is the IEEE-CIS Fraud Detection competition dataset supplied by Vesta Corporation. Obtain `train_transaction.csv` and `train_identity.csv` through Kaggle, following the dataset terms, and place them in `data/raw/`.

The scripts read these files without modifying them. Raw files are excluded from the repository. The competition's separate test files are not used: this project's held-out test partition is the latest period of the labelled training transaction file.

Run all commands from the repository root. The documented Windows workflow uses Python 3.13 and the pinned dependencies in `analytics/requirements.txt`.

## Setup

On Windows PowerShell:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r analytics/requirements.txt
.\.venv\Scripts\python.exe -m pip check
```

If `.venv` already exists, reuse it and run the installation and dependency check commands. The commands below use the environment's Python executable directly, so activation is not required.

On Linux or macOS with Python 3.13 installed:

```bash
python3.13 -m venv .venv
./.venv/bin/python -m pip install -r analytics/requirements.txt
./.venv/bin/python -m pip check
```

For individual Python commands, substitute `./.venv/bin/python` for `.\.venv\Scripts\python.exe` and use `echo $?` to inspect the exit code. The preparation blocks below use PowerShell syntax; Bash alternatives are provided in the reproduction section.

## Reproduce the held-out metrics

This checks the frozen V3 model against the original data and chronological partitions. The test period has already been evaluated, so further runs are recorded as reproducibility checks. They are not new untouched tests and must not be used to tune the model.

### 1. Prepare the split assignments

The assignment CSV is generated locally and excluded from the repository. If it is missing, recreate it while keeping the original split report:

```powershell
& {
    if (-not (Test-Path "data/processed/split_assignments.csv")) {
        .\.venv\Scripts\python.exe analytics/split_data.py --output data/processed/split_assignments.csv --report data/processed/reproduction-split.json

        if ($LASTEXITCODE -ne 0) {
            throw "Split reconstruction failed."
        }
    }

    $splitReport = Get-Content "evidence/data-split.json" -Raw | ConvertFrom-Json
    $actualHash = (Get-FileHash "data/processed/split_assignments.csv" -Algorithm SHA256).Hash.ToLowerInvariant()

    if ($actualHash -ne $splitReport.assignment_file.sha256) {
        throw "The assignment CSV does not match the original split report."
    }

    Write-Output "Assignment fingerprint: MATCH"
}
```

Stop if reconstruction or verification fails. Use `evidence/data-split.json` for evaluation. The generated `data/processed/reproduction-split.json` records the reconstruction run; it does not replace the original provenance.

The equivalent Bash preparation is:

```bash
(
    set -e
    if [ ! -f data/processed/split_assignments.csv ]; then
        ./.venv/bin/python analytics/split_data.py \
            --output data/processed/split_assignments.csv \
            --report data/processed/reproduction-split.json
    fi
    ./.venv/bin/python - <<'PY'
import hashlib
import json
from pathlib import Path

report = json.loads(Path("evidence/data-split.json").read_text(encoding="utf-8"))
actual = hashlib.sha256(Path("data/processed/split_assignments.csv").read_bytes()).hexdigest()
if actual != report["assignment_file"]["sha256"]:
    raise SystemExit("The assignment CSV does not match the original split report.")
print("Assignment fingerprint: MATCH")
PY
)
```

### 2. Prepare a separate evaluation report

The evaluator checks its output file for previous test-set use. Copy the original report to a fresh output path so it records the previous fingerprint and the reason for repeating the evaluation:

```powershell
& {
    $reportPath = "evidence/test-evaluation-reproduction-local.json"

    if (Test-Path -LiteralPath $reportPath) {
        throw "This output already exists. Preserve it and choose a fresh filename."
    }

    Copy-Item -LiteralPath "evidence/test-evaluation.json" -Destination $reportPath -ErrorAction Stop
}
```

On Bash:

```bash
./.venv/bin/python - <<'PY'
from pathlib import Path

source = Path("evidence/test-evaluation.json")
output = Path("evidence/test-evaluation-reproduction-local.json")
with output.open("xb") as stream:
    stream.write(source.read_bytes())
PY
```

The Bash command refuses to overwrite an existing output. If preparation fails, stop before evaluation. For another intentional repeat, choose a fresh filename in both the preparation and evaluation commands.

### 3. Run the evaluation

On Windows:

```powershell
.\.venv\Scripts\python.exe analytics/evaluate_test.py --report evidence/test-evaluation-reproduction-local.json --repeat-reason "Frozen V3 reproducibility check; no retraining, tuning or model selection."
$LASTEXITCODE
```

On Linux or macOS:

```bash
./.venv/bin/python analytics/evaluate_test.py \
    --report evidence/test-evaluation-reproduction-local.json \
    --repeat-reason "Frozen V3 reproducibility check; no retraining, tuning or model selection."
echo $?
```

The evaluator verifies the source files, assignments, original split report, export evidence and saved model bundle. It reproduces validation metrics before scoring the held-out test, then calculates 1,000 bootstrap resamples. A successful run reports `Held-out test evaluation: PASS` and exits with code `0`.

| Held-out result | Original evaluation |
| --- | ---: |
| Transactions | 88,581 |
| Average precision | 0.533443 |
| ROC-AUC | 0.904685 |
| Alerts at the top-1% budget | 886 |
| True positives / false positives | 777 / 109 |
| False negatives / true negatives | 2,306 / 85,389 |
| Precision at the budget | 87.70% |
| Recall at the budget | 25.20% |

The original result is `evidence/test-evaluation.json`. On 11 October 2026, a frozen-model reproduction passed with exit code `0`. Model identity, average precision, ROC-AUC, Brier score, log loss and the top-1% confusion matrix matched the original. The repeat reason was recorded and the original report fingerprint remained unchanged. That record is `evidence/test-evaluation-reproduction-2026-10-11.json`.

### Source fingerprints

Saved evidence includes SHA-256 fingerprints of analytics source files. Several earlier scripts were recorded with CRLF line endings. We restored those recorded bytes and configured `.gitattributes` to preserve analytics source bytes during checkout. The evidence hashes and model bundles were left unchanged.

## Data inspection and chronological splitting

The original data checks are recorded in `evidence/data-inspection.txt` and `evidence/data-split.json`. For an additional inspection, write to a separate local output:

```powershell
.\.venv\Scripts\python.exe analytics/inspect_data.py --output data/processed/reproduction/data-inspection.txt
$LASTEXITCODE
```

The inspector checks `TransactionID`, `isFraud`, `TransactionAmt`, `TransactionDT` and the identity join key. It requires valid labels, finite numeric amounts and times, unique nonmissing IDs, and no identity references to transactions absent from the input. Transactions without identity records are allowed. Other feature columns are not validated at this stage.

The splitter sorts by `TransactionDT`, using `TransactionID` to make ordering within a timestamp repeatable. It targets the earliest 70% of rows for training, the next 15% for validation and the latest 15% for test.

Rows sharing a timestamp stay together. Each boundary is the eligible timestamp-group end nearest its cumulative target, with the earlier boundary chosen on a tie. At least one timestamp group is reserved for each remaining period, and at least three distinct timestamps are required. The resulting fractions are therefore approximate.

The split checks that:

- Every transaction ID is assigned exactly once.
- All three periods are nonempty.
- The latest training time is earlier than the earliest validation time.
- The latest validation time is earlier than the earliest test time.

Rows are not shuffled or stratified by fraud label. Fraud counts are calculated after membership is fixed; labels do not select the boundaries.

| Original output | Purpose |
| --- | --- |
| `data/processed/split_assignments.csv` | One `TransactionID,split` row per transaction |
| `evidence/data-split.json` | Settings, source fingerprints, partition statistics and integrity results |

The CSV contains membership only. The JSON records SHA-256 fingerprints for both source files and the assignment CSV. Source size and modification time are also checked for changes during a run.

For inspection and splitting, exit code `0` indicates success, `1` indicates a validation/run failure, and `2` indicates invalid CLI arguments or unsafe paths. A failed split can leave an older assignment CSV behind. Downstream stages must require a successful report and matching fingerprints rather than trusting the CSV's presence.

## Automated checks without the dataset

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_inspect_data.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_split_data.py" -v
```

These tests create small synthetic CSVs in temporary folders. They run without a Kaggle download, cloud service or paid API and do not modify `data/raw/`. The split tests cover timestamp ties, coverage, label independence, repeatability after input reordering, report fingerprints, custom fractions and failure handling.

Passing these tests supports the behaviours exercised by the fixtures. The real-data metrics come from the separate evaluation procedure above.

## Modelling method

The dummy baseline, logistic regression and XGBoost experiments reuse the same chronological assignments. Model selection uses validation results.

- Imputers, encoders, scalers and feature-selection decisions are fitted on training rows only.
- Model settings and the review policy are fixed before held-out predictive evaluation.
- Split boundaries are not changed to improve scores or rebalance test labels.
- Identity features use a left join on `TransactionID`, preserving transactions without identity records.
- History-derived features use only information available before the transaction being scored.

The expanded comparison and history ablation produced the first scoring candidate: expanded XGBoost without the four history aggregates, exported as V1. Later tuning produced V2, followed by the native categorical V3 model. The stage records are listed in [Full pipeline](#full-pipeline).

These choices are conditional on the tested feature sets, configurations and validation period. They do not establish that XGBoost is universally better or that other history features would be unhelpful.

## First scoring export (V1, historical)

V1 is retained as a reference for later stages. The original exporter refitted the selected expanded XGBoost configuration on training rows only, using the recorded preprocessing and 300 fixed boosting rounds. It did not refit logistic regression, add the four history aggregates, tune settings or combine training and validation.

Its synthetic export tests can be run with:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_export_scoring_model.py" -v
```

An intentional repeat export needs the source data, verified assignments, original split, matching feature audit and expanded-comparison report. Use fresh destinations:

```powershell
.\.venv\Scripts\python.exe analytics/export_scoring_model.py --bundle data/processed/reproduction/scoring-model-v1 --report data/processed/reproduction/scoring-export.json
$LASTEXITCODE
```

The exporter checks source/split provenance, audit fingerprints, implementation hashes, package versions and fitted preprocessing statistics. It replays validation transactions through the runtime and checks exact preprocessing and save/reload score equality. Validation metrics must match the selected reference, and a fresh process must score a synthetic request before publication.

Existing bundle directories are refused. If the destination already exists, choose another fresh path. A failed verification does not publish the staged bundle; RUNNING or FAIL evidence is not a completed export.

### Packaged V1 artifacts

The repeat-export command above writes under `data/processed/reproduction/`. The historical packaged copy is retained at the paths below:

| Artifact | Purpose |
| --- | --- |
| `src/models/scoring-model-v1/model.ubj` | Saved XGBoost model |
| `src/models/scoring-model-v1/preprocessing.json` | Fitted transformations, category mappings and input schema |
| `src/models/scoring-model-v1/manifest.json` | Model version, fingerprints, environment and verification |
| `src/models/scoring-model-v1/synthetic-request.json` | Standalone smoke-scoring input |
| `evidence/scoring-export.json` | Original export provenance and verification |

### Recorded Windows results

The historical export test run passed **11 tests in 19.904 seconds**. The full-data export recorded PASS and exit code `0`:

| Check | Recorded result |
| --- | --- |
| Training rows | 413,378 |
| Validation rows checked | 88,581 |
| Source fields | 430 |
| Encoded inputs | 2,061 |
| Boosting rounds | 300 |
| Validation AP | 0.517478 |
| Reference compatibility / metrics | PASS / matched |
| Preprocessing / save-reload equality | Exact |
| Maximum score difference | 0.0 |
| Fresh-process synthetic scoring | PASS |
| Held-out test performance | Not evaluated at this stage |

See `evidence/test-scoring-export.md` and `evidence/scoring-export.json`. These are V1 results, not the final V3 evaluation.

### Run the packaged V1 bundle

```powershell
.\.venv\Scripts\python.exe src/fraud_scoring.py --bundle src/models/scoring-model-v1 --input src/models/scoring-model-v1/synthetic-request.json
$LASTEXITCODE
```

The recorded synthetic result was transaction `synthetic-example-001`, score `0.015661943703889847`, model version `258583d029156356795b3a2eb5514d7f3f600aa396ffccd49ec6ea8198d007d3`.

This demonstrates execution, not fraud accuracy. Scores are uncalibrated model outputs used for ranking. The input contract is in `src/README.md`. The offline top-1% budget ranks a complete evaluation partition; it is not a per-request threshold or the deployed queue's admission rule.

## Full pipeline

This table records the analytics stages and their packaged evidence. It is a history of the method, not a command to rerun every script with its defaults. Retraining or repeating selection stages requires fresh output paths and matching downstream references. The frozen-model reproduction procedure above checks the reported final metrics without repeating selection.

| Step | Script | Purpose | Packaged evidence |
| ---: | --- | --- | --- |
| 1 | `inspect_data.py` | Source validation | `evidence/data-inspection.txt`; `evidence/test-data-validation.md` |
| 2 | `split_data.py` | Chronological 70/15/15 partitions | `evidence/data-split.json`; `evidence/test-data-validation.md` |
| 3 | `dummy_baseline.py` | Constant-prior baseline | `evidence/dummy-baseline.json`; `evidence/test-dummy-baseline.md` |
| 4 | `train_logistic.py` | Logistic regression on 12 fields | `evidence/logistic-baseline.json`; `evidence/test-logistic-baseline.md` |
| 5 | `train_xgboost.py` | XGBoost on the same 12 fields | `evidence/xgboost-baseline.json`; `evidence/test-xgboost-baseline.md` |
| 6 | `profile_features.py` | Training-only feature audit | `evidence/feature-audit.json`; `evidence/test-feature-audit.md` |
| 7 | `train_expanded.py` | Matched expanded-feature comparison | `evidence/expanded-comparison.json`; `evidence/test-expanded-comparison.md` |
| 8 | `build_history.py` | Strictly earlier `card1` history | `evidence/history-features.json`; `evidence/test-history-features.md` |
| 9 | `train_history_ablation.py` | History-feature ablation | `evidence/history-ablation.json`; `evidence/test-history-ablation.md` |
| 10 | `export_scoring_model.py` | First scoring bundle, V1 | `evidence/scoring-export.json`; `evidence/test-scoring-export.md` |
| 11 | `train_model_search.py`, `promote_scoring_model.py` | Bounded tuning and V2 promotion | `evidence/model-search.json`; `evidence/scoring-promotion.json` |
| 12 | `train_categorical_search.py`, `export_native_scoring.py` | Native categorical selection and V3 export | `evidence/categorical-search.json`; `evidence/native-scoring-export.json`; `evidence/test-categorical-search.md` |
| 13 | `build_native_validation_queue.py`, `build_investigation_context.py`, `build_template_summaries.py` | Validation queue, scoped evidence and deterministic summaries | `evidence/validation-queue-v3.json`; `evidence/investigation-context.json`; `evidence/template-summaries.json` |
| 14 | `evaluate_test.py` | Held-out predictive evaluation after selection | `evidence/test-evaluation.json`; `evidence/test-data-ai.md`; `evidence/test-evaluation-reproduction-2026-10-11.json` |
| 15 | `plot_confusion_matrix.py` | Figures from saved evaluation counts | `evidence/confusion-matrix-test.png` |

`build_validation_queue.py` produced the earlier V1 queue (`evidence/validation-queue.json` and `evidence/test-validation-queue.md`). `expanded_features.py` is a shared preprocessing module, not a separate pipeline stage.

## Draw the test confusion matrices

To redraw the original test figure into a separate local output:

```powershell
.\.venv\Scripts\python.exe analytics/plot_confusion_matrix.py --report evidence/test-evaluation.json --out data/processed/reproduction/confusion-matrix-test.png
```

The script reads saved evaluation counts, not raw data or labels. It shows the top-1% budget and the fixed 0.5 threshold. Cells are shaded by their share of each actual class because legitimate transactions greatly outnumber fraud. Redrawing this figure does not produce a new model evaluation.

## Known limitations

Chronological separation does not rule out every form of leakage. There is no enforced gap or embargo, and cards or devices are not kept exclusive to one period.

`TransactionDT` is a time delta from an unspecified reference point. The splitter uses relative ordering and does not infer calendar dates.

The dataset's reported labelling procedure includes chargebacks and propagation to linked transactions. Labels are therefore not independently observed outcomes for every transaction. Transaction time alone does not establish when a historical label became available.

The reported 120-day condition raises a possible label-maturation concern. The follow-up available to late transactions is not established here, so this is an unquantified limitation rather than an observed difference in label reliability.

The original expanded experiment retained aggregate metrics rather than model bytes or prediction arrays. The V1 export refitted its selected configuration. Exact save/reload equality applies to that export; matching earlier aggregate metrics does not prove that every earlier prediction was identical.

Masked engineered fields may predict fraud without having interpretable individual meanings. Their availability at a real payment decision time has not been established.

The test intervals use 1,000 IID transaction-row bootstrap resamples. Dependence between related transactions may make them overconfident. They do not capture model-selection uncertainty or drift into later periods.

Artifact hashes detect changes relative to recorded bytes; they do not authenticate an untrusted author. Runtime verification does not establish calibration, production latency, cloud readiness or the usefulness of an investigation agent.

The initial held-out predictive evaluation took place after V3 selection. Earlier integrity checks read source data without using test performance for selection. The 11 October reproduction used the same frozen model and matched the original metrics; it was not a new untouched test.