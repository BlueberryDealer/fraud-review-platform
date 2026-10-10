# Local synthetic review workflow — development verification

## Objective

Verify one synthetic transaction can be scored (or explicitly use a fixture score), investigated with the real deterministic evidence tools, reviewed through local HTTP, and reopened with its analyst decision intact. Model scores/evidence must remain immutable through review updates.

## Scope and commands

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_local_review_demo.py -v
.\.venv\Scripts\python.exe src/local_review_demo.py --scoring fixture --verify
$LASTEXITCODE
```

The recorded execution below used Linux, Python 3.12.14, with no third-party packages for this demo. The same tests now run on every push in continuous integration.

## Actual result

13 tests passed in 8.587 seconds. A separate real HTTP verification returned PASS for case retrieval, missing-token rejection, review save, duplicate-request handling, persistence after server/store restart, unchanged scoring/evidence and template citation checks. That verification used the explicit fixture score; it did not execute XGBoost or an LLM.

| Check | Expected and observed |
| --- | --- |
| Scope | Fixture explicitly labelled; no model version or live LLM claim; evidence contains no score/label |
| Evidence | Real evidence runtime finds 2 matching earlier rows, amount sum 130; template citations validate |
| Persistence | Saved decision survives stopped/recreated HTTP server and SQLite connection |
| Duplicate requests | Same payload/key returns original effect without a second revision; changed payload/key reuse rejected |
| Concurrent stale edits | Exactly one of two revision-0 writes succeeds; the other receives 409 |
| Local request controls | Wrong Origin/Host or missing write token rejected; these are not cloud authentication |
| Validation | Invalid fields/status/note/revision/UUID, duplicate JSON keys, nonfinite JSON and oversized bodies rejected |
| Data separation | Notes containing SQL/HTML are retained as plain data; score and evidence unchanged |
| File protection | Unrelated state, changed case, unsafe report path and reusing verification state rejected |
| Failure record | A missing sample replaces an earlier PASS report with FAIL without deleting prior decisions |
| Model adapter | Injected scorer test verifies request forwarding and score propagation; this is not a real V3 inference test |

## Limitations and next evidence

JavaScript syntax was checked with Node. HTML/static routes and HTTP headers were checked automatically. Browser layout and interaction were later exercised on the deployed service (`evidence/test-functional.md`, monitoring Test D). The real v3 scoring path is verified in the container run (`evidence/test-workspace-container.md`); no runtime version check was bypassed here.

This record alone does not establish cloud deployment, sign-in, service scale, calibrated risk bands, model accuracy or agent usefulness; those are covered, or stated as limits, in the other records. It provides functional integration evidence and a contract for the backend/frontend owners.
