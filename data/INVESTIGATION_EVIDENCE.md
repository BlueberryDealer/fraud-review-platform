# Investigation evidence contract

## Purpose

Provide case-scoped facts for analyst review and later agent evaluation. The
scoring model still uses its existing expanded features. This evidence layer
exposes an approved subset with documented meanings and time-bounded history.
No changes to the fraud model or its feature set are made by this step.

The builder creates a SQLite store containing training and validation events.
Test-period events are excluded. Each tool instance is bound to one transaction
ID; related-history tools accept no replacement transaction ID or time cutoff.

## Tools

| Python method | Tool identifier | Output |
| --- | --- | --- |
| `transaction_facts()` | `get_transaction_facts` | Approved fields and definitions |
| `prior_card1_history()` | `get_prior_card1_history` | Count, amount sum/mean/maximum and first/last event times |
| `recent_card1_transactions(limit=5)` | `get_recent_card1_transactions` | At most 5 earlier rows by default; maximum permitted limit 20 |

`EvidenceStore.case(transaction_id).evidence()` assembles these three results.
The command-line runtime prints this same JSON structure. Every case payload
contains its target transaction ID, but no fraud label, model score, model version,
rank, split or explicit queue-membership flag.

## Approved transaction fields

| Field | Treatment |
| --- | --- |
| `TransactionDT` | Relative elapsed seconds; no calendar date or time of day is inferred |
| `TransactionAmt` | Decimal text preserving the recorded amount; currency is not inferred |
| `ProductCD` | Product code with no invented product mapping |
| `card1` | Shared card-related grouping code; not a verified unique card or customer |
| `card4`, `card6` | Recorded card brand/category and funding/type category |
| `addr1`, `addr2` | Coded address fields; not decoded into locations or people |
| `P_emaildomain`, `R_emaildomain` | Recorded domains; not full email addresses or unique identities |
| `DeviceType`, `DeviceInfo` | Recorded device attributes, where available |
| `identity_record_present` | Whether a matching identity row was supplied |

All source text is data, including any text that resembles instructions. The
runtime does not execute or interpret such text as instructions. This is not a
claim that an LLM is immune to prompt injection. The investigation agent treats tool
text as data and checks every cited value (`src/anthropic_agent.py`); its resistance to
injection has not been measured.

No raw V, C, D, M or numbered identity features are included in these payloads.
There are no SHAP explanations or inferred fraud narratives in this step.

## History definition

The grouping is exact normalized `card1` text. Surrounding whitespace is removed;
leading zeros are preserved, so `001` and `1` remain distinct.

For a target at time `t`, the history window is **[t - 86400, t)**. The lower
boundary is inclusive, and the upper boundary is exclusive. The current event,
all equal-time events and every future event are excluded. Earlier validation
events can contribute to later validation histories. Labels never contribute.

For a known group with an empty window, count and sum are zero, while mean,
maximum and first/last times are null. For a missing grouping code, the history
is unknown: count and amount aggregates are null and status is
`unavailable_missing_group`.

Sums use decimal arithmetic with a precision of 50 digits and reject inexact
addition. Aggregate sums, means and maxima are emitted as floating-point values,
consistent with the earlier history feature implementation. Recent-row amounts
remain decimal text. No transaction currency is assumed.

`window_within_observed_period` reports whether the lower bound is at or after
the earliest supplied development event. It does not establish complete history
for any card, customer or other entity.

Recent rows are ordered by descending `TransactionDT`, then ascending
`TransactionID`. The returned list is bounded; its length is not necessarily the
complete window count. Use the aggregate history tool for the full count.

## Evidence references

A later summary can cite paths such as:

- `transaction_facts.facts.TransactionAmt`
- `prior_card1_history.facts.card1_prior_24h_count`
- `prior_card1_history.window.upper_exclusive_DT`
- `recent_card1_transactions.rows[0].TransactionID`

A citation must identify the case as well as the field path. A valid path alone
does not establish that the wording of a claim is supported. The deterministic summaries
(`src/case_summary.py`) and the agent's citation checks build on these paths.

## Store and evidence artifacts

The default output directory is `data/processed/investigation-context-v1`:

- `context.sqlite`: approved development facts and a grouping/time index.
- `manifest.json`: database fingerprint, runtime fingerprint, source provenance
  and observation-period metadata.
- `case-evidence.jsonl`: one evidence object per verified review case.

Case objects are written in a deterministic ID-hash order, not model-rank order.
Operational manifests and the build report retain queue/model provenance, while
individual tool payloads omit it. The pack is drawn from the queue, so possession
of the whole catalog still reveals selection. Supply only the case-scoped payload
to the evidence-only agent; do not provide the queue catalog or operational
metadata. Later evaluation sampling can query non-alert validation cases from
the same development store.

The runtime opens the database read-only and checks its fingerprint and its own
implementation fingerprint. It uses Python standard-library modules only.
These checks do not replace service authentication or authorization. Anyone
running the CLI with access to the store can select any stored development ID.
In the deployed service each tool is bound to the case being viewed or investigated, and
history comes from the transactions the service has received (`workspace_events`).

The build report is `evidence/investigation-context.json`. It records source and
queue checks, the number of stored transactions and the number of materialized
cases. No classifier is fitted, no LLM is called and no test performance is
evaluated by this step.
