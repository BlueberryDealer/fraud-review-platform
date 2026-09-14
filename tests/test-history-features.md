# Transaction-history verification

## Objective and scope

Verify that `card1` history contains only explicitly eligible earlier event facts, with
correct time boundaries and missing-group semantics; preserve the existing chronological
split; support deterministic reproduction; and invalidate stale success evidence when a
run fails. Then build the history features for the development partitions.

This step does not fit a fraud model, does not use fraud labels and does not evaluate
the investigation agent. Predictive value is a separate subsequent experiment.

**Date (UTC):** 2026-09-13

**Run by:** Mowli

**Environment:** Windows, Python 3.13.12, pandas 3.0.5, numpy 2.5.3.

### History definition

History for a transaction is computed over strictly earlier events sharing the same
`card1` code, within a fixed 86,400-unit lookback window. Events at exactly the same
time offset are excluded from each other's history. `TransactionDT` units are not
inferred, so the window is stated in source units only. Fraud labels, scores and any
field outside the declared allowed set are never read.

## Test 1: Offline behaviour on synthetic fixtures

**Objective:** Verify boundary arithmetic, missing-group semantics, label and future-value
independence, replay determinism and failure handling without the full dataset.

**Setup:** The suite creates temporary synthetic CSVs and invokes the real split and
history entry points. After dependencies are installed it runs offline without Kaggle, a
model API or cloud resources.

**Command:**

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_build_history.py -v `
  2>&1 | Tee-Object -FilePath evidence\test-history-unittest.txt
```

POSIX equivalent:

```bash
./.venv/bin/python -m unittest discover -s tests -p test_build_history.py -v \
  2>&1 | tee evidence/test-history-unittest.txt
```

**Expected result:** all 13 test methods pass.

| Test area | Expected result |
| --- | --- |
| Hand-calculated boundaries and missing groups | Include an observation exactly 86,400 units earlier; exclude current and equal-time observations; expire older events. Correct count, sum, mean, max, earliest and latest offsets. Missing codes are not pooled. |
| Current and future facts and labels | Changing a current amount does not change its own history or an equal-time peer's history. Future values and arbitrary label or score columns cannot enter earlier history calculations. |
| Validation context | Earlier validation events update later validation histories without changing training histories. |
| Reordering and prefix replay | Row reordering yields the same output; replaying a prefix produces the same prefix results, including a prefix ending inside an equal-time group. |
| Arithmetic and zero amounts | A small retained amount survives expiry of a very large amount. Observed zero amounts produce defined zero aggregates when history exists. |
| Nominal grouping | Leading-zero codes stay distinct and literal missing-like text cannot collide with a missing key. Whitespace stripping follows the declared grouping rule. |
| Observation-period boundary | The context flag reflects whether the full window lies within the observed period and does not reset at the validation boundary. |
| Invalid inputs | Reject duplicate or missing IDs, invalid times, malformed, missing, infinite or negative amounts, empty inputs, and test rows passed to the development-only calculation. |
| Independent direct reference | All 90 rows of a deterministic randomised fixture agree with explicit same-group time filtering. Deliberately corrupting an aggregate is detected. |
| Real CLI and provenance | Produce 51 development rows from a 60-row input, preserving exact IDs. Output hash matches saved bytes, and unchanged reruns produce identical CSV bytes. |
| Label and test independence through CLI | Flip every fraud label and change test-only amounts and codes, regenerate valid split evidence, and obtain identical history CSV bytes. |
| Failed rerun | A changed assignment or missing split input replaces a prior PASS with FAIL and clears the output reference; any prior CSV is left unendorsed. |
| Protected output paths | Output and report arguments cannot overwrite checked source inputs, split artefacts or each other. |

The hand-calculated fixture includes A-code events at offsets 0 and 1 with amounts 10
and 20. Two A-code events at 86,400 both see count 2 and sum 30, and neither sees the
other. At 86,401 the offset-0 event has expired while offset 1 and both 86,400 events
qualify, yielding count 3 and sum 90. Missing-code events retain unknown aggregates,
while a known B code with no eligible history has count and sum zero with missing mean
and max. These are synthetic explanatory values, not dataset findings.

**Actual result:** all 13 test methods reported `ok`, including the real subprocess CLI
checks.

```text
Ran 13 tests in 6.748s
OK
```

The unit fixtures deliberately include extra label and score columns; the history
function copies only its declared allowed source fields. The CLI's shared integrity
loader separately validates label counts against the split, so the label-independence
test regenerates valid provenance after labels change. Labels do not determine output
values.

**Artefact paths:** `evidence/test-history-unittest.txt`, `tests/test_build_history.py`.

## Test 2: Full-dataset history build

**Objective:** Build `card1` history features for the training and validation partitions
and verify them against an independent direct-filter sample.

**Prerequisites:** the recorded source CSVs and split artefacts.

**Command:**

```powershell
.\.venv\Scripts\python.exe analytics/build_history.py
$LASTEXITCODE
```

**Expected result:** exit code `0` and a PASS report at
`evidence/history-features.json`. The split implies 501,959 output rows — 413,378
training plus 88,581 validation. `data/processed/card1-history.csv` must contain exactly
the declared 13 columns, with no labels, scores or test rows. The report records source,
split and code hashes, the generated file hash and actual group and history coverage for
both partitions. Counts of transactions with history, missing grouping keys and empty
windows are not asserted in advance.

**Actual result:** `History build: PASS`; run 2026-09-13T19:09:12+00:00 to
2026-09-13T19:09:31+00:00, 18.709448 seconds measured elapsed.

```text
Verifying source fingerprints and chronological assignments...
Building strictly earlier card1 history for 501,959 development transactions...
Checking history against an independent direct-filter sample...
History build: PASS
train: 413,378 rows; with prior history 325,465; known group / empty window 87,913; missing group 0
validation: 88,581 rows; with prior history 68,414; known group / empty window 20,167; missing group 0
Direct reference check: PASS (100 rows)
No model fitted; no test performance evaluated.
```

### History availability

| Partition | Rows | Eligible history | Known group, empty window | Missing grouping key | Window predates observations | Maximum prior count |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Training | 413,378 | 325,465 | 87,913 | 0 | 5,122 | 654 |
| Validation | 88,581 | 68,414 | 20,167 | 0 | 0 | 499 |

Eligible history covers 78.73% of training and 77.23% of validation transactions. The
first three availability categories reconcile with each partition's population.
Observation-boundary counts are a separate dimension and are not added to those
categories. The observation start offset is 86,400; the 5,122 training rows flagged are
the earliest transactions, whose full window extends before the observed period.

### Output

| Item | Value |
| --- | --- |
| Path | `data/processed/card1-history.csv` |
| Rows | 501,959 |
| Columns | 13 (unique) |
| Size | 41,030,596 bytes |
| SHA-256 | `3fcb1b4eaf00eb8093826e2cff644ea2eaf00f2ec078d52c3a946905dac810d5` |
| Distinct grouping codes | 12,917 |

All nine reported integrity checks returned true. The direct-filter reference check
recorded PASS for 100 rows; its selected-ID fingerprint is preserved in the JSON for
reproduction. That check chooses period endpoints, the largest history count and a
missing code where available, then fills by deterministic ID-hash order. It uses no
fraud labels and is not an agent-evaluation sample.

**Artefact path:** `evidence/history-features.json`.

## Validation replay policy

Validation histories are built from earlier events in the source order, which includes
earlier validation events as well as training events. 68,016 validation rows use at
least one earlier validation event.

This is intentional and matches how the feature would be computed in deployment, where
recent activity is available at scoring time. It does mean validation history values are
not derived solely from the training period, so the feature is not frozen at the
training boundary in the way preprocessing statistics are. No label information crosses
the boundary, and the strictly-earlier rule holds within validation exactly as it does
within training.

## Interpretation

The builder produces history for roughly three quarters of development transactions
under the declared window, with no missing grouping keys in either partition. Maximum
prior counts of 654 in training and 499 in validation indicate a long tail of
high-activity codes.

The always-present grouping indicator is constant in training and should remain context
rather than a candidate in the next model ablation, on the same reasoning that excluded
`V107`. The four numerical history aggregates remain candidates whose predictive value
and usefulness in investigation are still to be evaluated. Existing expanded-model
results are unchanged by this step.

## Limitations

Correct implementation does not make `card1` a unique entity identifier. It does not
prove that all earlier events were available in real time, does not recover unobserved
pre-dataset activity, and does not establish that a high prior count is suspicious.

Ingestion delay and out-of-order arrival are not simulated. The window is a single fixed
86,400-unit lookback; alternative window lengths were not evaluated, so no claim is made
that this length is optimal.

The sampled full-run reference check covers 100 rows and is not an exhaustive
independent recomputation.

A RUNNING or FAIL report cannot authorise consumption of an existing history CSV.
Consumers must require PASS and verify the CSV hash. If a run fails, the recorded error
is retained and investigated rather than the report status being changed manually.

Predictive lift and agent usefulness require their own subsequent experiments.

## Artefacts

- Implementation: `analytics/build_history.py`
- Tests: `tests/test_build_history.py`
- Method and definitions: `analytics/README.md`, `data/DATA_DICTIONARY.md`
- Generated features: `data/processed/card1-history.csv`
- Run evidence: `evidence/history-features.json`