# Native-model validation queue verification

## Objective

Build a reproducible review queue from the verified native categorical scoring
bundle. Reuse the existing score ranking and 1% review budget. Reject incompatible
export evidence or changed inputs, and exclude labels from the output CSVs.

## Setup and reproduction

Use the existing analytics environment. Run from the repository root:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_build_native_validation_queue.py -v
.\.venv\Scripts\python.exe analytics/build_native_validation_queue.py
$LASTEXITCODE
```

Tests create synthetic source files, invoke the real chronological split CLI,
train a small categorical XGBoost model, construct a controlled native-export
reference and run the real queue CLI. They require no Kaggle download or API key.
They do not rerun the entire native exporter or model-search pipeline.

The full-dataset command requires the existing split artifacts,
`evidence/native-scoring-export.json` and `src/models/scoring-model-v3`.
It uses both `src/fraud_scoring.py` and `src/fraud_scoring_native.py`.
It neither fits preprocessing nor trains a classifier.

## Expected outcomes

| Area | Expected outcome |
| --- | --- |
| Complete CLI | Reproduce the native-export validation metrics and preserve bundle bytes |
| Repeatability | Repeated runs to fresh destinations produce identical CSV bytes |
| Ranking | Score descending, then SHA-256 of `2006:` plus the exact ID, then ID ascending |
| Budget | Select `ceil(validation_rows * 0.01)` transactions |
| Output content | Both CSVs contain only `TransactionID`, `rank`, `fraud_score`, `model_version` |
| Changed input | Replace stale PASS evidence with FAIL and publish no output directory |
| Tampering | Reject altered model bytes |
| Compatibility | Reject old export kinds, failed exports, incomplete replay checks and inconsistent candidate or metric references |
| Output protection | Preserve existing destinations and input reports; reject report paths inside the bundle |
| Resource cleanup | Close CSV readers when scoring stops early |

The native export records training row count but does not record training fraud
count. The queue verifies that row count and records the training fraud count
from the independently verified source/split labels. It does not claim to compare
an absent field with export evidence.

The bundle's selection, round count, feature layout, runtime fingerprints,
standalone check and full-validation replay evidence must match the export report.
The queue evaluates validation labels separately from scoring; aggregate metrics
remain in evidence, while labels are absent from both CSVs.

## Actual local execution

Date: 15 September 2026 (UTC).
Environment: Linux, Python 3.12.14, NumPy 2.3.5, pandas 2.2.3,
scikit-learn 1.8.0 and XGBoost 3.0.5.

```text
Ran 9 tests in 20.501s
OK
```

The integration fixture contains 240 transactions, including 168 training,
36 validation and 36 test transactions. Its small model uses eight boosting
rounds. The fixture tests queue behavior; its performance is not evidence of
full-dataset fraud detection performance. Test-period feature records are not
sent to the scoring runtime.

The local tests use the native runtime implementation supplied with this stage
of the project and a generated synthetic bundle. The user's full V3 model and
Kaggle CSVs were not available for this execution.

## Actual Windows execution

Execution reported on 15 September 2026. The established project environment
uses Python 3.13.12, NumPy 2.5.3, pandas 3.0.5, scikit-learn 1.8.0 and
XGBoost 3.0.5; the full-run evidence records the execution environment.

```text
Ran 9 tests in 16.849s
OK
```

All nine tests passed, including the synthetic queue CLI, bundle protection,
reference rejection, repeatability, ranking and CSV resource cleanup checks.

The subsequent full-dataset Windows run reported:

```text
Native validation queue: PASS
Validation transactions: 88,581
Review cases: 886
Labelled fraud in queue: 822
Labelled non-fraud in queue: 64
Reference metrics: PASS; labels absent from CSV outputs
No model fitted; no test performance evaluated.
Exit code: 0
```

These queue counts reproduce the selected native pooled model's validation
results. Precision within the review budget is 822/886 = 92.78%; recall is
822/3,042 = 27.02%. This verifies the scoring-to-queue integration on the existing
validation period; it is not a new independent model evaluation.

## Artifacts

- Implementation: `analytics/build_native_validation_queue.py`
- Tests: `tests/test_build_native_validation_queue.py`
- Full-run evidence: `evidence/validation-queue-v3.json`
- Scores: `data/processed/validation-review-v3/validation_scores.csv`
- Review queue: `data/processed/validation-review-v3/review_queue.csv`
- Output fingerprints: `data/processed/validation-review-v3/manifest.json`

Existing output directories are protected. A repeated run requires a fresh
`--output` directory; use a separate `--report` path to retain earlier evidence.

## Limitations

This is an offline ranking of the complete validation period, not an online daily
capacity policy. Scores remain uncalibrated. Reproducing validation metrics is
not an independent held-out performance evaluation, and the underlying fraud
labels are not independently verified outcomes.

The complete source files are read for integrity checks. This does not mean test
rows enter scoring or test performance is evaluated.

Ranks, scores and queue membership must be excluded from the evidence-only agent
condition. This step does not implement investigation tools, access controls,
a hosted endpoint or an LLM agent.