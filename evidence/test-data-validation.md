# Dataset input validation evidence

**Milestone:** Initial dataset validation.

**Result:** PASS for the checks recorded below. Fraud-model and investigation-agent
effectiveness are not evaluated here; those results are recorded separately in
`evidence/test-data-validation.md`.

**Date (UTC):** 2026-09-13

**Run by:** <Mowli>

## Environment and setup

- Run commands from the repository root.
- Windows with Python 3.13.12 and pandas 3.0.5 in the project `.venv`.
- Dependencies: `analytics/requirements.txt` (versions pinned).
- Inspector: `analytics/inspect_data.py`.
- Automated tests: `tests/test_inspect_data.py`.
- Full-data inspection inputs: `data/raw/train_transaction.csv` and
  `data/raw/train_identity.csv`, obtained separately from the IEEE-CIS Fraud Detection
  competition dataset (https://www.kaggle.com/competitions/ieee-fraud-detection/data).
  These raw files are excluded from Git; see `data/README.md` for retrieval steps.
- The automated tests generate their own small synthetic CSVs in temporary directories.
  After dependencies are installed they require neither the Kaggle files nor a cloud
  account or model API key.

Dependency setup:

```powershell
.\.venv\Scripts\python.exe -m pip install -r .\analytics\requirements.txt
```

POSIX equivalent:

```bash
./.venv/bin/python -m pip install -r analytics/requirements.txt
```

## Test 1: Valid inputs are accepted and invalid inputs are rejected

**Objective:** Verify the inspector's exit behaviour and report output when supplied
with valid inputs and deliberately invalid synthetic inputs.

**Command (as run):**

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_inspect_data.py -v `
  2>&1 | Tee-Object -FilePath evidence\test-inspect-unittest.txt
```

POSIX equivalent:

```bash
./.venv/bin/python -m unittest discover -s tests -p test_inspect_data.py -v \
  2>&1 | tee evidence/test-inspect-unittest.txt
```

**Expected result:** All 10 test methods report `ok` and the runner finishes with `OK`.
Valid inputs return exit code 0; invalid dataset inputs return exit code 1 and write a
FAIL report. An output path that would overwrite an input is rejected before writing.

**Actual result:** All 10 test methods reported `ok`. The runner reported
`Ran 10 tests in 7.309s` followed by `OK`.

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

**Artefact paths:** `evidence/test-inspect-unittest.txt`, `tests/test_inspect_data.py`.

## Test 2: Inspect all rows of the local training files

**Objective:** Apply the validated checks to the complete local training files while
reading only the four selected transaction columns and the identity join key.

**Command (as run):** read the exit code immediately after the inspection command.

```powershell
.\.venv\Scripts\python.exe analytics/inspect_data.py
$LASTEXITCODE
```

POSIX equivalent:

```bash
./.venv/bin/python analytics/inspect_data.py
echo $?
```

**Expected result:** `Validation status: PASS` and exit code 0 when the required schema,
keys, labels, numeric values and identity references satisfy the checks. Transactions
without identity records are allowed.

**Actual result:** `Validation status: PASS`; exit code `0`.

**Inspection timestamp (UTC):** 2026-09-13T07:08:30+00:00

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

**Artefact path:** `evidence/data-inspection.txt`.

## Interpretation, limitations and next work

No unexpected failures were observed. The deliberately invalid synthetic cases passed
their tests because the inspector correctly rejected them.

Identity coverage of 24.42% confirms that most transactions have no identity record.
Downstream feature work must therefore preserve unmatched transactions through a left
join on `TransactionID` rather than an inner join.

These results cover file availability, required headers, nonmissing and unique keys,
binary labels, finite numeric values in `TransactionAmt` and `TransactionDT`, and
identity-to-transaction references. They do not establish the quality or meaning of
every feature, verify the authenticity of labels, establish acceptable numeric ranges,
rule out training leakage, or demonstrate fraud-model accuracy. The synthetic tests
cover the listed scenarios rather than every possible malformed input.

The next step is to construct and verify chronological training, validation and
held-out test partitions, recorded in `evidence/data-split.json`. Model and agent
evaluation results are added later as separate dated records; this checkpoint is not
an AI-effectiveness evaluation.