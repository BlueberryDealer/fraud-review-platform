# Matched XGBoost baseline verification

## Objective and scope

Compare XGBoost against the logistic regression experiment on the identical
`transaction_v1` feature set, partitions and alert policy, so that any performance
difference reflects the algorithm rather than differing inputs. The offline tests verify
explicit-zero batching, fixed training-only boosting, compatibility checking against the
existing logistic report and safe report handling.

This is a model comparison checkpoint. It does not evaluate the investigation agent, does
not report held-out test performance and does not establish deployment readiness.

**Date (UTC):** 2026-09-13

**Run by:** Mowli

**Environment:** Windows, Python 3.13.12, xgboost 3.0.5, numpy 2.5.3, pandas 3.0.5,
scipy 1.17.0, scikit-learn 1.8.0, joblib 1.5.3, threadpoolctl 3.6.0. CPU execution,
single thread.

**Feature set:** `transaction_v1`, 573 encoded model inputs, preprocessing fitted on the
training partition only — identical to `evidence/logistic-baseline.json`.

**Model settings:** `binary:logistic`, gbtree, hist tree method, max_depth 4, eta 0.05,
min_child_weight 5, subsample 1.0, colsample_bytree 1.0, lambda 1.0, alpha 0.0,
gamma 0.0, max_bin 256, scale_pos_weight 1.0, seed 2006, base_score 0.035169 (training
prevalence). 300 fixed boosting rounds, no early stopping.

**Alert policy (predeclared, unchanged):** top 1% of the evaluation partition,
`ceil(partition_rows * fraction)`, ties broken by `SHA256('2006:' + TransactionID)`
ascending then ID ascending.

**Comparison reference:** `evidence/logistic-baseline.json`, SHA-256 `467f66a8…9e762`,
run 2026-09-13T13:32:21+00:00, compatibility checks PASS. Logistic metrics are read from
that fingerprint-verified report rather than refitted in this run.

## Test 1: Offline behaviour on synthetic fixtures

**Objective:** Verify batching, training-only fitting, reference compatibility checking
and output protection without the full dataset.

**Setup:** Install `analytics/requirements.txt`, including xgboost 3.0.5. The tests use
temporary synthetic CSVs and call the actual split, logistic and XGBoost CLIs. After
installation they run offline — no Kaggle download, API key or cloud account is needed.

**Command:**

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_train_xgboost.py -v `
  2>&1 | Tee-Object -FilePath evidence\test-xgboost-unittest.txt
```

POSIX equivalent:

```bash
./.venv/bin/python -m unittest discover -s tests -p test_train_xgboost.py -v \
  2>&1 | tee evidence/test-xgboost-unittest.txt
```

**Expected result:** all 8 test methods report `ok` and the runner finishes with `OK`.

| Test | Expected behaviour |
| --- | --- |
| Batched matrix, zeros and reset | Dense blocks reproduce the original values and label order; the iterator resets correctly; XGBoost records every encoded cell, including zeros, as nonmissing. |
| Batched versus full-array prediction | Predictions match exactly on the synthetic case; scoring does not modify the model; all rounds complete. |
| Invalid encoded input | Nonfinite inputs, mismatched label counts and invalid batch size are rejected. |
| Training-only fit | The learner receives training data and training-loss monitoring only, with no validation early stopping. |
| Complete comparison and failed rerun | Compatible experiments produce PASS with a synthetic ranking improvement over the dummy; changed input bytes replace the XGBoost PASS with FAIL and emit no stale metrics. Logistic evidence is preserved. |
| Reference mismatch | Failed or test-evaluated references, and changed features, budget, provenance, preprocessing, package versions, code hashes or missing code hashes, are all rejected. |
| Failed logistic reference | No successful comparison or validation metrics are emitted. |
| Output protection | Input files and the logistic report remain byte-identical when supplied as a prohibited output path. |

**Actual result:** all 8 test methods reported `ok`.

```text
Ran 8 tests in 17.444s
OK
```

**Defect found and fixed during development.** An earlier run exposed a cleanup fault:
invalid iterator arguments raised the intended error, but XGBoost's destructor then
referenced uninitialised base state, producing a secondary error. Initialising that state
before argument validation removed it. The reference check was also tightened to require
all four prior implementation fingerprints rather than accepting an incomplete set. Both
fixes are present in the implementation recorded below.

**Artefact paths:** `evidence/test-xgboost-unittest.txt`, `tests/test_train_xgboost.py`.

## Test 2: Full-dataset training and validation comparison

**Objective:** Fit XGBoost on the training partition and compare validation performance
against the verified logistic reference and the constant-prior baseline under the same
alert policy.

**Prerequisites:** the recorded source CSVs, generated split assignments, a PASS
`evidence/data-split.json` and a compatible `evidence/logistic-baseline.json`. Shared
package versions and implementation bytes must match that reference.

**Command:**

```powershell
.\.venv\Scripts\python.exe analytics/train_xgboost.py
$LASTEXITCODE
```

**Expected result:** exit code `0`, a PASS report at `evidence/xgboost-baseline.json`,
300 completed rounds, validation metrics and a three-way comparison. Test performance
not evaluated.

**Actual result:** `XGBoost status: PASS`; exit code `0`; 300 of 300 rounds completed.
Preprocessing took 3.38s; matrix construction and fitting took 61.49s. These timings
have a different scope from the logistic pipeline-fit duration and are not directly
comparable.

```text
Training XGBoost: 413,378 rows, 573 encoded features, 300 fixed rounds...
[0]     train-logloss:0.14870
[50]    train-logloss:0.12631
[100]   train-logloss:0.12392
[150]   train-logloss:0.12223
[200]   train-logloss:0.12114
[250]   train-logloss:0.12016
[299]   train-logloss:0.11938
```

Periodic log-loss output is training progress, not validation performance.

### Aggregate validation metrics

| Metric | Constant prior | Logistic | XGBoost |
| --- | ---: | ---: | ---: |
| Average precision | 0.034341 | 0.192049 | 0.218413 |
| ROC-AUC | 0.500000 | 0.765627 | 0.792865 |
| Brier score | 0.033163 | 0.030253 | 0.029786 |
| Log loss | 0.149534 | 0.128557 | 0.124326 |

XGBoost minus logistic average precision: **+0.026364**.

### At the predeclared top 1% alert budget (886 alerts)

| Metric | Constant prior | Logistic | XGBoost |
| --- | ---: | ---: | ---: |
| Precision | 3.61% | 43.12% | 41.42% |
| Recall | 1.05% | 12.56% | 12.06% |
| True positives | 32 | 382 | 367 |
| False positives | 854 | 504 | 519 |
| False negatives | 3,010 | 2,660 | 2,675 |
| True negatives | 84,685 | 85,035 | 85,020 |

XGBoost minus logistic true positives at budget: **−15**.

### At the fixed 0.5 threshold

| Metric | Constant prior | Logistic | XGBoost |
| --- | ---: | ---: | ---: |
| Alerts raised | 0 | 103 | 44 |
| Precision | undefined | 54.37% | 77.27% |
| Recall | 0.00% | 1.84% | 1.12% |
| True positives | 0 | 56 | 34 |

**Artefact path:** `evidence/xgboost-baseline.json`.

## Interpretation

XGBoost improves on logistic regression across every aggregate measure: average
precision by 0.026364, ROC-AUC by 0.027, with lower Brier score and log loss.

At the predeclared operating point the ordering reverses. Holding the review budget at
886 validation alerts, XGBoost surfaces 367 fraudulent transactions against logistic's
382 — 15 fewer frauds and 15 more false alerts for identical analyst workload. Budget
precision is lower by 1.69 percentage points and recall by 0.49 percentage points.

These findings are compatible rather than contradictory. Average precision summarises
ranking quality across all score levels, whereas the budget metric evaluates one
selected set. The prespecified aggregate metric favours XGBoost; the operational budget
metrics favour logistic regression in this validation period. **The alert budget must
not be changed after seeing these results in order to favour a model.**

Aggregate metrics do not identify which specific cases the two models agree or disagree
on. No claim is made that either model's caught cases contain the other's.

At the 0.5 threshold XGBoost reaches 77.27% precision, but from only 44 alerts against
logistic's 103. That is a smaller alert set, not an equal-workload comparison, and a
threshold fixed at 0.5 is not meaningful under this class distribution.

Both models remain far above the constant-prior floor of 0.034341 average precision and
32 true positives at the same budget, so `transaction_v1` carries substantial usable
signal under either algorithm.

## Evidence checks

The XGBoost confusion totals, accuracy, precision, recall, F1, the average precision
difference and the budget true-positive difference all reconcile arithmetically. Recorded
source, assignment and split-report fingerprints, feature definitions and preprocessing
statistics match the earlier evidence. The reference identifies the logistic run at
2026-09-13T13:32:21+00:00 with compatibility checks PASS. The recorded implementation
hash corresponds to the committed source with Windows CRLF line endings.

These checks establish internal consistency between the reports and the code. They are
not an independent replication from original dataset bytes.

## Limitations

One prespecified configuration was run per model family. This is not an exhaustive or
equally budgeted tuning study, and no validation early stopping, resampling, class
weighting or probability calibration was applied.

The comparison reuses the `transaction_v1` encoding, in which each categorical field
retains at most 128 categories with a 25-observation minimum in training. `card1` has
12,242 distinct training categories, so the overwhelming majority are represented only
through the fitted infrequent group. This constraint applies equally to both models,
which is what makes the comparison fair, but it also limits the representation available
to a tree ensemble. Expanded-feature experiments must be reported separately with
matched inputs on both sides.

Encoded values are cast to float32 for XGBoost; logistic regression uses its existing
numeric precision. Dense batches preserve observed zeros, and the quantised training
matrix still occupies memory. The tests verify bounded dense input blocks, not a
full-data peak-memory measurement.

Lower Brier score and log loss do not by themselves establish calibrated probabilities.
Decreasing training loss does not establish the absence of overfitting. No uncertainty
interval or claim of statistical superiority is made for the 15-case budget difference;
a resampling-based interval is required before any such claim.

Both models still miss most labelled fraud at this budget with this feature set. Neither
is established as ready for deployment, and final test performance remains unmeasured.
Any conclusion about model superiority is conditional on this feature set, this
configuration and this validation period.

Results are measured against the dataset's `isFraud` labels, whose construction and
maturation limitations are recorded in `analytics/README.md` and apply unchanged.

## Artefacts

- Implementation: `analytics/train_xgboost.py`, SHA-256 `691b6d49…b139`
- Tests: `tests/test_train_xgboost.py`
- Shared loader, preprocessing and metrics: `analytics/train_logistic.py`
- Protocol and commands: `analytics/README.md`
- Run evidence: `evidence/xgboost-baseline.json`
- Comparison reference: `evidence/logistic-baseline.json`