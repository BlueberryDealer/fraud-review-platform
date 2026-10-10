# History-feature ablation verification

## Objective

Verify that the model experiment adds only four approved, strictly earlier
history aggregates while preserving the original expanded representation,
training-only preprocessing, model settings and validation review policy.
Reject changed or incompatible history/reference artifacts before fitting.

## Setup and command

Use the existing project dependencies. The suite creates temporary synthetic
inputs and runs the real split, logistic baseline, XGBoost baseline, audit,
expanded comparison, history builder and history-ablation entry points.
Once dependencies are installed, no Kaggle download, API key or cloud connection
is required. Run from the repository root:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_train_history_ablation.py -v
```

## Expected outcomes

| Test area | Expected outcome |
| --- | --- |
| Preserved base encoding | Original encoded columns match the base preprocessor exactly; the new block is appended. Multi-batch construction preserves these values. History medians and indicators agree with a hand-calculated fixture. |
| Training-only history fitting | Validation outliers, new categories and changed labels cannot alter fitted history statistics or the encoded training matrix. |
| Invalid history fitting inputs | Reject infinity, negative transformed inputs, all-missing training history fields and misaligned input shape. |
| Predictor allowlist | Only count, sum, mean and maximum enter the history block; IDs, labels, split and context flags are excluded. |
| Complete comparison | Both models finish using matching training inputs and validation alert counts, with correctly calculated differences. Earlier expanded/history artifacts remain byte-identical. |
| Changed CSV | Reject a history fingerprint mismatch and replace stale PASS evidence with FAIL. |
| Invalid IDs despite rehashing | Reject duplicate or unknown history IDs even when the report's CSV fingerprint is updated. |
| Context/time corruption despite rehashing | Reject a changed current amount and an equal-time last-history offset, even with a matching new CSV hash. |
| Expanded-reference incompatibility | Reject changed alert budget, XGBoost parameters or base numeric preprocessing statistics. |
| History-reference incompatibility | Reject a failed construction report or a changed lookback window. |
| Output protection | The output report cannot overwrite history data, history evidence, expanded evidence or assignments. |
| Second-model failure | Preserve the completed logistic result while marking the whole comparison FAIL after a simulated XGBoost allocation failure. Verify both fit calls receive the same training matrix and target object. |

The CLI fixture contains 240 transactions split into 168 training, 36 validation
and 36 test rows. Fifteen selected source fields and four derived history fields
exercise the generalized schema; the fixture is not intended to reproduce full
IEEE-CIS performance or force history to improve a model's metrics.

## Actual development execution

Date: **2026-09-13 UTC**. Linux, Python **3.12.14**, pandas **2.2.3**,
NumPy **2.3.5**, scikit-learn **1.8.0**, XGBoost **3.0.5**.

```text
python -m unittest discover -s tests -p test_train_history_ablation.py -v
Ran 12 tests in 21.175s
OK
```

All twelve tests passed, including actual model fitting and the full synthetic
CLI chain.

**Full-dataset result (2026-09-14, 02:16 UTC, Windows, Python 3.13.12): PASS.** Adding the
four history aggregates changed validation average precision by +0.0001 for logistic
regression (0.4896 to 0.4897) and by −0.0005 for XGBoost (0.5175 to 0.5170): no useful
gain, so history was not added to the scoring model. Full results:
`evidence/history-ablation.json`.

## Full-dataset run

To reproduce, use the existing source CSVs, split, audit, expanded
comparison, history CSV and history evidence:

```powershell
.\.venv\Scripts\python.exe analytics/train_history_ablation.py
$LASTEXITCODE
```

Expected successful execution: exit code 0 and PASS at
`evidence/history-ablation.json`. The supplied inputs imply 430 source plus four
derived fields, 2,061 unchanged base encoded columns and six appended columns
(four standardized values plus mean/max missingness indicators). The expected
total is 2,067 encoded columns, 413,378 training rows, 88,581 validation rows and
886 validation alerts per model under the top-1% policy. These are structural
expectations, not a promised improvement in AP or fraud capture.

Inspect reference compatibility, successful history verification, logistic
convergence and 300 completed XGBoost rounds. Compare each model with its own
no-history reference under both AP and the fixed budget; a change in either
direction is a valid experimental finding. A RUNNING or FAIL report is not a
completed comparison. Any partial result is diagnostic evidence only.

## Artifacts and limits

Implementation: `analytics/train_history_ablation.py`.
Tests: `tests/test_train_history_ablation.py`.
Method and field definitions: `analytics/README.md`, `data/DATA_DICTIONARY.md`.
Generated full-run evidence: `evidence/history-ablation.json`.

The no-history models are referenced, not refitted. Their preprocessing is
refitted and checked for compatibility. Source/reference hashes identify the
compared artifacts, but are not signatures proving external authenticity or
absence of every form of dataset leakage. The repeated direct-filter sample
checks selected history rows rather than independently reconstructing all rows.
Four aggregates plus their indicators enter together. This experiment does not
isolate individual contributions, establish statistical significance, demonstrate
probability calibration, simulate ingestion delay or measure investigating-agent
usefulness. Test performance and deployment artifacts remain outside this step.
