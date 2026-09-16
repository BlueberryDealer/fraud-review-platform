# Training-only feature audit verification

## Objective and scope

Verify that the expansion audit derives its statistics and feature decisions from
training feature values only, accounts for unmatched identity records, and distinguishes
invalid values from genuine missingness. Then profile every transaction and identity
column not already used by `transaction_v1` to establish which are viable candidates for
an expanded feature set.

Audit completion is not evidence that a candidate improves model performance or is
available at scoring time.

**Date (UTC):** 2026-09-13

**Run by:** Mowli

**Environment:** Windows, Python 3.13.12, pandas 3.0.5 in the project `.venv`.

## Test 1: Offline behaviour on synthetic fixtures

**Objective:** Verify training-only statistics, identity population handling, invalid
value detection and output protection without the full dataset.

**Setup:** The tests need pandas and the Python standard library. They create temporary
synthetic CSVs and call the actual split and audit scripts. No cloud access, API key or
Kaggle download is needed. Run from the repository root.

**Command:**

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_profile_features.py -v `
  2>&1 | Tee-Object -FilePath evidence\test-feature-audit-unittest.txt
```

POSIX equivalent:

```bash
./.venv/bin/python -m unittest discover -s tests -p test_profile_features.py -v \
  2>&1 | tee evidence/test-feature-audit-unittest.txt
```

**Expected result:** all 10 test methods report `ok` and the runner finishes with `OK`.

| Test | Expected result |
| --- | --- |
| Identity missingness and constant observed values | Missing source records plus missing supplied values use the full training population; constant observed values with missingness remain a candidate. |
| All-missing versus fully constant | Correctly distinguish all-missing, complete-constant and varying training columns. |
| Invalid numeric values | Malformed and infinite values are counted separately from missing values; valid negative masked values are not rejected solely for their sign. |
| Category count cap | Beyond the cap, report a lower bound and no false exact count; category values are not exported. |
| Candidate roles | Targets, transaction IDs, time and current baseline fields do not enter the expansion profile; opaque features retain broad group names. |
| Complete CLI profile | Exact training counts, identity coverage and feature decisions for the synthetic fixture. |
| Held-out and label independence | Changing held-out feature values and all fraud labels leaves feature statistics and decisions unchanged after source and split evidence is regenerated. |
| Invalid candidate review | The audit completes but explicitly flags invalid candidate values for review. |
| Changed-source failure | A fingerprint mismatch replaces the previous PASS with a FAIL report without old feature results. |
| Protected output paths | Report paths cannot overwrite input bytes. |

**Actual result:** all 10 test methods reported `ok`.

```text
Ran 10 tests in 7.049s
OK
```

These are synthetic checks, not an audit of IEEE-CIS feature values. The
label-independence fixture preserves valid binary classes because the integrity loader
also validates development labels; those labels do not determine the audit's feature
decisions.

**Artefact paths:** `evidence/test-feature-audit-unittest.txt`,
`tests/test_profile_features.py`.

## Test 2: Full-dataset audit run

**Objective:** Profile all expansion candidates on the training partition and record
per-column decisions.

**Prerequisites:** the recorded source CSVs, generated split assignments and a PASS
`evidence/data-split.json` matching their bytes.

**Command:**

```powershell
.\.venv\Scripts\python.exe analytics/profile_features.py
$LASTEXITCODE
```

**Expected result:** exit code `0` and PASS at `evidence/feature-audit.json`, with the
recorded training transaction count. The report must state no model fit, no label
associations and no held-out feature statistics. PASS does not approve all fields:
`feature_review_required` and the per-feature decisions must be inspected. Missingness,
invalid-value and candidate counts come from the run; no full-data outcome is asserted
in advance.

**Actual result:** `Feature audit: PASS`; exit code `0`; recorded at
2026-09-13T17:34:52+00:00. `feature_review_required: false`.

```text
Verifying existing source and split fingerprints...
Profiling transaction expansion candidates on training rows...
Profiling identity expansion candidates on training rows...
Feature audit: PASS
Training transactions: 413,378
Training identity coverage: 26.59%
Expansion columns profiled: 419
  candidate: 418
  exclude_constant_in_training: 1
Invalid numeric values need review: False
No model fitted; no test performance evaluated.
```

**Artefact path:** `evidence/feature-audit.json`.

## Full-data findings

The audit profiles **419 additional source columns** using **413,378 training
transactions**. All 419 per-feature count and missing-fraction relationships, group
totals and the overall decision counts reconcile. The recorded source and split
fingerprints match the earlier evidence, and the audit script hash matches the committed
source with Windows CRLF endings.

### Decisions by group

| Group | Candidate columns | Excluded columns |
| --- | ---: | ---: |
| C | 14 | 0 |
| D | 15 | 0 |
| V | 338 | 1 |
| M | 9 | 0 |
| Distance | 2 | 0 |
| Numerical identity `id_01`–`id_11` | 11 | 0 |
| Categorical identity `id_12`–`id_38` | 27 | 0 |
| Device fields | 2 | 0 |
| **Total** | **418** | **1** |

The only excluded field is **V107**: its value is 1 for every training row, with no
missing values, so it provides no variation for this training population.

No candidate numeric field has a recorded invalid value. No column is all missing in
training, and no categorical cardinality count reached its cap.

### Prospective expansion size

The remaining candidates comprise **380 numerical** and **38 categorical** additional
fields under the proposed type policy. Together with the original 12 source features
these would form a **430-source-column** expansion before encoding or adding missingness
indicators. This is a prospective feature-set definition, not a completed training
experiment or a claim of predictive usefulness. The existing 128-category cap and
encoding policy cannot be carried over unchanged at this width, so encoding strategy and
dimensionality control must be specified before the expansion experiment.

### Identity coverage

Training identity coverage is **109,911 / 413,378 = 26.5885%**. The remaining **303,467**
training transactions have no identity row and must remain in the modelling population.

This training-specific coverage differs from the 24.42% figure recorded for the complete
labelled dataset because the denominators and periods differ. Per-partition identity
coverage is not computed by this audit and should be measured before the expansion
experiment: if availability differs materially between the training, validation and test
periods, that affects how far identity-derived features can be relied on at evaluation
and how missingness indicators should be designed.

### Sparsity

Some fields are very sparse. `D7` is missing for **386,632** training transactions
(93.5299%). `id_24` is missing for **409,769** (99.1269%), including rows with no
identity record, and has 3,609 observed values across 10 categories. `DeviceInfo` has
1,546 observed training categories and is missing for 77.8987% of training transactions.

High missingness alone does not establish that a field is useless, and a missing identity
record does not itself indicate fraud. Missingness handling and categorical encoding must
be specified before expanded training.

## Limitations

PASS means the audit completed. Per-column decisions and `feature_review_required` must
be inspected before any candidate is used. Candidate status does not imply that a column
is predictive, available at decision time, or free of leakage.

The report confirms no held-out feature profiling, no label-association calculation, no
model fit and no test-performance evaluation. Correlation, redundancy, decision-time
availability and incremental predictive value remain unmeasured; candidate counts must
not be described as counts of useful predictors.

The audit does not measure label correlations, feature importance, incremental model
performance, causal effects or all possible leakage. Identity group roles are proposed
encoding treatments, not decoded individual meanings. Masked C, D and V groups receive no
newly inferred semantic mappings.

Training-specific exclusions do not establish that a column is constant or missing
throughout the dataset timeline. A column constant in training may vary later.

## Artefacts

- Implementation: `analytics/profile_features.py`
- Tests: `tests/test_profile_features.py`
- Method: `analytics/README.md`
- Full-run evidence: `evidence/feature-audit.json`