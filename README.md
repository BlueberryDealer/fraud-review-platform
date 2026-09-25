# Fraud review platform

INF2006 Cloud Computing and Big Data, P2 Group 3.

Card-not-present fraud is rare, about 3.5% of transactions in this data, so a fraud
team cannot review everything and raw model accuracy says little. Analysts need a short
ranked queue of the transactions most likely to be fraud, the evidence behind each case,
and a place to record decisions. This service scores transactions with a gradient-boosted
model trained on real anonymised payment data, fills a fixed review budget with the
highest-risk cases, shows verifiable evidence for each, and keeps an auditable history of
every analyst decision. The model advises; a person decides.

## Results

| | |
| --- | --- |
| Held-out average precision | **0.533** (95% interval 0.516–0.551), fifteen times the constant-prior baseline of 0.035 |
| Review budget of 886 alerts | **777 labelled fraud** (precision 87.7%), against 24 for the baseline |
| Evaluation | 88,581 test transactions, read once after the model was chosen on a separate validation period |
| Automated tests | 277, run on every push against SQLite and PostgreSQL, plus a container build |

Details and every supporting record: [`evidence/README.md`](evidence/README.md).

## Team

| Member | Student ID | Role |
| --- | --- | --- |
| Mowli | 2501922 | Fraud model, scoring, investigation agent, evaluation |
| Derrick | 2501159 | Ingestion, database, case APIs, reproducibility |
| Daryl | 2503047 | Analyst dashboard, monitoring, report assembly |
| Russell | 2500721 | Cloud deployment, security, scaling and resilience |

Contributions: [`TEAM_CONTRIBUTIONS.md`](TEAM_CONTRIBUTIONS.md). AI use:
[`AI_USE_DECLARATION.md`](AI_USE_DECLARATION.md).

## Architecture

![Deployment architecture](evidence/architecture.png)

Analysts reach an Application Load Balancer from allowlisted addresses. It routes to two
Fargate tasks in different availability zones, each running the analyst workspace with
the model baked into its image. Reviews are stored in a Multi-AZ PostgreSQL database in
private subnets. Secrets come from Secrets Manager, logs and alarms go to CloudWatch, and
the task count scales between two and four. Model training and the investigation agent run
offline; the deployed service makes no LLM calls. Step-by-step deployment:
[`docs/aws-deployment.md`](docs/aws-deployment.md).

## Quickstart

These need no data download, cloud account or API key.

```bash
python3.13 -m venv .venv
./.venv/bin/python -m pip install -r requirements.workspace.txt -r analytics/requirements.txt httpx
./.venv/bin/python -m unittest discover -s tests -p "test_*.py"
```

On Windows use `py -3.13 -m venv .venv` and `.\.venv\Scripts\python.exe`. Expect
`OK (skipped=11)`; the 11 PostgreSQL tests run when `TEST_DATABASE_URL` points at a
disposable database.

Run the service in Docker, with the same hardening used in production, then open
`http://127.0.0.1:8765`:

```bash
docker compose -f compose.workspace.yaml up --build
```

Without Docker, `python src/run_analyst_workspace.py --scoring fixture` serves the same
workflow with a fixed illustrative score. Retraining or re-scoring the real data needs the
Kaggle files described in [`data/README.md`](data/README.md) and the pipeline in
[`analytics/README.md`](analytics/README.md).

## Technology

| Area | Tools |
| --- | --- |
| Model | Python 3.13, XGBoost 3.0.5, scikit-learn 1.8.0, pandas 3.0.5, NumPy 2.5.3 |
| Service | FastAPI 0.141.1, Uvicorn 0.53.0 |
| Storage | PostgreSQL through psycopg 3.3.6 in the cloud; SQLite locally and in tests |
| Container | Docker, base image pinned by digest, non-root, read-only filesystem |
| AWS | ECS Fargate, Application Load Balancer, RDS PostgreSQL Multi-AZ, Secrets Manager, ECR, CloudWatch, Application Auto Scaling; Cognito optional |
| Delivery | GitHub Actions |
| Investigation agent | Anthropic Messages API, `claude-sonnet-5`, run offline |
| Data | IEEE-CIS Fraud Detection, Vesta Corporation, via Kaggle |

## Repository

| Path | Contents |
| --- | --- |
| `project_manifest.yaml` | Machine-readable summary and evidence paths |
| `src/` | Service, scoring runtime, storage and agent; see [`src/README.md`](src/README.md) |
| `analytics/` | Data validation, split, feature audit, training, selection and evaluation |
| `data/` | Data description, field dictionary and one synthetic case; raw data is not committed |
| `evidence/` | Test records and generated results; start at [`evidence/README.md`](evidence/README.md) |
| `tests/` | 277 automated tests |
| `docs/` | AWS deployment runbook and editable architecture diagram |
| `.github/workflows/` | Continuous integration |

## Known limitations

- Held-out performance is below the validation result (average precision 0.533 against
  0.604). Selection optimism, the time gap and label maturity may all contribute; the data
  cannot separate them.
- Labels are reported chargebacks, some propagated by the provider to linked
  transactions. They are not independently verified outcomes.
- Many model inputs are masked fields engineered by the provider. Whether they would be
  available at a real scoring moment is not established.
- The deployed workspace serves one synthetic case, and records every decision as
  `local-demo-analyst` until analyst sign-in is connected to the audit trail.
- Scores are uncalibrated and used for ranking. The UI's Low, Medium and High bands are
  illustrative, not a validated threshold.
- The investigation agent's citations and protocol are verified, but its usefulness
  compared with the deterministic summary has not been evaluated.
- AWS Academy Learner Lab restricts NAT gateways and custom IAM roles, so tasks run in
  public subnets behind a restrictive security group and use the lab's pre-made role.
