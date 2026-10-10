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
| Automated tests | 331, run in continuous integration against SQLite and PostgreSQL, plus a container build |
| Workflow on AWS | 17 of 17 functional checks through the load balancer: saving, safe retries, conflicts and input validation (27 September, before sign-in was added) |
| Security on AWS | 12 of 12 attacks stopped: network, application and IAM, then sign-in, ingestion restriction and HTTPS from outside the team |
| AI investigation on AWS | High-risk cases investigated by Claude Sonnet 5 in a worker service; a report is shown only if every cited value matches the evidence |
| Resilience on AWS | Losing a task: no failed request. A 9-minute database outage: the load balancer health check stayed at 100% and no task was replaced. Under load the service scaled from 2 to 4 tasks in about 6 minutes, 7,193 of 7,193 requests succeeding |
| Monitoring | Six alarms on the web service, AI worker queue and database. In two live tests the right alarm emailed the team and cleared: about 4 minutes after a database outage began causing errors, and 13 minutes after the AI worker was stopped |

Details and every supporting record: [`evidence/README.md`](evidence/README.md).

## Team

| Member | Student ID | Role |
| --- | --- | --- |
| Mowli | 2501922 | Fraud model, scoring, investigation agent, evaluation |
| Derrick | 2501159 | Ingestion, database, case APIs, notes and status updates, manifest and reproducibility |
| Daryl | 2503047 | Analyst dashboard, monitoring, report assembly |
| Russell | 2500721 | Cloud deployment, security, scaling and resilience |

Contributions: [`TEAM_CONTRIBUTIONS.md`](TEAM_CONTRIBUTIONS.md). AI use:
[`AI_USE_DECLARATION.md`](AI_USE_DECLARATION.md).

## Architecture

![Deployment architecture](evidence/architecture.png)

Analysts reach an Application Load Balancer over HTTPS and sign in with Amazon Cognito,
using a one-time code emailed to an SIT address. It routes to two Fargate tasks in
different availability zones, each running the analyst workspace with the model baked into
its image. Transactions arrive through an ingestion endpoint, are
scored on arrival and queued highest risk first for an analyst to review. Reviews are
stored in PostgreSQL in a private subnet with
no route to the internet. Secrets come from Secrets Manager, logs go to CloudWatch, alarms
email the team, and the task count scales between two and four. The service runs in
Singapore, `ap-southeast-1`, on a personal AWS account. High-risk cases are sent to an
Amazon SQS queue; a separate worker service asks Claude Sonnet 5, through Anthropic's API,
for a cited evidence summary, and stores it only if every citation checks out. Model
training runs offline. Step-by-step deployment:
[`src/infra/aws-deployment.md`](src/infra/aws-deployment.md).

## Using the deployed service

Open **https://fraud-review-alb-1291954329.ap-southeast-1.elb.amazonaws.com**.

1. The browser warns that the connection is not private: the certificate is self-signed.
   Choose **Advanced → Proceed**. Traffic is still encrypted.
2. Choose **Create an account**, enter an SIT email address
   (`@sit.singaporetech.edu.sg` or `@singaporetech.edu.sg`; other addresses are refused)
   and choose a password. Choosing **Sign in** before creating an account sends no code.
3. Enter the code emailed to you. **Check the junk folder**: it comes from an AWS address.
4. The workspace opens: the queue, each case's evidence, AI reports on High-risk cases,
   and the review form. Later visits need the email address and either a new code or the
   password.
5. To watch the pipeline live, download [`data/sample-transactions.json`](data/sample-transactions.json)
   (five synthetic transactions) and choose **Upload transactions**. They are scored and
   ranked at once (2 High, 1 Medium, 2 Low); reload after about a minute to see the AI
   reports on the High cases. Each upload creates new cases, so it can be repeated.
   Choose the **Transaction**, **Risk score** or **Received** heading to sort the queue.

## Quickstart

These need no data download, cloud account or API key.

```bash
python3.13 -m venv .venv
./.venv/bin/python -m pip install -r requirements.workspace.txt -r analytics/requirements.txt httpx
./.venv/bin/python -m unittest discover -s tests -p "test_*.py"
```

On Windows use `py -3.13 -m venv .venv` and `.\.venv\Scripts\python.exe`. Expect
`OK (skipped=14)`; the 14 PostgreSQL tests run when `TEST_DATABASE_URL` points at a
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
| Container | Docker, Debian 13 base image pinned by digest, non-root, read-only filesystem |
| AWS | ECS Fargate, Application Load Balancer, RDS PostgreSQL, SQS, Cognito, Lambda, Certificate Manager, Secrets Manager, ECR, CloudWatch, SNS, Application Auto Scaling, IAM |
| Delivery | GitHub Actions |
| Investigation agent | Anthropic Messages API, `claude-sonnet-5`, called from a worker service in AWS |
| Data | IEEE-CIS Fraud Detection, Vesta Corporation, via Kaggle |

## Repository

The layout follows the submission structure in the project brief.

| Path | Contents |
| --- | --- |
| `README.md`, `project_manifest.yaml` | This entry point; the machine-readable summary and evidence paths |
| `report.pdf` | The project report |
| `src/` | Service, scoring runtime, storage, investigation worker and agent ([`src/README.md`](src/README.md)); `src/infra/` holds the AWS deployment runbook and the Cognito sign-up function; `src/.env.example` lists every setting |
| `Dockerfile.workspace`, `compose.workspace.yaml`, `requirements.workspace.txt` | Container build, local run and pinned dependencies, kept at the root as the Docker build context |
| `data/` | Data description, field dictionary, database schema, one synthetic case and a five-transaction synthetic upload sample; raw data is not committed |
| `analytics/` | Data validation, split, feature audit, training, selection and evaluation, with their requirements |
| `evidence/` | Test records, configuration exports, screenshots and the architecture diagram; start at [`evidence/README.md`](evidence/README.md) |
| `tests/` | 331 automated tests; `tests/scripts/` holds the repeatable checks run against AWS (functional, availability, load, replay) |
| `TEAM_CONTRIBUTIONS.md`, `AI_USE_DECLARATION.md`, `video_link.txt` | Declarations and the optional video link |
| `.github/workflows/` | Continuous integration |

## Known limitations

- Held-out performance is below the validation result (average precision 0.533 against
  0.604). Selection optimism, the time gap and label maturity may all contribute; the data
  cannot separate them.
- Labels are reported chargebacks, some propagated by the provider to linked
  transactions. They are not independently verified outcomes.
- Many model inputs are masked fields engineered by the provider. Whether they would be
  available at a real scoring moment is not established.
- Analysts sign in individually, but every decision is still recorded as
  `local-demo-analyst`; the application does not yet read the signed-in identity.
- A card's earlier activity covers only transactions the service has received.
- Scores are uncalibrated and used for ranking. The UI's Low, Medium and High bands are
  illustrative, not a validated threshold.
- The investigation agent's citations and protocol are verified, but its usefulness
  compared with the deterministic summary has not been evaluated.
- HTTPS uses a self-signed certificate, since no domain is registered: traffic is
  encrypted, but browsers show a warning and cannot verify the server.
- The database runs in one availability zone, because Multi-AZ requires a paid account
  plan. The service stays up while the database is down, but no review can be saved.
- Tasks run in public subnets rather than behind a NAT gateway, saving about a dollar a
  day per zone. Their security group admits nothing except the load balancer.
