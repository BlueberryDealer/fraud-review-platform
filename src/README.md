# Fraud scoring interface

`fraud_scoring.py` loads the selected expanded XGBoost model and its fitted
preprocessing without importing the analytics code. This is a local Python and CLI
interface for integration; an HTTP endpoint, authentication and cloud deployment are
subsequent work.

## Contents

| File | Purpose |
| --- | --- |
| `fraud_scoring.py` | Bundle verification, feature encoding and scoring |
| `requirements.txt` | Pinned runtime dependencies for the scoring environment |
| `.env.example` | Placeholder configuration values; contains no real secrets |

## Model and preprocessing bundle

The exporter `analytics/export_scoring_model.py` creates a new directory containing:

| File | Purpose |
| --- | --- |
| `model.ubj` | XGBoost trees and objective saved using native model IO |
| `preprocessing.json` | Training-fitted numeric statistics, missingness indicators, ordered fields and explicit categorical lookup tables |
| `manifest.json` | Model version, file fingerprints, runtime versions, training partition, reference and export verification |
| `synthetic-request.json` | One generated smoke-test input with all required transaction keys; not a real dataset transaction |

The model uses native `save_model` and `load_model`, following the
[XGBoost model IO documentation](https://xgboost.readthedocs.io/en/stable/tutorials/saving_model.html).
No Python object deserialisation is required. File hashes detect changed bytes relative
to the manifest; they do not authenticate an untrusted model supplier. Use bundles
produced and verified by this project.

The runtime checks the exact NumPy, pandas and XGBoost versions recorded in the manifest
and the scoring module's SHA-256. A code or dependency change requires another verified
export. The model version binds the model, preprocessing and scoring implementation
together. Existing bundle directories are not overwritten.

## Security properties

These are deliberate design choices and are referenced from
`evidence/threat-control-map.md`.

| Control | Threat addressed |
| --- | --- |
| Native XGBoost model IO instead of pickle | Arbitrary code execution when loading an untrusted or tampered model file |
| SHA-256 and size check on every bundle file | Silent substitution or corruption of model or preprocessing bytes |
| Symlink rejection on bundle files | Path redirection to a file outside the bundle directory |
| JSON parsing rejects duplicate keys | Parser-confusion attacks where two parsers disagree on which value wins |
| JSON parsing rejects `NaN` and `Infinity` | Nonstandard numeric constants entering fitted rules or feature values |
| Exact runtime version pinning | Behaviour drift from an unexpected dependency version |
| Scoring module self-hash | Running modified scoring code against a bundle exported from different code |
| Strict input key equality, no coercion | Unexpected or injected fields reaching the encoder |
| Control fields rejected as predictors | `isFraud`, `split`, `TransactionID` and `TransactionDT` entering the model input |

## Input contract

The CLI accepts a JSON array containing 1 to 4,096 records. Each record has exactly these
top-level keys:

| Key | Meaning |
| --- | --- |
| `TransactionID` | Nonempty string, unique within the batch; returned unchanged and never encoded as a predictor |
| `transaction` | Object containing exactly the selected transaction keys listed in `preprocessing.json` under `source_columns.transaction` |
| `identity` | `null` if no identity record exists, otherwise an object containing exactly `source_columns.identity` |

The selected full dataset schema contains 430 source fields and produces 2,061 encoded
model inputs. Synthetic test fixtures use smaller schemas.

All keys are required even where values are missing. Numeric values accept finite JSON
numbers or numeric strings; use `null` for a missing value. Amount cannot be negative.
Categorical values must be strings or `null`; preserve leading zeros. Whitespace is
stripped from category values and empty strings mean missing. Identifiers must not have
surrounding whitespace.

Missing values use the saved training rules. New categories use the fitted infrequent
group when present, otherwise an all-zero block. A missing identity record produces
missing identity values and a zero record-presence indicator. An existing identity object
with missing values still has presence one.

Labels, split membership, time controls and additional unexpected fields are rejected. A
client cannot reproduce this model using only amount and card brand. The feature provider
must supply the selected dataset fields; availability of masked engineered features in a
real payment system has not been established.

## Running

Use the project's existing virtual environment, or install `src/requirements.txt` for a
compatible runtime environment. The manifest enforces its recorded versions. Run from the
repository root after a successful model export.

```bash
./.venv/bin/python src/fraud_scoring.py \
  --bundle src/models/scoring-model-v1 \
  --input data/processed/scoring-model-v1/synthetic-request.json
echo $?
```

Windows PowerShell:

```powershell
.\.venv\Scripts\python.exe src/fraud_scoring.py --bundle data/processed/scoring-model-v1 --input data/processed/scoring-model-v1/synthetic-request.json
$LASTEXITCODE
```

Successful scoring prints a JSON array and exits with code 0. Errors print a message to
stderr and exit with code 1. No prediction file is written by the CLI. The synthetic
example checks that the saved model can be called; its score is not fraud-performance
evidence and the record is not a representative transaction.

A Python caller can import the module and reuse one loaded scorer:

```python
from src.fraud_scoring import Scorer

scorer = Scorer("data/processed/scoring-model-v1")
results = scorer.score(records)
```

## Output

Each result contains `TransactionID`, `fraud_score`, `model_version`, `feature_set` and
`score_kind`.

The score is an **uncalibrated model probability**, not a verified probability of actual
fraud. There is no automatic decline, fraud label, risk band or review decision. The
experiment's top-1% policy ranks a whole partition; it is not a threshold that can be
applied independently to one request.

## Deployment notes

**Line endings.** The runtime compares `digest(__file__)` against the manifest, so the
scoring module's bytes must be identical wherever it runs. If the repository normalises
line endings between platforms, a bundle exported on one platform will fail verification
on another with "Scoring implementation differs from bundle". `.gitattributes` marks this
module so its bytes are preserved across checkouts. Verify the digest on the target
platform before deploying rather than diagnosing it from a failing container.

**Environment pinning.** Because the manifest enforces exact package versions, a
container image must install from `src/requirements.txt` and must not allow a base image
to supply a different NumPy, pandas or XGBoost. Pin the Python minor version to the one
recorded in the manifest.

**Batch memory.** A full batch of 4,096 records at 2,061 encoded features occupies
roughly 34 MB as dense float32. The maximum batch size bounds matrix allocation; it is not
a measured cloud capacity or a request-size limit. The runtime retains observed encoded
zeros by using dense float32 batches, matching the experiment.

**Not provided here.** Authentication, authorisation, request-byte limits, queue policy,
concurrency control, rate limiting and deployment monitoring must be provided by the
service integration.