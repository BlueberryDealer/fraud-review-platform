# Investigation evidence tool verification

## Objective

Verify case-scoped facts and strictly earlier `card1` histories, preserving the
existing event-time definition. Confirm that model outputs and fraud labels do
not enter agent-facing evidence, and that the builder accepts only a verified
queue population with unchanged source fingerprints.

## Setup and reproduction

Use the existing analytics environment from the repository root:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_investigation_tools.py -v
.\.venv\Scripts\python.exe analytics/build_investigation_context.py
$LASTEXITCODE
```

The synthetic tests need no Kaggle download or API key. The builder integration
fixture invokes the real split CLI and constructs a controlled queue reference;
it does not rerun model fitting or the entire native queue pipeline.

The full build requires the raw training CSVs, fixed split artifacts and the
verified V3 queue outputs. It never changes those input artifacts.

To inspect one full-dataset case after a successful build:

```powershell
$caseId = (Import-Csv .\data\processed\validation-review-v3\review_queue.csv | Select-Object -First 1).TransactionID
.\.venv\Scripts\python.exe src/investigation_tools.py --store data/processed/investigation-context-v1 --transaction-id $caseId
$LASTEXITCODE
```

The runtime reads its SQLite store using the Python standard library. Analytics
dependencies are needed for building and testing, not for these runtime queries.

## Expected outcomes

| Area | Expected result |
| --- | --- |
| Window boundaries | Include the lower boundary; exclude equal and later times |
| Independent comparison | Match the earlier sliding-window history implementation on the synthetic boundary fixture |
| Missing groups | Unknown aggregates for missing `card1`; zero count/sum for a known empty window |
| Code preservation | `001` and `1` remain separate groups |
| Related rows | Stable time/ID ordering with an enforced integer limit |
| Source semantics | Preserve missing identities; treat device text as untrusted data |
| Leakage checks | All label changes and later-event changes leave an earlier case's evidence unchanged |
| Current amount | Changing the current amount cannot change its own prior history |
| Row order | Reordering source rows leaves the tested evidence unchanged |
| Read-only store | Reject writes and changed database bytes |
| Standalone runtime | Execute successfully under isolated Python with only the runtime file and store |
| Builder | Store development events only and emit evidence for every controlled queue case |
| Failures | Reject altered source/queue bytes, replace stale PASS reports and protect existing outputs |

## Actual local execution

Date: 15 September 2026 (UTC).
Linux, Python 3.12.14, pandas 2.2.3 and SQLite 3.53.1.

The first test run exposed an omitted SQLite `uri=True` connection option.
The runtime was corrected to open its read-only file URI explicitly. The complete
suite was then rerun:

```text
Ran 12 tests in 9.252s
OK
```

The builder fixture contains 240 source transactions: 168 training,
36 validation and 36 test rows. Its context store contains 204 development rows
and one controlled review case. A separate nine-event development fixture tests
exact history boundaries against the earlier implementation.

## Actual Windows and full-dataset execution

Date recorded: 15 September 2026 UTC. User-supplied Windows PowerShell output;
project environment Python 3.13.12. The local run above did not have the full
Kaggle CSVs; the following results were obtained separately on Windows.

```text
Ran 12 tests in 7.606s
OK

Investigation context: PASS
Development transactions: 501,959
Review cases with evidence: 886
Labels, model scores and ranks absent from case payloads; no LLM called.
Exit code: 0
```

The standalone query for transaction `3480693` also exited with zero. It reported
recorded amount `350.0`, an available identity record, and a known `card1` group
with zero earlier matching events in the supplied 24-hour window. The sum was
zero; mean, maximum and event times were null. The recent-event list was empty.
The window was `[12789157, 12875557)` in relative seconds.
This is an empty observed window, not proof of legitimacy or a first-ever purchase.

## Artifacts and scope

- Builder: `analytics/build_investigation_context.py`
- Runtime: `src/investigation_tools.py`
- Tests: `tests/test_investigation_tools.py`
- Field and tool contract: `data/INVESTIGATION_EVIDENCE.md`
- Full-run report: `evidence/investigation-context.json`
- Store and case payloads: `data/processed/investigation-context-v1/`

The facts and history are evidence, not a fraud determination. This stage does
not implement a narrative template, recommendations, an LLM agent, cloud access
controls or a service endpoint. Testing literal source-text handling does not
establish prompt-injection resistance for a future LLM.
