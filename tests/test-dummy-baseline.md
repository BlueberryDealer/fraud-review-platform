# Constant-prior baseline verification

## Objective and scope

Verify that the baseline fits only the training fraud prevalence, evaluates only
validation labels, reports correct constant-score metrics and rejects inconsistent
input artefacts. This supports data/AI correctness evidence; it does not measure the
effectiveness of a learned fraud model or investigating agent.

**Date (UTC):** 2026-09-13

**Run by:** <Mowli>

## Setup and reproducible command

Run from the repository root after installing `analytics/requirements.txt`. Tests
create small synthetic transaction and identity files in temporary directories and
call the actual splitter and baseline CLI. They require no Kaggle download, API key or
cloud account.

Environment: Windows, Python 3.13.12, pandas 3.0.5 in the project `.venv`.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_dummy_baseline.py -v `
  2>&1 | Tee-Object -FilePath evidence\test-dummy-baseline-unittest.txt
```

POSIX equivalent:

```bash
./.venv/bin/python -m unittest discover -s tests -p test_dummy_baseline.py -v \
  2>&1 | tee evidence/test-dummy-baseline-unittest.txt
```

## Test 1: Offline behaviour on synthetic fixtures

**Objective:** Verify metric correctness, input rejection and provenance checking
without the full dataset.

**Expected result:** All 10 tests pass. For the hand-calculated example with training
labels `[0, 0, 0, 1]` and validation labels `[0, 1]`, the fitted fraud probability is
0.25, AP is 0.5, ROC-AUC is 0.5, Brier score is 0.3125, accuracy is 0.5, recall and F1
are zero, and precision is undefined (`null`) at threshold 0.5.

| Check | Expected result |
| --- | --- |
| Hand-calculated metrics and undefined precision | Exact counts and correct probabilities/metrics |
| Score equal to 0.5 and higher training prevalence | All rows flagged under the explicit `>=` rule |
| Empty, invalid or single-class labels | Explicit rejection |
| Split CLI followed by baseline CLI | PASS with matching input and split-report fingerprints |
| Validation labels changed and split evidence regenerated | Metrics change; fitted model stays identical |
| Test labels changed and split evidence regenerated | Fitted model and validation results stay identical |
| Source or assignment bytes changed | Fingerprint rejection; earlier PASS replaced with FAIL |
| Failed split report or missing input | Rejection with no performance results in the new report |
| Duplicate or unknown assignment ID with refreshed fixture hash | Independent ID checks reject it |
| Report path equals any input path | CLI rejects request and input bytes remain unchanged |

**Actual result:** All 10 test methods reported `ok`.

```text
Ran 10 tests in 12.767s
OK
```

**Artefact paths:** `evidence/test-dummy-baseline-unittest.txt`,
`tests/test_dummy_baseline.py`.

## Test 2: Full-dataset baseline run

**Objective:** Fit the constant-prior baseline on the training partition and record
validation metrics on the full dataset.

**Prerequisites:** both original source CSVs, generated split assignments and a PASS
`evidence/data-split.json` matching their bytes.

**Command:**

```powershell
.\.venv\Scripts\python.exe analytics/dummy_baseline.py
$LASTEXITCODE
```

**Expected result:** exit code `0`, a PASS report at `evidence/dummy-baseline.json`,
the training fraud prevalence as the constant score, validation metrics, and
`test_performance_evaluated: false`.

**Actual result:** `Baseline status: PASS`; exit code `0`.

```text
Verifying recorded inputs and chronological assignments...
Baseline status: PASS
Training fraud probability: 0.03516878
Validation average precision: 0.03434145
Validation ROC-AUC: 0.5000
At threshold 0.5: accuracy 96.57%; recall 0.00%; alerts 0
Precision: undefined (no alerts)
Test performance: not evaluated
```

| Measurement | Recorded result |
| --- | ---: |
| Fitted constant score (training fraud prevalence) | 0.03516878 |
| Validation average precision | 0.03434145 |
| Validation ROC-AUC | 0.5000 |
| Accuracy at threshold 0.5 | 96.57% |
| Recall at threshold 0.5 | 0.00% |
| Alerts raised at threshold 0.5 | 0 |
| Precision at threshold 0.5 | undefined (no alerts) |
| Test performance evaluated | false |

**Artefact path:** `evidence/dummy-baseline.json`.

## Interpretation

The recorded values are those a constant-score classifier must produce, which confirms
the implementation behaves as specified. Average precision equals the positive-class
prevalence of the evaluation set, ROC-AUC is 0.5 by construction because a single
score cannot rank cases, and accuracy is one minus the validation prevalence because
the fitted score of 0.0352 never reaches the 0.5 threshold, so no alerts are raised.

**Validation average precision of 0.03434 is the floor for this project.** Logistic
regression and XGBoost must exceed it on the same partition for any claim of
predictive value. Accuracy is not a usable selection metric here: this model has no
features and no ranking ability, yet scores 96.57%.

Fraud prevalence differs across the chronological partitions — 3.517% in training
against 3.434% in validation, compared with 3.499% across the full dataset. The
comparison floor is therefore the validation-period prevalence rather than the overall
dataset figure. Test-period prevalence remains unmeasured, as required, because the
held-out partition is not evaluated until model selection is complete.

## Limitations

The baseline has no predictive features and no risk-ranking ability. These tests cover
the implemented loading and metric behaviour; they do not prove the absence of all
leakage or validate future model and agent components. The full transaction file is
read and hashed, including test rows, but test labels do not enter fitting or
performance calculations.

Implementation: `analytics/dummy_baseline.py`.