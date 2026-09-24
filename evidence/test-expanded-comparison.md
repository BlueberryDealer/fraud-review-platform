# Expanded model comparison verification

## Objective and scope

Verify the shared feature expansion, exact identity join, training-only preprocessing
and matched logistic/XGBoost comparison, then measure whether the audited expansion
improves detection against the `transaction_v1` baselines at the same alert budget.
Check that failed runs cannot remain labelled as successful comparisons.

This is a model comparison checkpoint. It does not report held-out test performance,
does not establish calibration or statistical significance, and does not evaluate the
investigation agent or any cloud behaviour.

**Date (UTC):** 2026-09-13

**Run by:** Mowli

**Environment:** Windows, Python 3.13.12, pandas 3.0.5, numpy 2.5.3, scikit-learn 1.8.0,
xgboost 3.0.5. One numerical thread.

**Feature set:** `audited_expansion_v1` — 430 source features (the original 12 plus the
418 retained audit candidates, `V107` excluded), producing 2,061 encoded inputs.

## Test 1: Offline behaviour on synthetic fixtures

**Objective:** Verify preprocessing arithmetic, join correctness, held-out isolation,
audit and reference validation, and failure handling without the full dataset.

**Setup:** The suite creates small CSV fixtures in temporary directories and runs the
real split, logistic baseline, XGBoost baseline, audit and expanded comparison entry
points. With dependencies installed it needs no Kaggle download, API key or cloud
connection. The fixture contains 240 transactions — 168 training, 36 validation and 36
test rows. Test-only `C1` values are deliberately malformed and must never reach
expanded feature conversion. The fixture audit excludes a deliberately constant `V107`.
Labels and `C1` carry an artificial signal, so fixture performance is not representative
of IEEE-CIS.

**Command:**

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_train_expanded.py -v `
  2>&1 | Tee-Object -FilePath evidence\test-expanded-unittest.txt
```

POSIX equivalent:

```bash
./.venv/bin/python -m unittest discover -s tests -p test_train_expanded.py -v \
  2>&1 | tee evidence/test-expanded-unittest.txt
```

**Expected result:** all 13 test methods pass.

| Check | Expected outcome |
| --- | --- |
| Hand-calculated preprocessing | Correct training medians, mean and scale, missingness and identity indicators; multi-batch CSR equals the hand-calculated values. |
| Frozen preprocessing | Validation outliers, missingness and unseen categories cannot change fitted statistics, vocabulary or generated feature count. Unknown categories use a fitted infrequent group when one exists. |
| Numeric parsing | Signed-log compression preserves sign; genuine missing values remain missing; malformed tokens, infinities and negative amounts are rejected. |
| Explicit zeros | Dense XGBoost batches retain encoded zeros as finite observed values. |
| Nonconvergence | A logistic convergence warning fails the fit. |
| Complete comparison and failed rerun | Both expanded models learn the deliberate synthetic signal, use the same validation size and alert budget, and preserve earlier reports. A changed assignment file replaces a previous PASS with a fresh FAIL. |
| Identity left join | Exact string IDs, including leading zeros, align correctly despite reversed identity rows. Transactions without identity records remain in the population with appropriate missingness. |
| Held-out isolation | Changed validation and test features and labels cannot alter training arrays or training vocabularies. Validation-only category values remain unseen. |
| Source row reordering | Identical ID-aligned arrays and canonical vocabularies after source row reversal. |
| Audit validation | Changed roles, inconsistent exclusions, unresolved reviews, stale implementation hashes and target injection are rejected. |
| Reference validation | Changed alert policies, provenance, evaluation scope and baseline parameters are rejected. |
| Output protection | Source CSVs, the audit and earlier model reports cannot be overwritten through the report argument. |
| Second-model failure | A simulated XGBoost allocation failure preserves the completed logistic result but marks the overall report FAIL. Both fit calls receive the same encoded training array and target object. |

**Actual result:** all 13 tests passed, including real model fitting and subprocess CLI
execution on the synthetic fixture.

```text
Ran 13 tests in 10.583s
OK
```

During development an initial fixture assignment was corrected to preserve the fraud
label column's string dtype before this successful run.

**Artefact paths:** `evidence/test-expanded-unittest.txt`, `tests/test_train_expanded.py`.

## Test 2: Full-dataset expanded comparison

**Objective:** Fit both expanded models on the training partition and compare validation
performance against the two `transaction_v1` baselines under the same alert policy.

**Prerequisites:** the recorded source CSVs, split assignments, feature audit and both
baseline reports.

**Command:**

```powershell
.\.venv\Scripts\python.exe analytics/train_expanded.py
$LASTEXITCODE
```

**Expected result:** exit code `0` and a schema-1 PASS report at
`evidence/expanded-comparison.json`, with two completed models, validation-only metrics
and source, reference and implementation fingerprints. Structural expectations are 430
raw input features, 413,378 training rows, 88,581 validation rows and 886 alerts under
the 1% policy. No expected AP, ROC-AUC or fraud-capture improvement is asserted in
advance.

**Actual result:** `Expanded comparison: PASS`; exit code `0`. Run start
2026-09-13T18:22:38+00:00, finish 2026-09-13T18:32:47+00:00.

```text
Loading train features in 4,096-row batches...
Loading validation features in 4,096-row batches...
Preparing 430 source features using training rows only...
Encoded features: 2,061; train + validation CSR: 3.34 GiB (not peak RAM).
Fitting expanded logistic regression (maximum 1,000 iterations; one numerical thread)...
Logistic completed; validation AP 0.489589.
Fitting expanded XGBoost (300 fixed rounds; one numerical thread)...
[0]     train-logloss:0.14251
[50]    train-logloss:0.09699
[100]   train-logloss:0.09073
[150]   train-logloss:0.08747
[200]   train-logloss:0.08500
[250]   train-logloss:0.08317
[299]   train-logloss:0.08185
Expanded comparison: PASS
Test performance: not evaluated
```

### Encoded feature composition

| Component | Count |
| --- | ---: |
| Numeric values | 381 |
| Numeric missingness indicators | 324 |
| Identity-presence indicator | 1 |
| One-hot categorical columns | 1,355 |
| **Total encoded inputs** | **2,061** |

The 430 selected raw features match the retained training-audit candidates plus the
original twelve, with `V107` excluded. All recorded numeric fit statistics are finite
with positive scales, and the missingness-indicator list agrees with the training audit.

### Identity coverage by partition

| Partition | Rows with identity record | Rows | Coverage |
| --- | ---: | ---: | ---: |
| Training | 109,911 | 413,378 | 26.59% |
| Validation | 15,654 | 88,581 | 17.67% |

Unmatched transactions are preserved in both partitions.

### Validation results

| Model | Completion | AP | ROC-AUC | TP / FP at budget | Precision | Recall |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Logistic `transaction_v1` (reference) | — | 0.192049 | 0.765627 | 382 / 504 | 43.12% | 12.56% |
| XGBoost `transaction_v1` (reference) | — | 0.218413 | 0.792865 | 367 / 519 | 41.42% | 12.06% |
| Logistic expanded | Converged, 620 iterations | 0.489589 | 0.872727 | 763 / 123 | 86.12% | 25.08% |
| XGBoost expanded | 300 completed rounds | 0.517478 | 0.890099 | 778 / 108 | 87.81% | 25.58% |

All four conditions select exactly 886 alerts from the same 88,581 validation
transactions, which contain 3,042 labelled frauds. Reported confusion counts reconcile
with the population; accuracy, precision, recall and F1 reconcile with those counts for
every reported condition and both alert policies, and the comparison differences
reconcile.

### Resource usage

Total recorded elapsed time 609 seconds: loading 104.88s, shared preprocessing 29.76s,
logistic fitting 222.99s, XGBoost matrix construction plus fitting 247.58s. These
subtimings do not cover every part of the run. The combined encoded arrays occupy
3.3445 GiB, which is not peak process memory.

**Artefact path:** `evidence/expanded-comparison.json`.

## Interpretation

The audited expansion improves detection substantially under both metric families.
Expanded XGBoost reaches validation AP 0.517478 against 0.218413 for its
`transaction_v1` counterpart, and at the fixed 886-alert budget captures 778 frauds
against 367 — more than double the fraud found for identical analyst workload, with
precision rising from 41.42% to 87.81%.

The disagreement observed in the `transaction_v1` comparison does not recur. There,
XGBoost led on aggregate metrics while logistic led at the budget. In the expanded
comparison XGBoost leads on AP, ROC-AUC and budget capture simultaneously, so aggregate
and operational measures agree on ordering.

The margin between the two expanded models is much smaller than the margin from the
expansion itself: 15 additional frauds captured between expanded XGBoost and expanded
logistic, against roughly 400 additional frauds from expanding the feature set under
either algorithm. Feature availability dominates algorithm choice in this experiment.

At threshold 0.5 the ordering is not uniform — expanded logistic has higher recall and a
larger alert volume — so no claim is made that XGBoost wins every metric.

The 1% XGBoost queue still misses 2,264 labelled frauds, so recall at this budget
remains 25.58%. Raising the budget trades precision for coverage and must be decided on
validation data only.

## Limitations

### Provenance of the improvement

The gain is driven by the competition-supplied engineered features, principally the V, C
and D groups, whose computation rules are not published. Two specific concerns follow.

The host describes C columns as counts of entities associated with the payment card,
such as how many addresses are linked to it, and describes the labelling rule as
propagating a reported chargeback forward to transactions linked by user account, email
address or billing address. The C group may therefore partly encode the same linkage
structure that assigned the labels. This is a mechanism by which measured performance
could overstate real-world detection. It is not established here, and it cannot be
quantified without independently observed outcomes.

The D group is a timedelta family computed by the data provider under an unknown cutoff
rule. Our own history features are held to a strict rule that only information available
before the scored transaction may be used; the supplied engineered features are held to
no rule we can verify. This asymmetry should be read alongside the headline improvement.

Availability of all competition-supplied engineered features at a real scoring instant
remains unestablished.

### Feature availability drift

Identity coverage falls from 26.59% in training to 17.67% in validation. The expanded
models therefore observe identity-derived values roughly a third less often at
evaluation than during fitting, and per-partition coverage should be recorded alongside
any test-period result.

### Statistical and methodological limits

No uncertainty interval is computed for any difference reported here. Statistical
significance is not established, for the 15-case margin between expanded models or for
the larger expansion effect. Probability calibration is not assessed. Decreasing
training log loss does not establish the absence of overfitting.

Results are validation-only. Held-out test performance is not evaluated, and
generalisation to the test period is not established. One configuration per model family
was run; this is not an equally budgeted tuning study.

No transaction history, prior-fraud history, target encoding, calendar date or verified
customer identifier is introduced in this experiment. Engineered history features are a
separate subsequent change, deliberately held back so its effect can be distinguished
from the effect of the audited expansion.

A RUNNING or FAIL report is not an accepted complete comparison; the recorded error and
any completed intermediate model result are retained for diagnosis.

This suite does not measure full-scale memory headroom, real-world feature availability,
leakage within competition-supplied engineered values, or the superiority of a model
family. No cloud or investigation-agent behaviour is evaluated here.

## Artefacts

- Implementation: `analytics/expanded_features.py`, `analytics/train_expanded.py`
- Automated checks: `tests/test_train_expanded.py`
- Method: `analytics/README.md`; field definitions: `data/DATA_DICTIONARY.md`
- Run evidence: `evidence/expanded-comparison.json`
- Comparison references: `evidence/logistic-baseline.json`,
  `evidence/xgboost-baseline.json`, `evidence/feature-audit.json`