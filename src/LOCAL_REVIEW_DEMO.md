# Local synthetic analyst review demo

This additive integration demo reuses the existing native scoring runtime, case-scoped evidence tools and deterministic summary. It provides the approved white Risk insights card, a synthetic case, an analyst status/note form and a persisted review history. Derrick can adapt its API/storage contract; it does not replace the team's cloud/backend work.

No existing model, source implementation, split or historical experiment report is changed. No model is trained, no held-out result is measured and no LLM is called.

## Install these additions

Merge the ZIP's `src/`, `data/`, `tests/` and `evidence/` folders into the repository root. The files are new; if any already exist locally, inspect the difference before replacing your work. Run commands from the repository root. Existing project files `src/case_summary.py`, `src/investigation_tools.py`, the native scorer and V3 bundle are prerequisites.

## First run: existing verified V3 scorer

Use your existing pinned Windows environment. The bundle's exact runtime/version checks stay enabled; no automatic fixture fallback hides a model failure.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_local_review_demo.py -v
.\.venv\Scripts\python.exe src/local_review_demo.py --scoring model
```

Open `http://127.0.0.1:8765`. The model produces the score for this complete synthetic record; it may be Low. The demonstration does not force a High result. The risk label uses illustrative display bands, not the validated top-1% queue policy. The artificial record contains many missing/unknown features and is not a model performance benchmark.

Choose a status, enter a note and click **Save review**. Click **Reload saved case**. Stop the server with Ctrl+C, run the same command again and reopen the URL. The decision and activity history should still be present. State is stored under `data/processed/local-review-model-v1/review.sqlite`, which should remain uncommitted.

The bundled synthetic case has two strictly earlier matching records (amounts 40 and 90), a current amount of 350, and no identity row. Current transaction features and evidence facts come from the same request. The current amount is excluded from its history.

## Portable offline fixture mode

This mode needs only Python's standard library and the existing two evidence/summary modules. It uses a fixed **illustrative 0.72 score**, explicitly marked `synthetic_fixture` with no model version. It is a workflow test, not an XGBoost result.

```powershell
.\.venv\Scripts\python.exe src/local_review_demo.py --scoring fixture
```

Its separate state directory is `data/processed/local-review-fixture-v1`. Stop the other server first, or choose another `--port`. No API key, cloud login, Kaggle download or paid purchase is needed. Do not change a model-mode error into a fixture PASS without identifying the mode in evidence.

## Automated functional evidence

The verifier starts a real loopback HTTP server, reads a case, checks rejection of a write without the local token, saves a decision, retries its request ID, stops the server, recreates the store/server and reads the persisted decision. It checks that scoring/evidence did not change.

```powershell
.\.venv\Scripts\python.exe src/local_review_demo.py --scoring fixture --verify
$LASTEXITCODE
```

Expected: PASS, exit 0, `evidence/local-review-fixture.json`. The verification run uses a fresh directory; use a new `--state-dir` on another attempt to preserve previous decisions:

```powershell
.\.venv\Scripts\python.exe src/local_review_demo.py --scoring model --verify --state-dir data/processed/local-review-model-check-001 --report evidence/local-review-model.json
$LASTEXITCODE
```

A failed run replaces its own prior PASS report with FAIL. It does not clear existing analyst state. Reports cannot overwrite protected source/model/sample inputs. Fixture verification can also run with `python -S` to demonstrate absence of third-party dependencies.

## API/storage handover to Derrick

| Route | Purpose |
| --- | --- |
| `GET /api/session` | Local demo actor, ephemeral write token, optional compatible recorded model evaluation |
| `GET /api/cases` | One synthetic case's score and review state |
| `GET /api/cases/{id}` | Immutable scoring/evidence/template plus mutable review state |
| `POST /api/cases/{id}/reviews` | Save one analyst review atomically |
| `GET /health` | Local server/SQLite reachability check |

POST fields are exactly `status`, `note`, `expected_revision` and a UUID `request_id`. Status is one of `in_review`, `needs_information`, `escalated`, `closed_no_action`. Notes must contain 1–2000 nonblank characters. The server owns actor/time. A save increments revision and appends history in one SQLite transaction. A repeated identical request ID does not append a second decision; changed content under the same ID or a stale revision returns 409. IDs/values are bound SQL parameters. A review never updates a score, evidence snapshot or fraud ground-truth label.

`cases` stores an immutable JSON snapshot and hash plus current review status/revision. `reviews` stores the append-only API history, actor/time and request identity. The local file owner can still edit the database: this is not a cryptographically tamper-proof audit ledger. If model/evidence/input changes, choose a fresh state directory; old reviews are not silently reassigned.

The frontend uses textContent for source values and notes. Requests use same-origin JSON with a random local write token; host validation and loopback binding reduce cross-origin attacks. These measures are **not user authentication or cloud authorisation**. The actor is explicitly `local-demo-analyst`. Do not deploy this standard-library demonstration server publicly. Cloud work needs the proper service framework, HTTPS, authenticated identities, case-level authorisation, managed persistence and monitored job handling.

## Review semantics and remaining work

- Risk bands: Low <0.30, Medium 0.30–<0.70, High ≥0.70, labelled illustrative. Validate an actual operating policy separately before production use. Scores are not calibrated fraud probabilities.
- The investigation is the existing deterministic template with exact cited evidence, not a live or replayed Claude answer. Future integration can replace/add a validated agent result through a job API; never relabel the template as Claude output.
- Model evaluation displays only a compatible existing V3 validation report. These historical metrics do not measure the synthetic case or live service.
- No model score/label enters the evidence-only summary. Evidence facts are not a causal explanation of the model score.
- Tested restart is orderly server/store recreation, not power-loss recovery, load testing, cloud failover or high availability.
- Keep generated DBs under ignored `data/processed/`. Commit the new runtime/assets, synthetic sample, tests, this guide and evidence records from runs you actually execute.
- Existing LF/CRLF report-fingerprint issues in the research pipeline remain a separate task. This integration path calls the frozen scoring runtime directly and does not rewrite those reports.
