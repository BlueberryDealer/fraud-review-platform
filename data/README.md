# Data

The model is trained and evaluated on the **IEEE-CIS Fraud Detection** dataset: real,
anonymised card-not-present transactions from Vesta Corporation, published through a Kaggle
competition. The raw files are not redistributed here; this page records where they come
from, how to verify them, and how they were used.

## Source

| | |
| --- | --- |
| Provider | Vesta Corporation, with the IEEE Computational Intelligence Society |
| Published at | https://www.kaggle.com/competitions/ieee-fraud-detection/data |
| Terms | Kaggle competition rules, accepted when downloading. The files are used for this coursework and not redistributed |
| Personal data | None identifiable. Values are anonymised or masked by the provider; categories such as card and address codes are opaque identifiers |

## Files used

| File | Size (bytes) | Rows | Columns | SHA-256 |
| --- | ---: | ---: | ---: | --- |
| `train_transaction.csv` | 683,351,067 | 590,540 | 394 | `3a5c83ab6b3cc13dcabe5ffa9f522307fd5f7f7b6e6f6a60c32284ca6283d642` |
| `train_identity.csv` | 26,529,680 | 144,233 | 41 | `b63c725d8377be90a995268d97f347c17d456b95db45807adcf9f59cd603c37c` |

The competition's test files are not used: they have no labels. The two files join on
`TransactionID`, and about a quarter of transactions have an identity record.

## Label

`isFraud` marks transactions reported as fraud: 3.5% of the data. The provider labels a
transaction fraudulent after a reported chargeback on the card, and also labels later
transactions linked to it by user account, email or billing address. A transaction counts
as legitimate only if nothing is reported within 120 days. Labels are therefore reported
outcomes, not independently verified ones, and the most recent transactions have had the
least time to be reported.

## How it was used

| Stage | Detail | Record |
| --- | --- | --- |
| Validation | Schema, unique keys, label values and numeric validity checked before use | `evidence/test-data-validation.md` |
| Split | Chronological by `TransactionDT`: earliest 70% train, next 15% validation, latest 15% test | `evidence/data-split.json` |
| Features | 430 source fields audited on training data only; one constant field removed | `evidence/test-feature-audit.md` |
| Selection | 13 configurations compared on the validation partition only | `evidence/test-data-ai.md` |
| Evaluation | Test partition read once, after selection was frozen | `evidence/test-evaluation.json` |

| Partition | Transactions | Labelled fraud | Fraud rate |
| --- | ---: | ---: | ---: |
| Train | 413,378 | 14,538 | 3.52% |
| Validation | 88,581 | 3,042 | 3.43% |
| Test | 88,581 | 3,083 | 3.48% |

Field definitions and interpretation limits are in [`DATA_DICTIONARY.md`](DATA_DICTIONARY.md);
the evidence fields shown to analysts and the investigation agent are described in
[`INVESTIGATION_EVIDENCE.md`](INVESTIGATION_EVIDENCE.md).

## What is committed

Two **synthetic** files, generated rather than copied from the dataset, so the service
can run without any real transaction data:

- [`synthetic/local-review-case.json`](synthetic/local-review-case.json): one transaction,
  the demo case every workspace starts with.
- [`sample-transactions.json`](sample-transactions.json): five transactions for the
  workspace's **Upload transactions** button, in the request format of
  `POST /api/transactions`: `{"transactions": [{"TransactionID", "TransactionDT",
  "transaction": {source fields}, "identity": null}]}`. Values were drawn from the ranges and category
  vocabularies recorded in the model bundle, then checked against the deployed v3 model:
  two score High (88.1 and 83.5), one Medium (64.6) and two Low (0.9 each). The first two
  share a `card1` code, so the second shows earlier matching activity. Field meanings are
  those in [`DATA_DICTIONARY.md`](DATA_DICTIONARY.md).

Everything under `data/raw/` and `data/processed/` is excluded by `.gitignore`.

## Retrieval

1. Sign in to Kaggle, open the competition page above, and accept the competition rules.
2. Download `train_transaction.csv` and `train_identity.csv`, either from the page or with
   `kaggle competitions download -c ieee-fraud-detection`, and place them in `data/raw/`.
3. Check the fingerprints match the table above:

```powershell
Get-FileHash data\raw\train_transaction.csv, data\raw\train_identity.csv -Algorithm SHA256
```

```bash
sha256sum data/raw/train_transaction.csv data/raw/train_identity.csv
```

Every analytics script repeats this check and refuses to run on files that differ. The
pipeline itself is described in [`analytics/README.md`](../analytics/README.md).

## Limitations

- Many fields are masked or engineered by the provider (the `C`, `D`, `M` and `V` groups),
  under rules that are not published, so whether each would exist at the moment a real
  payment is scored cannot be established.
- The data covers one provider over about six months; performance on another merchant or
  period is not established.
- Labels propagate across linked accounts, so a transaction may be labelled fraud because
  of a related one rather than its own features.
