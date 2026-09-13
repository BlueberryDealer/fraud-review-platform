# Data and AI test evidence

**Milestone:** Initial dataset validation.

**Result:** PASS for the checks recorded below. Fraud-model and investigation-agent effectiveness have not yet been evaluated.

**Date (UTC):** 2026-09-13.

**Result source:** Windows PowerShell output supplied by the project member. The recorded commands can be rerun; these results are from the member's Windows run, not the assistant's separate synthetic test run.

## Environment and setup

- Run commands from the repository root.
- Windows with Python 3.13.12 and pandas 3.0.5 in the project `.venv`.
- Dependencies: `analytics/requirements.txt`.
- Inspector: `analytics/inspect_data.py`.
- Automated tests: `tests/test_inspect_data.py`.
- Full-data inspection inputs: `data/raw/train_transaction.csv` and `data/raw/train_identity.csv`, obtained separately from the [IEEE-CIS competition dataset](https://www.kaggle.com/competitions/ieee-fraud-detection/data). These raw files are excluded from Git.
- The automated tests generate their own small synthetic CSVs in temporary directories. After dependencies are installed, they require neither the Kaggle files nor a cloud account or model API key.

Dependency setup command:

```powershell
.\.venv\Scripts\python.exe -m pip install -r .\analytics\requirements.txt
```

## Test 1: Valid inputs are accepted and invalid inputs are rejected

**Objective:** Verify the inspector's exit behaviour and report output when supplied with valid inputs and deliberately invalid synthetic inputs.

**Command:**

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_inspect_data.py -v
```

**Expected result:** All 10 test methods report `ok` and the test runner finishes with `OK`. Valid inputs return exit code 0; invalid dataset inputs return exit code 1 and write a FAIL report. An output path that would overwrite an input is rejected before writing.

**Actual result:** All 10 test methods reported `ok`. The runner reported `Ran 10 tests in 7.309s` followed by `OK`.

| Test method | Behaviour exercised | Actual result |
| --- | --- | --- |
| `test_bad_numeric_inputs_fail` | Reject text, missing values and infinity in the selected numeric fields. | PASS |
| `test_duplicate_ids_fail_in_either_file` | Reject duplicate transaction or identity keys. | PASS |
| `test_empty_transactions_fail` | Reject an empty transaction dataset. | PASS |
| `test_invalid_or_missing_fraud_labels_fail` | Reject missing labels and labels outside 0 and 1. | PASS |
| `test_missing_file_replaces_old_pass_report_with_fail` | Replace stale successful evidence with a fresh FAIL report when an input file is missing. | PASS |
| `test_missing_ids_fail_in_either_file` | Reject missing transaction or identity keys. | PASS |
| `test_missing_required_column_fails` | Reject an input missing a required column. | PASS |
| `test_orphan_identity_reference_fails` | Reject identity records whose keys do not occur in the supplied transaction table. | PASS |
| `test_report_cannot_overwrite_input` | Reject a report destination that points to an input CSV and preserve that input. | PASS |
| `test_valid_data_allows_missing_identity_matches` | Accept valid transactions even when some have no identity record. | PASS |

**Evidence paths:** This record and `tests/test_inspect_data.py`.

## Test 2: Inspect all rows of the local training files

**Objective:** Apply the validated checks to the complete local training files while reading only the four selected transaction columns and the identity join key.

**Commands:** Read the exit code immediately after the inspection command.

```powershell
.\.venv\Scripts\python.exe analytics/inspect_data.py
$LASTEXITCODE
```

**Expected result:** `Validation status: PASS` and exit code 0 when the required schema, keys, labels, numeric values and identity references satisfy the checks. Transactions without identity records are allowed.

**Actual result:** `Validation status: PASS`; `$LASTEXITCODE` printed `0`.

**Inspection timestamp (UTC):** 2026-09-13T07:08:30+00:00.

| Measurement | Recorded result |
| --- | ---: |
| Transaction rows / columns | 590,540 / 394 |
| Identity rows / columns | 144,233 / 41 |
| Missing or blank transaction / identity IDs | 0 / 0 |
| Duplicate transaction / identity IDs after first occurrence | 0 / 0 |
| Transactions with an identity match | 144,233 |
| Identity match coverage | 24.42% |
| Identity records without a matching transaction | 0 |
| Non-fraud / fraud labels | 569,877 / 20,663 |
| Missing or invalid fraud labels | 0 |
| Fraud prevalence among valid labels | 3.50% |
| Invalid numeric TransactionAmt / TransactionDT values | 0 / 0 |
| Missing values in each of the four selected transaction columns | 0 |
| Combined extracted input size | 709.88 MB |

**Detailed evidence path:** `evidence/data-inspection.txt`.

## Interpretation, limitations and next work

No unexpected failures were observed in this checkpoint. The deliberately invalid synthetic cases passed their tests because the inspector correctly rejected them. This addresses the previous inspector's lack of a failing exit status on invalid labels or duplicate IDs.

These results cover file availability, required headers, nonmissing and unique keys, binary labels, finite numeric values in TransactionAmt and TransactionDT, and identity-to-transaction references. They do not establish the quality or meaning of every feature, verify the authenticity of labels, establish acceptable numeric ranges, rule out training leakage, or demonstrate fraud-model accuracy. Synthetic tests cover the listed scenarios rather than every possible malformed input.

Next, construct and verify chronological training, validation and held-out test partitions. Later model and agent evaluations must be added as separate dated results; this checkpoint must not be presented as completed AI-effectiveness evaluation.