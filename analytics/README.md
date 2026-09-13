# Data inspection and chronological partitions

This component validates the training inputs and assigns transactions to fixed
training, validation and test periods. It does not train or evaluate a fraud model.

Source data is the IEEE-CIS Fraud Detection competition dataset (Vesta Corporation).
Obtain `train_transaction.csv` and `train_identity.csv` and place them in `data/raw/`.
The scripts read these files without modifying them. The competition's separate test
files are not used here.

Run all commands from the repository root. Requires Python 3.13 and the dependencies
in `analytics/requirements.txt`.

## Setup

```bash
python3.13 -m venv .venv
./.venv/bin/python -m pip install -r analytics/requirements.txt
./.venv/bin/python -m pip check
```

On Windows PowerShell, substitute `py -3.13 -m venv .venv` and use
`.\.venv\Scripts\python.exe` as the interpreter path throughout this document.

## Run the data checks

```bash
./.venv/bin/python analytics/inspect_data.py
echo $?
```

The inspector checks four transaction columns (`TransactionID`, `isFraud`,
`TransactionAmt`, `TransactionDT`) and the identity join key. It requires valid
labels, finite numeric amounts and times, unique nonmissing IDs, and no identity
references to transactions absent from the input. Transactions without an identity
record are allowed. Other feature columns are not validated at this stage.

Writes `evidence/data-inspection.txt`. Exit code `0` on success; `1` on input
validation failure, which also writes a fresh failure report.

## Create chronological partitions

```bash
./.venv/bin/python analytics/split_data.py
echo $?
```

The splitter reuses the input validation before assigning any rows. It sorts by
`TransactionDT`, with `TransactionID` used only to make the order within a timestamp
repeatable. It targets the earliest 70% of rows for training, the next 15% for
validation, and the latest 15% for the final test.

Transactions sharing a timestamp always stay together, so the realised fractions are
approximate and large timestamp groups can cause substantial deviation. Each boundary
is the eligible timestamp-group end nearest its cumulative row target (70% and 85%).
An equal-distance tie chooses the earlier boundary, and at least one timestamp group
is reserved for each remaining period. At least three distinct timestamps are required.
The report records the actual fractions achieved.

The script verifies that every input transaction ID is assigned exactly once, that all
three periods are nonempty, and that the latest training time is strictly earlier than
the earliest validation time, which in turn precedes the test period. It does not
shuffle rows or stratify by fraud label. Fraud counts are calculated only after
membership has been fixed; labels never select the boundaries.

### Outputs

| Output | Purpose |
| --- | --- |
| `data/processed/split_assignments.csv` | One `TransactionID,split` row per transaction |
| `evidence/data-split.json` | Dated settings, source fingerprints, actual period statistics and integrity results |

The CSV contains membership only, without copied features or labels. The JSON records
SHA-256 fingerprints for both input files and the assignment CSV, so a later training
run can verify it is using the intended data and partitions. Source size and
modification time are also checked for changes during the run.

`evidence/data-split.json` is the artefact referenced for the data validation test
record.

Exit code `0` writes a `PASS` report. Input or split failures return `1` and attempt
to replace any previous report with a fresh `FAIL` report. An old assignment CSV may
remain after a failed rerun and must not be used with that failure report. Invalid CLI
options or unsafe output paths return `2` before any output is written. Output files
cannot overwrite either input CSV or each other.

Any downstream training loader must require a successful report and verify the source
and assignment fingerprints before use.

## Automated checks without the dataset

```bash
./.venv/bin/python -m unittest discover -s tests -p test_inspect_data.py -v
./.venv/bin/python -m unittest discover -s tests -p test_split_data.py -v
```

These create small synthetic CSVs in temporary folders. Once dependencies are
installed they run offline, without a Kaggle download, cloud service or paid API, and
do not touch `data/raw/`. The split tests exercise timestamp ties, coverage, label
independence, repeatability after input reordering, report fingerprints, custom
fractions and failure handling. Passing them demonstrates these behaviours on the
tested cases; results on the real data come from running the scripts against the full
training inputs.

## Methodology constraints for downstream modelling

These partitions are fixed. Every model — dummy baseline, logistic regression and
XGBoost — reuses the same assignments so comparisons are consistent. XGBoost is a
candidate, not a predetermined winner; selection follows measured validation results.

- Fit imputers, encoders, scalers, feature selection and any resampling on the
  training partition only. Validation and test rows must not influence these fits.
- Choose model settings and the scoring threshold using training and validation data.
  Evaluate the held-out test only after those decisions are fixed. Do not alter
  boundaries to improve scores or rebalance test labels.
- Preserve transactions without identity records when adding identity features, using
  a left join on `TransactionID`.
- Any history-derived feature must use only information available before the
  transaction being scored.

## Known limitations

Chronological separation alone does not rule out every kind of leakage. This split has
no gap between periods and does not keep cards or devices exclusive to one period.

`TransactionDT` is retained in its original units. It is a timedelta from an
unspecified reference point, not a timestamp, and the script does not infer real
calendar dates. The ordering is therefore relative, which is sufficient for assigning
periods.

The competition host describes `isFraud` as marking reported chargebacks, with
transactions posterior to a chargeback that are linked by user account, email address
or billing address labelled fraudulent as well, and transactions with nothing reported
beyond 120 days treated as legitimate. Two consequences are carried forward as
unquantified limitations rather than corrections. Labels are partly propagated across
linked entities rather than independently observed, so any feature derived from prior
labels on linked entities is related to the labelling rule itself. The 120-day
condition also raises a label-maturation concern; the follow-up period available to
transactions late in the dataset is not stated, so this is recorded as a timing
concern and not as an established difference in label reliability across periods.
