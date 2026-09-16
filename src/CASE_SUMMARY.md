# Deterministic investigation summaries

The template converts verified investigation evidence into fixed factual
sentences. It establishes a reproducible baseline for testing whether a later
LLM produces more useful analyst summaries from the same evidence.

## Inputs and runtime

The runtime reads the existing investigation store through `EvidenceStore`.
It uses the same case-scoped transaction facts and strictly earlier 24-hour
`card1` history. No fitted scoring model, label, score, rank, network access or
analytics import is required.

```powershell
.\.venv\Scripts\python.exe src/case_summary.py --store data/processed/investigation-context-v1 --transaction-id 3480693
```

The CLI prints structured JSON and returns zero on success. Errors return one.
It uses `src/investigation_tools.py` without changing that fingerprinted runtime.

## Summary contract

| Field | Meaning |
| --- | --- |
| `transaction_id` | Case identifier used for retrieval |
| `summary_type` | `deterministic_evidence_template` |
| `template_version` | Version of the fixed wording and recommendation policy |
| `evidence_sha256` | SHA-256 of the canonical case-evidence JSON |
| `claims` | Fixed factual sentences with claim IDs and exact cited values |
| `limitations` | Shared methodological cautions; these are not case-specific findings |
| `recommended_action` | A constant manual-review recommendation, explicitly identified as template policy |

Each claim cites JSON Pointers, for example
`/transaction_facts/facts/TransactionAmt` and
`/prior_card1_history/facts/card1_prior_24h_count`.
Pointers refer to the evidence payload identified by the summary's case ID and
hash. Cited values preserve their JSON types; null remains unknown or unavailable.

The template reports recorded amount, product code, card categories, email
domains, identity availability, device fields, matching-event history and window
coverage. Product/address code meanings, currency, unique ownership and calendar
dates are not inferred. Source strings are JSON-quoted in factual sentences;
embedded instructions remain literal values and cannot change the template's
fixed recommendation.

A known `card1` with count zero means no matching earlier events were found in the
supplied window. A missing `card1` means that history is unavailable. Neither
condition proves that a transaction is legitimate or a first-ever purchase.
Positive history reports the count and amount aggregates without labelling them
unusual: no expected-behaviour baseline has been established.

The recent-transactions tool payload remains part of the hashed evidence, but
this first template does not render individual related transaction rows. The
full payload remains available for a later agent comparison.

## Batch generation

```powershell
.\.venv\Scripts\python.exe analytics/build_template_summaries.py
$LASTEXITCODE
```

The builder verifies the successful context report, database and case-file
fingerprints, then replays every recorded case against the read-only database.
Only exactly matching evidence is summarized. It writes `summaries.jsonl` and a
manifest under `data/processed/template-summaries-v1`, and aggregate verification
evidence to `evidence/template-summaries.json`.

Summary bytes are deterministic for unchanged evidence and template code.
Reports also record execution time, arguments and implementation fingerprints.
Existing output directories are protected; use a new `--output` for a deliberate
rerun. A processing failure writes FAIL evidence and does not publish a new output
directory. Unsafe paths are rejected before execution. If publication succeeds
but writing the final report fails, the CLI exits with failure; the incomplete
run evidence must be investigated before consuming the output.

## Evaluation scope

`verify_summary` checks exact fixed-template rendering, action and cited values.
It does not establish entailment for arbitrary LLM-generated text. A later agent
needs separate tool-trace checks, claim-support checks and blinded human ratings
for recommendation usefulness.

The template uses no model score. It makes no automatic approve/block decision.
The fixed manual-review action is a baseline policy, not evidence that a case
merits escalation. No claim is made that this wording improves analyst decisions.

These development artifacts are not a blinded evaluation set. Before human
rating, use opaque identifiers, strip template/condition markers and provenance,
and apply the same presentation to every comparison arm. Keep an explicit record
of any output that reveals its condition. Evidence replay from the validation
queue is separate from the predefined held-out evaluation sampling protocol.
