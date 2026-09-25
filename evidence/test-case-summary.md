# Deterministic case-summary verification

## Objective

Provide a reproducible evidence-summary baseline for a later LLM comparison.
Verify that fixed factual sentences preserve retrieved values and citations,
distinguish unavailable history from a known empty window, and make no
case-specific fraud determination.

## Reproduction

Run from the repository root. These scripts use the Python standard library and
require the existing `src/investigation_tools.py`. No additional package install
or API key is required.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_case_summary.py -v
.\.venv\Scripts\python.exe analytics/build_template_summaries.py
$LASTEXITCODE
```

The tests construct a seven-event SQLite fixture with the investigation runtime's
real schema. The batch fixture materializes one case and a controlled successful
context report. It invokes the actual summary CLI and runtime; it does not rerun
the Kaggle data loader, model fitting or queue builder.

The full build requires `data/processed/investigation-context-v1` and
`evidence/investigation-context.json` from the successful investigation build.
It replays each recorded payload against that verified store before summarizing.

To inspect an individual case:

```powershell
.\.venv\Scripts\python.exe src/case_summary.py --store data/processed/investigation-context-v1 --transaction-id 3480693
$LASTEXITCODE
```

## Expected outcomes

| Area | Expected result |
| --- | --- |
| History semantics | Positive, zero and unavailable history produce distinct factual statements |
| Exact citations | Each fixed factual sentence retains JSON Pointer references and exact source values |
| Missing identities | An absent record is distinguished from a present record with missing device fields |
| Untrusted strings | Device text remains quoted data; embedded newlines are escaped; it cannot change the fixed recommendation |
| Invalid evidence | Reject extra label/score/rank fields and tested contradictory history aggregates/windows |
| Altered summaries | Reject changed prose, citation values and recommendation codes against the fixed template |
| Runtime dependencies | Execute the real CLI with site packages disabled and PYTHONPATH ignored |
| Reproducibility | Repeated builds produce identical summary JSONL bytes and preserve database bytes |
| Reference replay | Reject altered case facts even when their JSONL, manifest and report hashes are consistently updated |
| Failure handling | Changed evidence replaces stale PASS with FAIL and publishes no output directory |
| Output protection | Existing outputs and input reports remain intact |

## Actual local execution

Date: 15 September 2026 UTC. Linux, Python 3.12.14.

```text
python -m unittest discover -s template-test-workspace/tests -p test_case_summary.py -v
Ran 9 tests in 0.987s
OK
```

The local harness contains the new scripts and an unchanged copy of the existing
investigation runtime. All nine tests passed. This local fixture run is separate
from the Windows and full-dataset results below.

## Actual Windows and full-dataset execution

Results supplied by the project owner on 15 September 2026. Windows PowerShell,
using the project's existing virtual environment (Python 3.13.12).

```text
Ran 9 tests in 0.799s
OK

Template summaries: PASS
Cases: 886
Evidence replay and citation checks: PASS
No LLM called; test performance not evaluated.
Exit code: 0
```

The standalone summary for transaction `3480693` was also inspected. It contained
five fixed factual claims with fourteen field/value citations, covering the
recorded transaction, email domains, identity/device information, empty earlier
history and the relative-time window. Its evidence SHA-256 was
`924296c5980284a00bef9bb8c285695f3458df6a9c214e7c0e8009c88377b59c`.

The summary correctly reported zero strictly earlier matching transactions for
card1 code `17644` in `[12789157, 12875557)`, without calling the transaction
legitimate or a first-ever purchase. The manual-review recommendation was
explicitly identified as a fixed policy, not a case-specific risk assessment.
These results verify template execution and evidence consistency; they do not
measure LLM reasoning or analyst decision quality.

## Artifacts

- Runtime: `src/case_summary.py`
- Batch builder: `analytics/build_template_summaries.py`
- Tests: `tests/test_case_summary.py`
- Contract: `src/README.md`, section Deterministic summaries
- Full-run report: `evidence/template-summaries.json`
- Summaries and output manifest: `data/processed/template-summaries-v1/`

## Limitations

Exact template verification checks these fixed sentences against their rendering
rules. It is not a generic claim-entailment evaluator for unrestricted LLM prose.
The recommendation is the same manual-review policy for every case, not an
independent assessment of risk. There is no LLM, model training, cloud deployment,
human rating or held-out test evaluation in this step.

Development summaries contain template identifiers and transaction IDs. They are
not blinded rater materials. A later evaluation renderer must use opaque case IDs,
remove condition metadata and present every arm consistently. Selection from a
validation alert queue does not represent production prevalence or a held-out
agent evaluation sample.

Fingerprints establish consistency relative to the recorded inputs, not the
trustworthiness of someone who can replace every input and its provenance.
Replaying a modified payload detects disagreement with the database; it does not
authenticate the original Kaggle data independently.