# Direct Anthropic agent protocol verification

## Objective and setup

Verify the direct Messages API integration, case-bound tool execution, exact
citation values, bounded requests and failure recording. Use simulated API replies
with the real synthetic SQLite evidence fixture from `tests/test_case_summary.py`.
The suite performs no network inference and requires no API key, credit or Kaggle
files. Keep that fixture file alongside this suite.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_anthropic_agent.py -v
```

## Expected outcomes

| Area | Expected outcome |
| --- | --- |
| Native protocol | Separate system prompt; assistant content blocks; matching tool-result user message; final JSON schema |
| Reasoning continuity | Preserve opaque thinking signature blocks unchanged |
| Sequential tools | All three tools and final summary complete within four requests |
| Tool scope | Reject extra arguments, other cases, unknown/repeated tools and duplicate call IDs |
| Whole-batch validation | Malformed later call prevents any execution in that batch |
| Failure handling | Early summary, truncation, refusal, unexpected model or absent token usage cannot pass |
| Citations | Reject wrong case, unsupported pointer, changed value/type or executable decision |
| Claim-check limitation | Unsupported prose can pass scalar checks; mark entailment unmeasured and require human review |
| Untrusted source text | Instruction-like device text cannot enlarge the application tool allowlist; no claim of measured live-model resistance |
| HTTP transport | Direct endpoint, API version and authentication headers; bounded response reading; redirects disabled |
| Error privacy | Sanitized HTTP/network errors; no automatic retry or saved key |
| CLI | Dry run makes no API call; missing key produces FAIL; existing output remains intact |
| Failed live attempt | Simulated transport failure leaves FAIL, request timing and no successful summary |

## Actual development execution

Date: 2026-09-15 UTC. Linux, Python 3.12.14; standard-library test runtime.

```text
python -m unittest discover -s tests -p test_anthropic_agent.py -v
Ran 14 tests in 0.197s
OK
```

That first run covered the 14 tests then written; the suite has since grown to 32, all run
in continuous integration. The transport test mocks the HTTP opener: it verifies request
construction, not a provider response.

## Live use on AWS

In the deployed service the investigation worker (`src/run_agent_worker.py`) runs this agent
against Anthropic's API for every High-risk case the service receives. A report is stored
and shown only when every check passes. Monitoring Test D (`evidence/monitoring.md`) shows
the live path end to end: two High-risk cases queued, investigated once the worker
restarted, and shown with AI reports (`evidence/screenshots/2026-10-10-11i-reports-after-restart.png`).

## Evidence and limitations

Implementation: `src/anthropic_agent.py`.
Tests: `tests/test_anthropic_agent.py`.
Runtime instructions: `src/README.md`, section Investigation agent.
Each live run stores its trace in the review database with the report.

Offline tests demonstrate application controls on the tested fixtures. They do
not measure Claude accuracy, free-text entailment, recommendation usefulness,
real prompt-injection resistance or held-out performance. The live reports show the
agent works end to end; whether its reports help analysts has not been evaluated.
