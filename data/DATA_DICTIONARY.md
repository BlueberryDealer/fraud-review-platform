# Data dictionary: transaction_v1

This documents the initial transaction-only model inputs and control fields.
It does not assign meanings to every IEEE-CIS feature. Source: the
[competition data description](https://www.kaggle.com/competitions/ieee-fraud-detection/data).
Blank CSV cells are missing values. Identifier/category text is preserved,
including leading zeros; numeric-looking codes are not treated as magnitudes.

## Control fields

| Field | Role and restrictions |
| --- | --- |
| `TransactionID` | Unique transaction join key. Used to align split assignments and break equal-score ranking ties; excluded from predictive features. |
| `isFraud` | Binary dataset label, 1 fraud and 0 non-fraud. Training labels fit the model; validation labels evaluate it. Test labels do not enter model development. Labels are not necessarily independently observed outcomes; see the analytics limitations. |
| `TransactionDT` | Relative time offset used for chronological partitioning. No calendar date or local time is inferred. Excluded from this feature set. |
| `split` | Generated membership: train, validation or test. Read from `data/processed/split_assignments.csv`; excluded from predictive features. |

## Predictive inputs

There are 12 source features: one amount and 11 categorical fields.

| Source field(s) | Interpretation allowed | Model treatment |
| --- | --- | --- |
| `TransactionAmt` | Transaction amount in the supplied data; do not infer an unstated currency. | Require nonnegative finite values when present; transform with natural `log1p`; fill missing transformed amounts with the training median and standardize using training mean/scale. |
| `ProductCD` | Coded product category; individual code meanings are not assigned. | Categorical encoding. |
| `card1`, `card2`, `card3`, `card5` | Coded card-related attributes; individual semantic mappings are not assumed. `card1` is not a verified unique card/customer ID. | Categorical encoding, not numeric scaling. |
| `card4` | Card brand/type text in the supplied dataset. | Categorical encoding. |
| `card6` | Card funding/type text, such as credit or debit when present. | Categorical encoding. |
| `addr1`, `addr2` | Coded address-related attributes; no geography is decoded. | Categorical encoding. |
| `P_emaildomain` | Purchaser email domain, not a complete email address or unique person. | Categorical encoding. |
| `R_emaildomain` | Recipient email domain, not a complete email address or unique person. | Categorical encoding. |

Categorical values are stripped of surrounding whitespace, prefixed with
`value:` and missing values represented as `missing:`. The prefix keeps real
values distinct from the missing token. One-hot categories are fitted on training
data only. Categories with fewer than 25 training observations are grouped as
infrequent; at most 128 encoded columns are retained per source categorical
feature, including the infrequent group. Previously unseen validation categories
use that fitted group when available, otherwise an all-zero encoding. Missing
categories may themselves enter the infrequent group if rare in training.

`log1p_TransactionAmt` is a documented model transformation, not a source CSV
column or an independently observed behavioural signal. Its transformed value
should not be described as an original amount.

## Excluded in this initial experiment

Identity features, C/D/V/M groups, calculated history and label-derived history
are not inputs to `transaction_v1`. Their exclusion defines this first experiment;
it is not a claim that they are unusable for machine learning. C/D and numerical
identity groups have broad descriptions without verified individual mappings;
V columns remain opaque. An agent must not invent meanings for masked fields.

XGBoost must first be compared using the same source feature set. Comparing a
richer XGBoost input set to this restricted logistic baseline would mix algorithm
and feature differences. Expanded-feature experiments must be reported separately
with matched inputs and training-only transformations.
