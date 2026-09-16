# Validation review queue verification

## Objective

Verify that the saved scoring bundle can score validation transactions and produce
a reproducible review queue using the existing top-1% ranking policy, without
retraining or exposing fraud labels in the operational CSV outputs.

## Setup and commands

Run from the repository root using the existing analytics environment.

Synthetic tests:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_build_validation_queue.py -v
```

Full validation queue:

```powershell
.\.venv\Scripts\python.exe analytics/build_validation_queue.py
$LASTEXITCODE
```

The full run requires the source CSVs, recorded chronological assignments,
successful scoring-export evidence and the saved model bundle.

## Expected behaviour

- Reject changed source files or model artifacts.
- Reject unsuccessful export evidence or mismatched reference metrics.
- Preserve existing outputs and prevent report paths from overwriting inputs.
- Reject invalid scores, duplicate IDs and misaligned score arrays.
- Resolve equal scores reproducibly using the existing seeded hash policy.
- Score validation transactions using the saved model, without fitting a model.
- Export ranked scores and selected review cases without fraud labels.

## Actual Windows test results

```text
Ran 7 tests in 18.383s
OK
```

All seven tests passed. The integration tests use synthetic data and a model
produced through the existing export workflow. They do not measure full-dataset
fraud performance.

## Actual full-dataset results

The Windows queue build completed with PASS and exit code 0.

| Check | Result |
| --- | --- |
| Validation transactions scored | 88,581 |
| Selected review cases | 886 |
| Labelled fraudulent cases selected | 778 |
| Labelled non-fraudulent cases selected | 108 |
| Reference metrics | PASS; matched scoring-export evidence |
| Labels in CSV outputs | Absent |
| Model fitting | None |
| Test performance | Not evaluated |

The queue selects `ceil(validation_rows × 0.01)` transactions. Ranking is score
descending, then SHA256("2006:" + TransactionID) ascending, then TransactionID
ascending.

Fraud labels are used only for aggregate evaluation. They are not written to
either operational CSV.

## Artifacts

| Artifact | Location |
| --- | --- |
| Implementation | `analytics/build_validation_queue.py` |
| Automated tests | `tests/test_build_validation_queue.py` |
| Full-run evidence | `evidence/validation-queue.json` |
| All ranked validation scores | `data/processed/validation-review-v1/validation_scores.csv` |
| Selected review cases | `data/processed/validation-review-v1/review_queue.csv` |
| Output manifest | `data/processed/validation-review-v1/manifest.json` |

The evidence report records execution timestamps, model version, input provenance,
output fingerprints and aggregate validation metrics.

## Limitations

This is an offline queue ranked across the complete validation period. It does
not simulate daily staffing capacity, transaction arrival order or an online
per-request alert threshold.

The counts describe the dataset's labels, not independently adjudicated fraud
outcomes. Agreement with the reference confirms consistency of this scoring and
queue workflow; it is not a new improvement in model performance.

Removing labels from the CSVs does not implement access control. Scores, ranks and
queue membership must also remain hidden from the planned evidence-only agent
condition.

Investigation tools, LLM reasoning, cloud deployment and final held-out evaluation
are outside this step.