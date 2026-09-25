# Service source

This folder holds the fraud review service: a FastAPI analyst workspace that scores a
transaction with the selected XGBoost model, shows the evidence behind it, and records
analyst review decisions. The same code runs locally, in Docker, and on AWS Fargate; only
configuration changes. The investigation agent also lives here but runs offline as a
batch job and is not part of the deployed service.

## Components

| File | Role | In the container image |
| --- | --- | --- |
| `analyst_workspace.py` | FastAPI application: UI, review API, health endpoints, request boundary checks | Yes |
| `api.py` | `create_workspace_app()` entry point; also a separate development API, see below | Yes |
| `run_container_workspace.py` | Container launcher | Yes |
| `workspace_store.py` | Versioned review storage with append-only history | Yes |
| `database.py` | Connection layer: SQLite locally, PostgreSQL when `DATABASE_URL` is set | Yes |
| `fraud_scoring_native.py`, `fraud_scoring.py` | Scoring runtime and bundle verification | Yes |
| `models/scoring-model-v3/` | Deployed model bundle | Yes (v3 only) |
| `investigation_tools.py` | Case-scoped, read-only evidence tools | Yes |
| `case_summary.py` | Deterministic evidence summaries with citations | Yes |
| `local_review_demo.py`, `local_review_assets/` | Case preparation and UI assets | Yes |
| `run_analyst_workspace.py` | Local launcher | No |
| `anthropic_agent.py` | LLM investigation agent, run offline | No |

`models/scoring-model-v1` and `models/scoring-model-v2` are earlier selection stages, kept
because their evidence records reference them. Only v3 is shipped.

## Running it

In Docker, with the same hardening used in production (read-only filesystem, all
capabilities dropped, non-root user):

```bash
docker compose -f compose.workspace.yaml up --build
```

Without Docker, from the repository root:

```bash
python src/run_analyst_workspace.py --scoring model     # real v3 model
python src/run_analyst_workspace.py --scoring fixture   # fixed illustrative score, no XGBoost
```

Both serve `http://127.0.0.1:8765`. Fixture mode labels its score as illustrative and
states that the model was not run. Model mode fails at startup if the bundle does not
verify; it never falls back to the fixture.

The tests need no data download, cloud account or API key:

```bash
python -m unittest discover -s tests -p "test_*.py"
```

## Analyst workspace

The workspace serves one synthetic transaction (`data/synthetic/local-review-case.json`),
scored live by the v3 model, with its evidence and a deterministic summary.

| Route | Behaviour |
| --- | --- |
| `GET /` , `/app.css`, `/app.js` | Analyst UI |
| `GET /livez` | Liveness for the load balancer; never queries the database |
| `GET /health` | Readiness, including a database read |
| `GET /api/session` | Reviewer identity and the write token |
| `GET /api/cases` | Review queue |
| `GET /api/cases/{id}` | Score, evidence, summary and review history |
| `POST /api/cases/{id}/reviews` | Save a review decision |

A review has a status (`in_review`, `needs_information`, `escalated`, `closed_no_action`)
and a note of up to 2,000 characters. Saves are versioned: each carries the revision it
was based on, and a stale revision returns 409 rather than overwriting someone else's
decision. Each save carries a request ID, so a retried request is not recorded twice.
A decision never changes a score, the evidence, or a fraud label.

Every save writes three things in one transaction: the history entry, the case's current
state, and a current-state projection. If any part fails, none is written.

Risk bands in the UI (Low below 0.30, Medium to 0.70, High above) are illustrative
display bands. They are not the fixed 1% review budget used to evaluate the model, and the
score is an uncalibrated ranking value, not a probability of fraud.

**Requests are checked before they reach the application.** Host and Origin headers must
match the configured values, writes need the session write token, request bodies are size
limited, text is rendered safely, and a restrictive Content-Security-Policy is set. Health
endpoints are exempt from the Host check because the load balancer addresses tasks by IP.

The reviewer is currently recorded as `local-demo-analyst` for every decision. Recording
the signed-in analyst requires the load balancer sign-in described in
`docs/aws-deployment.md` and a small change to read its identity header.

### Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | unset (SQLite) | `postgresql://…` selects PostgreSQL |
| `WORKSPACE_WRITE_TOKEN` | random per process | Shared token so any task accepts a save; at least 32 characters |
| `ALLOWED_HOSTS` | `127.0.0.1:8765` | Comma-separated Host values, such as the load balancer's DNS name |
| `ALLOWED_ORIGINS` | `http://127.0.0.1:8765` | Comma-separated origins allowed to write |
| `ACCESS_LOG` | off | `1` enables request logging |
| `TRUST_PROXY` | off | `1` reads client addresses from `X-Forwarded-For`; only behind the load balancer |

In AWS, `DATABASE_URL` and `WORKSPACE_WRITE_TOKEN` come from Secrets Manager, never from
the image or the task definition.

## Review storage

Without `DATABASE_URL` the workspace uses a local SQLite file. With it, PostgreSQL. The
same code serves both, so tests run offline while the deployed service shares one
database across tasks.

Two things differ by engine. Writers are serialised with `BEGIN IMMEDIATE` on SQLite and
a transaction-scoped advisory lock on PostgreSQL, so two tasks cannot both claim the same
revision. Reads use one snapshot (`REPEATABLE READ` on PostgreSQL), so a case view never
mixes a new revision with an old history. The PostgreSQL tests
(`tests/test_review_storage_postgres.py`) include sixteen concurrent writers across four
stores: exactly one succeeds and the rest receive a conflict.

A stored case snapshot is fixed. If the model or evidence changes, the service refuses to
start against the old database rather than attach old reviews to a different case.

## Scoring runtime

`fraud_scoring_native.py` loads `models/scoring-model-v3/` and scores raw transaction
records. The model is XGBoost with native categorical handling: 430 source fields
(381 numeric, 49 categorical) encoded into 755 model inputs, 600 boosting rounds.

| Bundle file | Purpose |
| --- | --- |
| `model.ubj` | XGBoost model in its native format |
| `preprocessing.json` | Training-fitted numeric statistics, category mappings and the input schema |
| `manifest.json` | Model version, file hashes, runtime versions and verification results |
| `synthetic-request.json` | Generated smoke-test input, not a real transaction |

```bash
python src/fraud_scoring_native.py --bundle src/models/scoring-model-v3 \
  --input src/models/scoring-model-v3/synthetic-request.json
```

**The bundle verifies itself before scoring.** Every file must match its recorded SHA-256
and size, the scoring code must match its recorded hash, and NumPy, pandas and XGBoost
must be the recorded versions. The container build runs this check, so an image that
cannot load the model cannot be built.

| Control | Threat addressed |
| --- | --- |
| Native XGBoost format, no pickle | Code execution when loading a tampered model |
| File hash and size checks | Silent substitution or corruption of model files |
| Symlinks rejected | Redirection to a file outside the bundle |
| Duplicate JSON keys and `NaN`/`Infinity` rejected | Parser confusion and invalid values |
| Exact dependency versions enforced | Behaviour drift from an unexpected library |
| Input keys must match the schema exactly | Unexpected or injected fields |
| Target, ID and time fields refused as inputs | Label or identifier leakage into scoring |

A request supplies every expected field, with `null` for missing values; categories are
strings with leading zeros preserved. Batches hold 1 to 4,096 records. The output per
record is the transaction ID, `fraud_score`, model version and feature set. The score is
an uncalibrated model output used for ranking; it never approves or declines a payment.

Because the runtime hashes its own source, `.gitattributes` stops Git converting line
endings in these files and in the bundle. Without that, a checkout on another platform
fails verification.

## Deterministic summaries

`case_summary.py` turns a case's verified evidence into fixed factual sentences, each
citing the exact value it states. It reads the evidence store only; it uses no model,
score or label, and needs no network access.

```bash
python src/case_summary.py --store data/processed/investigation-context-v1 --transaction-id 3480693
```

The workspace shows this summary for its case. It is also the baseline the investigation
agent is compared against: an LLM summary is only useful if it improves on this.

## Investigation agent

`anthropic_agent.py` investigates one transaction with Anthropic's Messages API. It runs
offline as a batch job; the deployed service makes no LLM calls.

| Setting | Value |
| --- | --- |
| Model | `claude-sonnet-5`; requested and returned identities must match |
| Tools | Three read-only tools bound to the case, each called once |
| Requests | At most four per case; no automatic retries |
| Output | JSON schema with 2 to 8 observations, an assessment, 1 to 5 uncertainties and 1 to 4 proposed checks |
| Condition | `evidence_only`: the agent never sees the score, rank or label |
| Versions | Prompt `anthropic_evidence_v4`, validation `citation_contract_v5` |

The model cannot choose a transaction, query, URL or time window. Every observation must
cite an approved field and its exact value, and tool text such as device strings is
treated as data, never as instructions. Advice is limited to manual review, requesting
information or escalation; the agent never approves or blocks anything.

A passing run means the protocol, output structure and cited values are correct. It does
not mean the reasoning is right or the advice useful: each trace records
`claim_entailment` and `recommendation_usefulness` as `NOT_EVALUATED`. The
`evidence_plus_score` condition is declared but not implemented, and no comparison of the
agent against the deterministic summary has been run yet.

```bash
python -m unittest discover -s tests -p test_anthropic_agent.py -v    # offline, no key needed
python src/anthropic_agent.py --transaction-id 3480693 --output <new-directory> --dry-run
```

A live run needs `ANTHROPIC_API_KEY` in the environment. Each run writes a full trace to a
fresh directory; traces contain case data and should be reviewed before sharing.

## Development API (not deployed)

`api.py` also defines `app`, an earlier development API over the 886-case validation
queue, exercised by `tests/test_case_api.py`. It is not mounted in the workspace and does
not run in the container. It has known weaknesses that the workspace does not: the client
supplies its own `reviewer_id`, notes have no length limit, its status values differ from
the workspace's, and it has no write token or origin check. Start the workspace with the
commands above, not `uvicorn api:app`.

## Limitations

- The deployed workspace serves one synthetic case; the full validation queue is available
  only through the development API.
- Every decision is recorded as `local-demo-analyst` until sign-in identity is wired in.
- Display bands are illustrative, not a validated operating threshold.
- Review history can be altered by anyone with direct database access; it is not a
  tamper-proof ledger.
- The agent's usefulness has not been evaluated.
