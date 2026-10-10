# Data dictionary: fraud model experiments

This documents the initial transaction-only model inputs, the audited expansion
and control fields.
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

## Audited expansion: audited_expansion_v1

The expansion retains all 12 initial source fields, adds the retained audit
candidates and preserves unmatched identity rows. The supplied training audit
retains 418 additional fields; the full source input count is therefore 430.
The model report records the exact selected columns and generated feature count.
The source roles below describe encoding and limits on interpretation, not a
newly decoded feature dictionary.

The 430 source fields expand to 2,061 encoded model inputs under the treatment
below. The composition is recorded in `evidence/expanded-comparison.json`:

| Component | Count |
| --- | ---: |
| Numeric values | 381 |
| Numeric missingness indicators | 324 |
| Identity-presence indicator | 1 |
| One-hot categorical columns | 1,355 |
| **Total encoded inputs** | **2,061** |

Numeric missingness indicators are generated only for fields with missing values
in training, so the indicator count is lower than the numeric field count.

| Additional source fields | Broad description and interpretation limit | Treatment |
| --- | --- | --- |
| `C1` to `C14` | Masked counting features; do not invent a count's entity, event or time window. | Numerical. |
| `D1` to `D15` | Masked time-delta group; individual reference events and units must not be inferred from the column number. | Numerical; valid negative source values are allowed. |
| `V1` to `V339`, except `V107` | Vesta-engineered, masked numerical features; no individual business meanings assigned. | Numerical. V107 is excluded by the supplied training audit because it is complete and constant at 1. |
| `dist1`, `dist2` | Distance-related masked attributes; do not claim a physical unit or route without documentation. | Numerical. |
| `M1` to `M9` | Coded matching attributes; individual matching rules are not assigned here. | Categorical. |
| `id_01` to `id_11` | Broad numerical identity/security/behaviour group; individual mappings are undisclosed. | Numerical; no interpretation as a specific device/IP/proxy rating or count. |
| `id_12` to `id_38` | Coded identity fields; the encoding policy does not establish individual meanings. | Categorical, including numeric-looking codes. |
| `DeviceType`, `DeviceInfo` | Supplied device type/information strings; neither proves a unique physical device or person. | Categorical. |

For every numerical source field in the expansion, compute
`sign(x) * log1p(abs(x))` in float64 and store float32. For a nonnegative amount
this is the familiar `log1p` transform. Impute with the training median and scale
using the training mean and population standard deviation after imputation.
No calendar date, physical unit or individual masked-feature meaning is created
by this transformation. Malformed nonmissing numeric tokens and infinities fail
loading; they are not silently replaced with medians.

Categorical text is stripped and converted to training-only sorted nominal codes
before one-hot encoding. Code 0 denotes missingness and -1 denotes a category
unseen in training. A literal source value such as `"0"` or `"missing:"` receives
its own observed-category code, so it cannot collide with a reserved code.
The numeric codes themselves are never given to either classifier. Pooling limits
and the unseen-category policy are the same as the initial experiment.

| Derived input | Definition | Interpretation limit |
| --- | --- | --- |
| Standardized signed-log numeric value | Compressed source value, imputed and standardized using training-only parameters. | A model representation, not a newly observed fact. |
| Numeric missingness indicator | 1 when the original numeric value is missing, else 0. Generated only for fields with missing values in training. An absent identity row makes its numerical identity values missing. | Indicates absence of a value; it does not establish suspicious behaviour. |
| Identity-record presence | 1 when a source identity record joins on the exact TransactionID, else 0. | Presence of a record, not verified identity, device ownership or account membership. |
| One-hot categorical indicator | Membership in a training-fitted category or pooled infrequent group. | Preserve the source field's interpretation limits; pooled groups do not identify a single category. |

High missingness alone does not exclude a field. An all-missing field or a
complete constant is excluded according to the training audit. A constant
observed numerical field with some missing values retains its missingness
indicator; its imputed numeric component becomes constant. The audit is checked
against current inputs before training. Exclusions describe this training period
only.

No transaction history, prior-fraud history, target encoding, calendar date,
verified customer identifier or agent-generated judgement is introduced here.
The investigation agent must use approved source facts and explicitly defined
history tools; it must not convert masked column values or SHAP attributions
into invented behavioural claims. Availability of all competition-supplied
engineered features at a real scoring instant remains a limitation.

## Deployed model: scoring-model-v3

The deployed bundle uses the same 430 audited source fields with XGBoost's native
categorical handling instead of one-hot encoding: 381 numerical and 49 categorical
inputs, 755 model inputs in total, 600 boosting rounds, rare categories pooled using
training rows only. Field meanings and restrictions are those above. The selection is
recorded in `evidence/test-categorical-search.md`; the exact schema and fitted
preprocessing are in `src/models/scoring-model-v3/preprocessing.json`.
