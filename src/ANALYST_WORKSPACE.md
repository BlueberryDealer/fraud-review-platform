# Integrated local analyst workspace

The approved UI is served by FastAPI. Its risk score and evidence come from the existing synthetic-case adapter, and review writes use the backend SQLite layer with transactional history. This is the local single-case integration milestone, not an AWS deployment.

## Run from the repository root

Use the existing Python 3.13 environment with `src/requirements.txt` installed, including FastAPI and Uvicorn. The existing local review assets, synthetic sample, evidence tools, summary module and V3 model bundle are prerequisites. Do not retrain the model.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_case_api.py -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_local_review_demo.py -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_analyst_workspace.py -v

.\.venv\Scripts\python.exe src/run_analyst_workspace.py --scoring model
```

Open **http://127.0.0.1:8765**. Stop another demo using that port first, or select `--port 8766` and use the corresponding URL. Use the exact 127.0.0.1 address; other Host values are rejected.

Model mode runs the unchanged verified V3 runtime at startup. A missing or incompatible model fails startup, without substituting a fixture. Model training and evaluation are not performed. This synthetic record can receive a low score; the UI does not force a high result.

To exercise the workflow without model dependencies or an API key, explicitly select fixture mode (FastAPI/Uvicorn and the backend's pandas import are still required):

```powershell
.\.venv\Scripts\python.exe src/run_analyst_workspace.py --scoring fixture
```

Fixture mode labels its fixed 0.72 as illustrative and states that XGBoost was not executed. The original `src/local_review_demo.py --scoring fixture` remains the separate standard-library-only demonstration.

## Check the end-to-end workflow

1. Confirm the queue row, High/Medium/Low gauge, recorded facts and earlier activity load.
2. Open **AI Agent report**. It explicitly says **AI report not generated**; its current content is the evidence template with citations.
3. Select a review status, enter a note and save. Revision increments and a history item appears.
4. Reload the case. Stop the server with Ctrl+C, restart with the same command and reopen the page. The saved review remains.
5. To check stale edits, open the case in two tabs. Save in one, then submit the old revision from the second. It should ask you to reload rather than overwrite the first review.

High/Medium/Low bands are illustrative (<0.30, 0.30–<0.70, ≥0.70). The gauge displays score × 100, not a calibrated fraud probability or the validation top-1% policy. The model-evaluation tab remains absent.

## Backend and data contract

`api.create_workspace_app()` is the integrated entry point; the launcher runs that app on loopback. `analyst_workspace.py` adapts the existing UI contract to FastAPI. `workspace_store.py` uses shared connection/schema/write helpers in Derrick's `database.py`.

| Route | Behaviour |
| --- | --- |
| GET / | Approved analyst UI |
| GET /app.css, /app.js | Exact approved local assets |
| GET /health | FastAPI and workspace database readiness |
| GET /api/session | Local demo actor and ephemeral write token |
| GET /api/cases | Single synthetic review queue |
| GET /api/cases/{id} | Score, evidence, template and saved review history |
| POST /api/cases/{id}/reviews | Versioned, idempotent review save |

The existing `api.app` and legacy development endpoints remain intact for their existing tests/callers. They are **not mounted in the workspace application**; their old unversioned write endpoint cannot bypass the workspace history. Launch the workspace using the supplied command, not `uvicorn api:app`. A later backend consolidation should retire the older contract deliberately.

Write body: `status`, `note`, `expected_revision`, `request_id` only. Supported statuses match the approved UI: `in_review`, `needs_information`, `escalated`, `closed_no_action`. These are workflow decisions; they do not block payments or change ground-truth labels. Actor and time are assigned by the server. The actor is explicitly `local-demo-analyst`, not an authenticated user.

In one SQLite transaction, each successful write appends `workspace_reviews`, updates `workspace_cases` revision/status, and updates the existing `case_reviews` current-state table. Reusing an identical request ID does not append a duplicate. Changed content under the same ID or a stale revision returns 409. A failed projection write rolls back all three changes. Reads obtain a consistent database snapshot.

Default state paths:

- Model mode: `data/processed/analyst-workspace-model-v1/reviews.sqlite`
- Fixture mode: `data/processed/analyst-workspace-fixture-v1/reviews.sqlite`

These are separate from the older demo database and development review database. Previous reviews are not automatically migrated. An existing unrelated database or a changed immutable case/model/evidence snapshot is rejected. To start another experiment, use `--database data/processed/analyst-workspace-model-v2/reviews.sqlite`; retain earlier state for its original case. Generated databases remain uncommitted.

## Verified scope and remaining work

Development run on Linux: 30 tests passed (7 backend, 13 original demo, 10 integration), including real HTTP requests to a Uvicorn subprocess and reopening an acknowledged save after that process was terminated and started again. This does not simulate power loss during a write or AWS failover. Exact environment/results are in `evidence/analyst-workspace-development.json`.

Fixture workflow and model-failure behaviour were tested here. Actual V3 inference, Windows execution and rendered browser appearance must be checked in the user's environment. The approved HTML/CSS/JS bytes were reused; the page's local backend badge changes when served. No screenshot-based visual verification is claimed.

This local service has Host/Origin checks, a session write token, request-size limits, safe text rendering and a restrictive CSP. These are not user authentication or multi-tenant authorization. Do not expose it publicly. Cloud hosting still requires authenticated analysts, case authorization, shared persistent storage, deployment configuration, health checks, monitoring and recovery evidence. Local SQLite is not the planned RDS Multi-AZ database.

Live Anthropic job handling, the full development review queue, browser usability checks, and Docker/AWS deployment remain separate milestones. No paid call, held-out evaluation, or model retraining occurs here. The same database owner can alter stored history directly; this is not a tamper-proof audit ledger.

Implementation references:
- https://fastapi.tiangolo.com/advanced/events/
- https://www.starlette.io/testclient/
- https://docs.python.org/3.13/library/sqlite3.html#how-to-use-the-connection-context-manager
