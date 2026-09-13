# Logistic regression baseline verification

## Objective and scope

Verify that the `transaction_v1` logistic-regression experiment fits preprocessing and
model parameters on the training partition only, evaluates on validation labels only,
and produces a ranking that exceeds the constant-prior floor under a fixed alert
budget. This is a model-comparison checkpoint; it does not evaluate the investigation
agent and does not report held-out test performance.

**Date (UTC):** 2026-09-13

**Run by:** <Mowli>

**Environment:** Windows, Python 3.13.12, pandas 3.0.5 in the project `.venv`.

**Feature set:** `transaction_v1` — one amount feature (`log1p_TransactionAmt`) and 11
categorical fields, as defined in `data/DATA_DICTIONARY.md`, producing 573 encoded model
inputs. Identity, C/D/V/M groups, calculated history and label-derived history are
excluded at this stage.

**Library versions:** numpy 2.5.3, scipy 1.17.0, scikit-learn 1.8.0, joblib 1.5.3,
threadpoolctl 3.6.0. Numerical library threads pinned to 1.

**Model settings:** lbfgs solver, L2 regularisation, C = 1.0, no class weighting,
max_iter 1000, tol 1e-4.

**Alert policy (predeclared):** top 1% of the evaluation partition,
`ceil(partition_rows * fraction)`, ties broken by `SHA256('2006:' + TransactionID)`
ascending then ID ascending. This is a simulated offline review budget, not measured
staffing capacity.

## Test 1: Offline behaviour on synthetic fixtures

**Objective:** Verify leakage controls, preprocessing scope, metric correctness and
input rejection without the full dataset.

**Command:**

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_train_logistic.py -v `
  2>&1 | Tee-Object -FilePath evidence\test-logistic-unittest.txt
```

POSIX equivalent:

```bash
./.venv/bin/python -m unittest discover -s tests -p test_train_logistic.py -v \
  2>&1 | tee evidence/test-logistic-unittest.txt
```

**Expected result:** all 10 test methods report `ok` and the runner finishes with `OK`.

**Actual result:** all 10 test methods reported `ok`.

```text
Ran 10 tests in 9.995s
OK
```

| Test method | Behaviour exercised | Actual result |
| --- | --- | --- |
| `test_end_to_end_cli_learns_signal_and_failed_rerun_replaces_pass` | End-to-end CLI run recovers injected signal; a failed rerun replaces a prior PASS report. | PASS |
| `test_report_cannot_overwrite_inputs` | Reject a report destination pointing at any input file. | PASS |
| `test_test_only_changes_leave_all_development_data_unchanged` | Changes confined to the test partition do not alter development results. | PASS |
| `test_validation_and_test_changes_cannot_affect_training` | Validation and test rows cannot influence fitted parameters. | PASS |
| `test_bad_amount_rejected_and_missing_category_cannot_collide` | Reject invalid amounts; the missing-value token cannot collide with a real category. | PASS |
| `test_budget_ties_are_repeatable_after_row_reordering` | Equal-score ties at the alert budget resolve repeatably after input reordering. | PASS |
| `test_metrics_against_hand_calculated_ranking` | Reported metrics match a hand-calculated ranking. | PASS |
| `test_nonconvergence_is_rejected` | A non-converged fit is rejected rather than reported. | PASS |
| `test_preprocessing_statistics_and_categories_are_training_only` | Imputation statistics, scaling and category sets derive from training rows only. | PASS |
| `test_target_id_time_and_extra_columns_cannot_become_features` | `isFraud`, `TransactionID`, `TransactionDT`, `split` and unexpected columns cannot enter the feature matrix. | PASS |

**Artefact paths:** `evidence/test-logistic-unittest.txt`, `tests/test_train_logistic.py`.

## Test 2: Full-dataset training and validation run

**Objective:** Fit `transaction_v1` logistic regression on the training partition and
compare validation ranking performance against the constant-prior baseline under an
identical alert budget.

**Prerequisites:** both original source CSVs, generated split assignments and a PASS
`evidence/data-split.json` matching their bytes.

**Command:**

```powershell
.\.venv\Scripts\python.exe analytics/train_logistic.py
$LASTEXITCODE
```

**Expected result:** exit code `0`, a PASS report at `evidence/logistic-baseline.json`,
recorded convergence, validation metrics, and a dummy comparison under the same alert
policy. Test performance not evaluated.

**Actual result:** `Logistic status: PASS`; exit code `0`; converged in 71 iterations.

```text
Verifying split fingerprints and loading transaction_v1 features...
Training on 413,378 rows; validation has 88,581 rows.
Fitting training-only preprocessing and logistic regression...
Logistic status: PASS
Converged in 71 iterations; fit 4.26s.
Logistic: validation AP 0.192049; ROC-AUC 0.765627
  Top 1%: 886 alerts; precision 43.12%; recall 12.56%
Dummy: validation AP 0.034341; ROC-AUC 0.500000
  Top 1%: 886 alerts; precision 3.61%; recall 1.05%
Test performance: not evaluated
```

| Measurement | Logistic | Constant-prior baseline |
| --- | ---: | ---: |
| Validation average precision | 0.192049 | 0.034341 |
| Validation ROC-AUC | 0.765627 | 0.500000 |
| Brier score | 0.030253 | 0.033163 |
| Log loss | 0.128557 | 0.149534 |
| Convergence | 71 iterations, 4.26s fit | not applicable |
| Test performance evaluated | false | false |

Difference in average precision: **0.157708**.

At the predeclared top 1% alert budget (886 alerts in both cases):

| Measurement | Logistic | Constant-prior baseline |
| --- | ---: | ---: |
| Precision | 43.12% | 3.61% |
| Recall | 12.56% | 1.05% |
| F1 | 0.194501 | 0.016293 |
| True positives | 382 | 32 |
| False positives | 504 | 854 |
| False negatives | 2,660 | 3,010 |
| True negatives | 85,035 | 84,685 |

At the fixed 0.5 threshold, for contrast:

| Measurement | Logistic | Constant-prior baseline |
| --- | ---: | ---: |
| Alerts raised | 103 | 0 |
| Precision | 54.37% | undefined |
| Recall | 1.84% | 0.00% |
| True positives | 56 | 0 |

| Partition | Rows | Fraud rows | Fraud rate |
| --- | ---: | ---: | ---: |
| Training | 413,378 | 14,538 | 3.517% |
| Validation | 88,581 | 3,042 | 3.434% |

**Artefact path:** `evidence/logistic-baseline.json`.

## Interpretation

The logistic model clears the constant-prior floor by a wide margin. Validation average
precision of 0.192 is approximately 5.6 times the floor of 0.0343 established in
`evidence/dummy-baseline.md`, and ROC-AUC of 0.766 confirms genuine ranking ability
where the baseline is 0.5 by construction.

The alert-budget comparison is the operationally meaningful result. Holding the review
capacity fixed at 886 validation alerts, the logistic ranking surfaces 382
fraudulent transactions against 32 for the baseline — a precision improvement
from 3.61% to 43.12% at identical analyst workload. Recall at that budget is 12.56%,
so the majority of validation fraud still falls outside the top 1%; raising the budget
trades precision for coverage, and the threshold is selected on validation data only.

The fixed 0.5 threshold illustrates why the budget policy is the operationally relevant
framing. At that threshold the logistic model raises only 103 alerts across 88,581
validation transactions, achieving 54.37% precision but 1.84% recall, while the
constant-prior baseline raises none at all because its single score of 0.0352 never
reaches 0.5. A threshold fixed at 0.5 is not meaningful under this class distribution.

Calibration also improves without any calibration step: Brier score falls from 0.033163
to 0.030253 and log loss from 0.149534 to 0.128557.

These results establish that `transaction_v1` carries usable signal. They do not
establish that logistic regression is the selected model. XGBoost must be compared on
the same feature set before any algorithm claim is made, so that algorithm and feature
differences are not confounded.

## Limitations

Performance is reported on the validation partition only. The held-out test partition
remains unevaluated until model settings and the scoring threshold are fixed.

The categorical encoding retains at most 128 categories per source field with a
25-observation minimum in training, giving 573 encoded inputs in total. `card1` has
12,242 distinct training categories, so the overwhelming majority are represented only
through the fitted infrequent-value group rather than individually. This restriction is
a property of the `transaction_v1` experiment rather than of the source data, and
expanded-feature experiments must be reported separately with matched inputs.

Unseen categories appear in validation at low but nonzero rates: 967 rows for `card1`,
17 for `addr1`, 9 for `card5`, 5 for `addr2` and 4 for `card3`. These are mapped to the
fitted infrequent group where present and otherwise receive an all-zero encoding, so
cold-start cases are handled but carry no learned signal.

No resampling, class weighting, hyperparameter tuning or probability calibration was
applied in this first experiment.

The top-1% selection is an offline ranking over the whole validation partition, not a
simulation of daily online review capacity. The baseline's budget results depend on the
fixed tie policy, since its scores contain no ranking signal.

Only aggregate evidence is saved at this stage; no deployment model artefact or
per-transaction prediction export is produced.

Excluded groups — identity features, C/D/V/M columns, calculated history and
label-derived history — are not claimed to be unusable. Their exclusion defines this
first experiment.

Results are measured against the dataset's `isFraud` labels, which the competition host
describes as partly propagated across linked entities and subject to a 120-day
reporting condition. Limitations carried forward from `analytics/README.md` apply
unchanged.

## Provenance

| Item | Value |
| --- | --- |
| `train_transaction.csv` | 683,351,067 bytes, SHA-256 `3a5c83ab…d642` |
| `train_identity.csv` | 26,529,680 bytes, SHA-256 `b63c725d…c37c` |
| `split_assignments.csv` | 8,621,904 bytes, SHA-256 `8db1f7d0…d504e` |
| Split report SHA-256 | `55c7107d…305a7` |
| Split run time (UTC) | 2026-09-13T07:44:35+00:00 |
| Fingerprint and partition integrity | PASS |

Implementation SHA-256: `train_logistic.py` `76cda290…1aeb`, `dummy_baseline.py`
`f42c2d10…dab45`, `split_data.py` `056f0134…e2669`, `inspect_data.py` `d3b166b0…1a62a`.

Full values are recorded in `evidence/logistic-baseline.json`.

Implementation: `analytics/train_logistic.py`.