# Offline analyst review

`build_case_review.py` creates an HTML review page and supporting JSON files from
an existing Anthropic agent trace. It makes no API calls and uses only Python's
standard library plus the existing `case_summary.py` and `investigation_tools.py`.
No cloud account, model credit or browser extension is needed to open the result.

## Build and open

Run from the repository root after generating the local context store:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_case_review.py -v
.\.venv\Scripts\python.exe src/build_case_review.py --trace data/processed/anthropic-pilot/v5-empty-history-001/trace.json --store data/processed/investigation-context-v1 --output data/processed/analyst-review-v1/3401018
$LASTEXITCODE
Start-Process .\data\processed\analyst-review-v1\3401018\index.html
```

With `--store`, the builder verifies the database fingerprint/version and replays
the case against the trace snapshot. Without `--store`, it validates the recorded
snapshot and its hash only; the page explicitly states that the database was not
checked. This mode supports inspection of supplied traces when full data is
unavailable, but is not independent verification of the underlying dataset.

Output directories must be new and outside the evidence store. Failures do not
publish a new output directory. Existing outputs and input traces are preserved.

## Review workflow

The left panel renders facts using the existing deterministic template and shows
its citations. The right panel preserves the AI draft, its citations, proposed
checks and uncertainties. Expand the complete JSON to see all original fields.
The deterministic template's fixed manual-review policy remains in its JSON; the
page's model recommendation is explicitly attributed to the model.

Enter your reviewer identifier and review outcome, then add findings with the
relevant draft section, an optional supporting evidence pointer, and a reason.
Click **Download review record** and keep the downloaded JSON with the review
artifacts. Browsers choose the download destination. Page edits are not persisted
on refresh or close; there is no autosave, upload or backend database in this step.
Reviewer notes and pointers are manually authored, not automatically verified.

The record identifies the original case, trace hash, evidence hash and draft
hash. Reviewer findings remain separate from the original model output. It is
possible to review a failed draft, including an incorrect model-written case ID,
without converting it into an accepted summary. Failed runs without a draft are
labelled accordingly.

## Output files

| File | Purpose |
| --- | --- |
| index.html | Self-contained offline facts/draft comparison and review form |
| trace.json | Byte-identical copy of the source trace |
| recorded-evidence.json | Validated recorded snapshot |
| deterministic-summary.json | Template facts and exact citations |
| agent-draft.json | Unchanged draft JSON values, if a draft exists |
| review-build.json | Builder checks, source hashes, replay scope and output fingerprints |

The builder reads historical technical PASS/FAIL status; it does not rerun an
old agent under a new validator. Build PASS means artifact construction and its
stated checks succeeded, not that the agent was correct or that a reviewer
approved anything. Hashes show consistency with supplied files, not proof of
source authenticity. Reviewer timestamps use the browser's clock.

All source/model text is escaped as literal HTML. The page loads no remote
scripts, fonts or other assets, and network connections are disabled by its CSP.
No API key is needed. The page contains case data: share it only with the intended
review audience. This is a development review interface, not a blinded evaluation
instrument, cloud deployment or production fraud decision system.
