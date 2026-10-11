# Evidence catalogue

Every test result for the fraud review platform, grouped by assessment criterion. Each
row links a record (what was tested and why) to its machine-generated artefacts (what
actually ran). Records written by the team are `.md`; files written by the code are
`.json` and `.txt` and carry their own timestamps, hashes and environment.

**In summary:** 331 automated tests in 31 files, all passing on SQLite and on a live
PostgreSQL server. The selected model reaches an average precision of 0.533 on 88,581
held-out test transactions, fifteen times the constant-prior baseline. On AWS, twelve
attacks were each stopped by their control, losing a task caused no failed request, a
nine-minute database outage left the service's health check at 100%, and alarms emailed
the team during both that outage and a stopped AI worker. Every push runs the full suite
and a container build in continuous integration.

## Required test records

| Brief requirement | Record | Status |
| --- | --- | --- |
| Functional workflow test | [`test-functional.md`](test-functional.md) | Complete: 17 of 17 on AWS |
| Security control test | [`test-security.md`](test-security.md) | Complete: 12 of 12 attacks stopped on AWS, in two rounds |
| Data and AI validation test | [`test-data-ai.md`](test-data-ai.md) | Complete: held-out evaluation |
| Scalability or resilience test | [`test-resilience.md`](test-resilience.md) | Complete: task loss, two database outages and scale-out under load on AWS |
| Monitoring | [`monitoring.md`](monitoring.md) | Complete: alarms fired and cleared by email during a database outage and a stopped AI worker |
| Threat-control map | [`threat-control-map.md`](threat-control-map.md) | Complete: 42 threats, verified against the exported configuration |
| Architecture diagram | [`architecture.png`](architecture.png) | Complete: users, services, trust boundaries, data stores, observability and data flows; build, secrets and IAM in [`architecture-build-and-iam.png`](architecture-build-and-iam.png) |

## Deployed service on AWS

Run against the live service in `ap-southeast-1` between 25 September and 10 October 2026.

| Record | What it establishes | Result | Artefacts |
| --- | --- | --- | --- |
| [`test-functional.md`](test-functional.md) | The review workflow and input validation through the load balancer | 17 of 17 | `aws/2026-09-27-functional.txt`, `aws/2026-09-27-functional-rev7.txt`; 200 test-period transactions sent through ingestion: `aws/2026-09-27-replay.txt` |
| [`test-security.md`](test-security.md) | Network, application and IAM controls under direct attack, then sign-in and ingestion restriction from outside the team | 12 of 12 stopped | `aws/security-tests-public-2026-10-09.txt`, `aws/2026-09-26-security-tests-rev4.txt`, `aws/2026-09-26-security-tests.txt`, `aws/2026-09-25-iam-push-user-least-privilege.txt` |
| [`test-resilience.md`](test-resilience.md) | Task loss, database restart, database stop and start, scaling under load | No failed request on task loss; `/livez` 100% through a 9-minute outage; 2 → 4 tasks under load with 7,193 of 7,193 requests succeeding | `aws/2026-09-26-resilience-*.csv` and `.summary.txt`, `aws/2026-10-10-scaling-*` |
| [`monitoring.md`](monitoring.md) | Six alarms, email alerts, cost budget and log-based diagnosis | ALARM about 4 minutes after errors began (Test C) and 13 minutes after the worker stopped (Test D); OK on recovery; budget alert at 10% | `aws/config/alarms.json`, `aws/config/alarm-history-5xx.json`, `screenshots/2026-10-10-11*`, `screenshots/2026-10-10-12*` |
| [`threat-control-map.md`](threat-control-map.md) | Every threat traced to its control, configuration and test | Image scan reduced from 28 findings to 2, neither reachable (scans of images `1e119c1d9002` and `a7535bde89df`) | `aws/config/` |

`aws/config/` contains read-only exports of the deployed configuration.
Account IDs, addresses and email addresses are redacted where applicable.

The task-role exports captured on 11 October 2026 include trust policies,
inline permissions and attached-policy inventories:

- [Web task role](aws/config/iam-web-task-role-2026-10-11.json)
- [Investigation worker task role](aws/config/iam-agent-task-role-2026-10-11.json)

## Cloud data and analytics/AI

Model selection used the validation partition only. The initial held-out
predictive evaluation took place after V3 selection. On 11 October 2026,
we repeated the evaluation using the same frozen model to check
reproducibility, without retraining or changing the model settings.

| Record | What it establishes | Result | Run (UTC) | Artefacts |
| --- | --- | --- | --- | --- |
| [`test-data-validation.md`](test-data-validation.md) | Source schema, unique keys, valid labels and numeric fields | PASS | 2026-09-13 | `data-inspection.txt`, `test-inspect-unittest.txt` |
| — | Chronological 70/15/15 split, fixed before labels were examined | PASS | 2026-09-13 | `data-split.json` |
| [`test-dummy-baseline.md`](test-dummy-baseline.md) | Constant-prior floor | Validation AP 0.0343 | 2026-09-13 | `dummy-baseline.json`, `test-dummy-baseline-unittest.txt` |
| [`test-logistic-baseline.md`](test-logistic-baseline.md) | Logistic regression, 12 fields | Validation AP 0.1920 | 2026-09-13 | `logistic-baseline.json`, `test-logistic-unittest.txt` |
| [`test-xgboost-baseline.md`](test-xgboost-baseline.md) | XGBoost on the same 12 fields | Validation AP 0.2184 | 2026-09-13 | `xgboost-baseline.json`, `test-xgboost-unittest.txt` |
| [`test-feature-audit.md`](test-feature-audit.md) | Training-only audit of 419 candidate fields; 418 retained | PASS | 2026-09-13 | `feature-audit.json`, `test-feature-audit-unittest.txt` |
| [`test-expanded-comparison.md`](test-expanded-comparison.md) | 430 audited fields, matched logistic and XGBoost | Validation AP 0.4896 and 0.5175 | 2026-09-13 | `expanded-comparison.json`, `test-expanded-unittest.txt` |
| [`test-history-features.md`](test-history-features.md) | Strictly-earlier 24-hour `card1` history | PASS | 2026-09-13 | `history-features.json`, `test-history-unittest.txt` |
| [`test-history-ablation.md`](test-history-ablation.md) | Whether history improves the model | No gain: 0.5170 | 2026-09-14 | `history-ablation.json` |
| — | Bounded tuning of depth and rounds, plus a blend | Best 0.5671, depth 6, 600 rounds | 2026-09-14 | `model-search.json` |
| [`test-scoring-export.md`](test-scoring-export.md) | Promoted model saved with its preprocessing and reloaded | PASS | 2026-09-14 | `scoring-export.json`, `scoring-promotion.json` |
| [`test-categorical-search.md`](test-categorical-search.md) | Native categorical encoding against one-hot | Selected: 0.6037 | 2026-09-14 | `categorical-search.json` |
| — | Deployed v3 bundle exported and reloaded with identical predictions | PASS | 2026-09-16 | `native-scoring-export.json` |
| [`test-native-validation-queue.md`](test-native-validation-queue.md) | 886-alert review queue built from the v3 model | PASS, 822 labelled fraud | 2026-09-15 | `validation-queue-v3.json` |
| [`test-validation-queue.md`](test-validation-queue.md) | Earlier queue from the promoted one-hot model | PASS | 2026-09-14 | `validation-queue.json` |
| [`test-data-ai.md`](test-data-ai.md) | **One-time held-out test evaluation** | **Test AP 0.5334 (0.5161–0.5506)** | 2026-09-24 | `test-evaluation.json`, `confusion-matrix-test.png` |

**Model version note.** `validation-queue-v3.json` and `investigation-context.json`
record the v3 model as version `883794885…`; the deployed bundle and the held-out
evaluation record `028dc629…`. The queue was built on 15 September and the bundle was
re-exported on 16 September after `.gitattributes` fixed line-ending conversion, which
changed the recorded hash of the scoring runtime and therefore the version identifier.
The model is the same: validation average precision and the budget confusion matrix are
identical to every recorded digit in both reports.

## Investigation and case summaries

| Record | What it establishes | Result | Run (UTC) | Artefacts |
| --- | --- | --- | --- | --- |
| [`test-investigation-tools.md`](test-investigation-tools.md) | Case-scoped evidence tools; no model output or label exposed | PASS | 2026-09-15 | `investigation-context.json` |
| [`test-case-summary.md`](test-case-summary.md) | Deterministic summaries cite exact evidence values | PASS | 2026-09-15 | `template-summaries.json` |
| [`test-anthropic-agent.md`](test-anthropic-agent.md) | Agent protocol, case binding, citation checks and failure recording; runs live on AWS in the investigation worker | PASS offline; live reports in monitoring Test D | 2026-09-15 | `tests/test_anthropic_agent.py` (32 tests), `screenshots/2026-10-10-11i-reports-after-restart.png` |

The agent's protocol and citations are verified. Its usefulness compared with the
deterministic summary has not been evaluated.

## Cloud implementation and functionality

| Record | What it establishes | Result | Run (UTC) | Artefacts |
| --- | --- | --- | --- | --- |
| [`test-functional.md`](test-functional.md) | Review workflow and input validation through the load balancer | 17 of 17 on AWS | 2026-09-27 | `aws/2026-09-27-functional.txt`, `aws/2026-09-27-functional-rev7.txt` |
| [`test-local-review-demo.md`](test-local-review-demo.md) | Score, investigate and review one synthetic case end to end | PASS | 2026-09-15 | `tests/test_local_review_demo.py` |
| — | Analyst workspace over HTTP: queue, case view, versioned saves, closed cases, restart | PASS in CI | 2026-09-24 | `tests/test_analyst_workspace.py`, CI run below |
| — | Upload transactions from the workspace: sample scored by the real model, repeat uploads, token and origin checks, invalid files | PASS in CI | 2026-10-10 | `tests/test_uploads.py`, `../data/sample-transactions.json` |
| [`test-workspace-container.md`](test-workspace-container.md) | Hardened container: model parity and review history across restarts | PASS | 2026-09-23 | `workspace-container.json`, `workspace-container-development.json`, `workspace-container-helper-tests.txt` |
| — | PostgreSQL storage, including 16 concurrent writers | 11 of 11 PASS on 2026-09-24; the file now holds 14 tests, all run in CI | 2026-09-24 | `test-review-storage-postgres.txt` |

## Continuous integration

`.github/workflows/tests.yml` runs on every push and pull request. One job installs the
pinned dependencies on a clean Ubuntu 24.04 runner and runs every test against SQLite and
a PostgreSQL 16 service. The other builds the container, which fails if the model bundle
does not verify, and checks the service answers `/livez` under the production hardening
settings.

| Run | Commit | Unit tests | Container | Result |
| --- | --- | --- | --- | --- |
| 36001846867, 2026-09-24 | `14366fb` | 4 min 19 s | 1 min 22 s | Both passed |

The repository is private, so the run is recorded here rather than linked.

## Automated tests

| File | Tests | Covers |
| --- | ---: | --- |
| `test_inspect_data.py` | 10 | Source validation |
| `test_split_data.py` | 11 | Chronological split and fingerprints |
| `test_dummy_baseline.py` | 10 | Constant-prior baseline |
| `test_train_logistic.py` | 10 | Logistic regression and shared metrics |
| `test_train_xgboost.py` | 8 | XGBoost baseline |
| `test_profile_features.py` | 10 | Feature audit |
| `test_train_expanded.py` | 13 | Expanded features and matched comparison |
| `test_build_history.py` | 13 | Strictly-earlier history features |
| `test_train_history_ablation.py` | 12 | History ablation |
| `test_train_model_search.py` | 7 | Bounded model search |
| `test_train_categorical_search.py` | 11 | Native categorical search |
| `test_export_scoring_model.py` | 11 | Bundle export and reload |
| `test_promote_scoring_model.py` | 6 | Model promotion |
| `test_export_native_scoring.py` | 10 | Native bundle export |
| `test_build_validation_queue.py` | 7 | Validation queue |
| `test_build_native_validation_queue.py` | 9 | Native validation queue |
| `test_evaluate_test.py` | 9 | Held-out evaluation and single-use enforcement |
| `test_investigation_tools.py` | 12 | Evidence tools |
| `test_case_summary.py` | 9 | Deterministic summaries |
| `test_anthropic_agent.py` | 32 | Investigation agent: protocol, citations, API errors |
| `test_local_review_demo.py` | 13 | Synthetic review workflow |
| `test_analyst_workspace.py` | 13 | Analyst workspace |
| `test_functional_check.py` | 7 | The functional check against a real server, a deliberate failure, sign-in redirects and the session cookie |
| `test_ingestion.py` | 12 | Received transactions: scoring, evidence, queue order, duplicates, validation, schema upgrade |
| `test_replay_transactions.py` | 6 | Choosing test-period transactions and sending them in batches |
| `test_uploads.py` | 5 | The workspace upload: the sample file scored by the real model, repeat uploads, token and origin checks, invalid files |
| `test_deployment_readiness.py` | 11 | Shared write token, `/livez`, storage label, HTTP-safe request IDs, timeouts, and every module either service imports present in the image |
| `test_workspace_container.py` | 10 | Container helper |
| `test_review_storage_postgres.py` | 14 | PostgreSQL storage, concurrent ingestion and schema upgrade; skipped without `TEST_DATABASE_URL` |
| `test_cognito_presignup.py` | 7 | Sign-up limited to SIT addresses, including look-alike domains |
| `test_investigation.py` | 13 | Worker: queueing High-risk cases, retries, operator retry, reports reaching the analyst, score never sent |
| **Total** | **331** | |

Run them all with `python -m unittest discover -s tests -p "test_*.py"`. No data download,
cloud account or API key is needed.

## Held-out metric reproduction — 11 October 2026

`test-evaluation-reproduction-2026-10-11.json` records a repeatability check
using the frozen V3 model. The evaluation passed without fitting a model.

Model identity, average precision, ROC-AUC, Brier score, log loss and the
top-1% confusion matrix matched the original evaluation. The repeat reason
was recorded, and the original report fingerprint was preserved.

The procedure is documented in
[the analytics README](../analytics/README.md#reproduce-the-held-out-metrics).
This was a reproduction of an already-used test period, not a new untouched
test.

## Investigation queue configuration — 11 October 2026

Read-only exports record the deployed investigation queue and its
dead-letter queue:

- [Investigation queue](aws/config/sqs-investigations-2026-10-11.json)
- [Dead-letter queue](aws/config/sqs-investigations-dlq-2026-10-11.json)

The main queue has a 600-second visibility timeout, 20-second long polling,
four-day retention and a redrive threshold of four receives. Its redrive
target is `fraud-review-investigations-dlq`, which retains messages for
fourteen days. Both queues have SQS-managed server-side encryption enabled.

No explicit redrive allow policy was returned for the DLQ. Restricting
its source queues to the investigation queue remains a possible improvement.

These exports verify configuration, not a successful redrive or alarm
notification. Caught terminal model failures are recorded in the database
and their queue messages are deleted by the worker, as explained in
[monitoring.md](monitoring.md).

## Investigation worker deployment — 11 October 2026

[The ECS deployment export](aws/config/ecs-agent-deployment-2026-10-11.json)
records the worker service, its running task and the referenced task
definition.

At capture time, the service had one desired task, one running task and
no pending tasks. Both the service and running task referenced
`fraud-review-agent:9`, using image tag `7b0e40c4a215`. The running task's
image digest is included in the export.

The task uses the investigation worker IAM role and the shared execution
role. Its database URL and Anthropic API key are referenced through
Secrets Manager. `RETRY_FAILED_INVESTIGATIONS` is absent from both the
task definition and running-task overrides.

The container runs as user `10001:10001`, has a read-only root filesystem
and drops all Linux capabilities. Writable mounts remain available at
`/tmp` and `/state`. Deployment rollback is enabled.

This records a single running worker in `ap-southeast-1a`, rather than
simultaneous workers across two zones. No container health check is
configured, and ECS reports its health as `UNKNOWN`. Successful
investigation processing requires separate application-level evidence.

## Load balancer listener rules — 11 October 2026

[The listener export](aws/config/alb-listener-rules-2026-10-11.json)
records both listeners, their default actions and all rule priorities.

HTTP port 80 redirects to HTTPS port 443 with HTTP 301. On HTTPS,
priority 1 forwards `/api/transactions` only when the source matches
one of two configured IPv4 addresses. Priority 2 returns HTTP 403
for other requests to that path.

The default HTTPS rule authenticates through Cognito before forwarding
to the application, with an eight-hour session timeout. Machine ingestion
uses the address restriction and application ingest key instead of
Cognito sign-in.

This export verifies listener configuration. The associated request
tests are recorded in [test-security.md](test-security.md).

## Cognito and pre sign-up Lambda — 11 October 2026

[`cognito-presignup-2026-10-11.json`](aws/config/cognito-presignup-2026-10-11.json)
records the deployed user pool, application client, pre sign-up Lambda and
its permissions. The pool and client match the HTTPS listener configuration.
The pool allows password and email OTP sign-in; MFA is disabled.

The pre sign-up Lambda checks addresses against
`sit.singaporetech.edu.sg` and `singaporetech.edu.sg`. Its invocation policy
allows Cognito to invoke it from the recorded user pool. The client secret
was removed from the export; only its presence was recorded.

The [initial source comparison](aws/config/lambda-presignup-source-check-2026-10-11.json)
found different file hashes. The
[formatting check](aws/config/lambda-presignup-format-check-2026-10-11.json)
confirmed identical line contents and Python syntax trees. The deployed
file uses LF without a final newline; the repository copy uses CRLF with
a final newline.

The Lambda role uses AWSLambdaBasicExecutionRole. Its policy allows three
CloudWatch Logs actions with Resource "*", so logging permissions are
broader than the function's own log group.

These records verify configuration and source correspondence. They do
not establish that a fresh end-to-end sign-up or sign-in test passed.