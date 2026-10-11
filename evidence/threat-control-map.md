# Threat-control map

Each threat to the deployed service is mapped to the control that addresses it, where
that control is configured, how it was verified, and the risk that remains. Configuration
references point to text exports in `evidence/aws/config/`, taken from the live AWS
account between 26 September and 10 October 2026 and redacted. Test IDs refer to
`evidence/test-security.md` (S), `evidence/test-resilience.md` (A–C) and
`evidence/monitoring.md` (C, D).

**Summary.** The service is reachable from the internet so it can be marked, but every
page and API call requires Cognito sign-in over HTTPS, and only SIT email addresses can
create an account. The machine ingestion endpoint is limited to the team's addresses and
an ingest key. Behind that, the application checks hosts, origins and a write token; each
service's IAM role allows one action on one queue; secrets live only in Secrets Manager;
and the database is private. Every control that can be attacked from outside was attacked
directly and held; the rest are verified in the exported configuration. The largest
remaining risks are the self-signed certificate, the shared identity in the audit trail,
and the single-AZ database.

## Network

| ID | Threat | Control | Configured in | Verified by | Residual risk |
| --- | --- | --- | --- | --- | --- |
| N1 | Unknown parties use the service | Cognito authentication on the default HTTPS route, with eight-hour sessions. The pool allows password and email OTP sign-in. A pre sign-up Lambda limits registration to the two configured SIT domains. Machine ingestion has separate controls under N6 and P7 | `alb-listener-rules-2026-10-11.json`, `aws/config/cognito-presignup-2026-10-11.json`, `src/infra/cognito-presignup/` | Listener and Cognito configuration exports; deployed Lambda line contents and Python syntax match the repository; `tests/test_cognito_presignup.py` | An SIT email address does not establish membership of a fraud review team. MFA is disabled |
| N2 | Load balancer bypassed to reach tasks directly | `fraud-task-sg` admits port 8765 only from `fraud-alb-sg` | `security-groups.json`, `ecs-service.json` | S2 | Tasks hold public IPs for outbound access, since there is no NAT gateway; inbound is still blocked |
| N3 | Database reached from the internet | Private subnets with no internet route; public access disabled; `fraud-db-sg` admits 5432 only from `fraud-task-sg` and `fraud-agent-sg` | `rds.json`, `route-tables.json`, `rds-subnet-group.json`, `security-groups.json` | S3 | — |
| N4 | Compromised database sends data out | `fraud-db-sg` has no outbound rules | `security-groups.json` | Configuration | — |
| N5 | Malformed or smuggled HTTP headers | Load balancer drops invalid header fields | `load-balancer-attributes.json` | Configuration | — |
| N6 | Transactions injected from the internet | HTTPS priority 1 forwards `/api/transactions` only from two configured source addresses. Priority 2 returns 403 for other requests to that path, before authentication or application processing | `alb-listener-rules-2026-10-11.json`, HTTPS priorities 1 and 2 | Configuration export; S11 | Team addresses can change; the rule is updated by hand. Allowed callers still need the application ingest key |
| N7 | Traffic read or altered in transit | HTTPS on port 443; the HTTP listener redirects to HTTPS with HTTP 301 | `alb-listener-rules-2026-10-11.json` | Configuration export; S12 | **Self-signed certificate**: encrypted, but browsers cannot verify the server |

## Application

| ID | Threat | Control | Configured in | Verified by | Residual risk |
| --- | --- | --- | --- | --- | --- |
| P1 | Host header forgery | Requests must name the load balancer's host | `task-definition.json` (`ALLOWED_HOSTS`), `src/analyst_workspace.py` | S4 | — |
| P2 | Cross-site request forgery | Writes must come from the service's own origin | `task-definition.json` (`ALLOWED_ORIGINS`) | S5 | — |
| P3 | Writes without a session | Writes need a shared write token held in Secrets Manager | `task-definition.json`, `secret-write-token-metadata.json` | S6 | The page gives the token to anyone who can load it, so it guards against forged requests, not against allowed users |
| P4 | Script injection in the UI | Content-Security-Policy; text rendered as text, never as HTML | `src/analyst_workspace.py`, `src/local_review_assets/` | `tests/test_analyst_workspace.py` | — |
| P5 | Repudiation of review decisions | Append-only review history with revision, time and request ID | `src/workspace_store.py` | `tests/test_review_storage_postgres.py` | Every decision is recorded as one shared identity, `local-demo-analyst`, so a decision cannot be tied to a person |
| P6 | Conflicting or duplicated saves | Versioned saves reject stale revisions; request IDs make retries idempotent; writers are serialised | `src/workspace_store.py` | 16 concurrent writers, `tests/test_review_storage_postgres.py` | — |
| P7 | Unauthorised transactions injected into the queue | Machine clients need a separate ingest key plus the team-address rule N6; the workspace's upload button needs Cognito sign-in, the session write token and the page's own origin, and accepts at most 50 transactions | `src/analyst_workspace.py`, `task-definition.json` | `tests/test_ingestion.py`, `tests/test_uploads.py`, S11 | Any signed-in SIT user can add transactions; the ingest key is long-lived and rotated by hand |
| P8 | Malformed or oversized input | 1 to 50 transactions and 2 MB per request; exact envelope; full scorer schema; the whole request is validated and scored before anything is stored | `src/analyst_workspace.py`, `src/case_builder.py` | `tests/test_ingestion.py` | — |
| P9 | A received transaction altered after the fact | Each transaction's fingerprint is stored; an identical resend is a duplicate, a changed one is refused and the request stores nothing | `src/workspace_store.py` | 8 concurrent ingestions of one transaction store it once, `tests/test_review_storage_postgres.py` | — |

## Identity and secrets

| ID | Threat | Control | Configured in | Verified by | Residual risk |
| --- | --- | --- | --- | --- | --- |
| I1 | A compromised container misuses its AWS permissions | The web task role allows only `sqs:SendMessage` on the investigation queue. The worker task role allows only `sqs:ReceiveMessage`, `sqs:DeleteMessage` and `sqs:ChangeMessageVisibility` on that queue. Both trust ECS tasks and have no attached managed policies | `iam-web-task-role-2026-10-11.json`, `iam-agent-task-role-2026-10-11.json` | Read-only IAM configuration exports captured on 11 October 2026 | A compromised web task could enqueue unwanted jobs; a compromised worker could consume or delete jobs. These IAM policies do not restrict database access or outbound model API calls |
| I2 | ECS's own role over-used | Execution role limited to the ECS managed policy plus `GetSecretValue` on four named secrets | `iam-execution-role-attached.json`, `iam-execution-role-inline.json` | Configuration | — |
| I3 | Secrets leak through code, image or task definition | Values stored in Secrets Manager and injected by ARN at start | `task-definition.json`, `secret-*-metadata.json` | Configuration; "last retrieved" in the console | No automatic rotation |
| I4 | Deployment credential over-privileged | Push-only IAM user, one repository, no console access | `iam-push-policy.json`, `iam-push-user-attached.json` | S7 | Long-lived access key on one laptop; should be deactivated when not deploying |
| I5 | Database credentials intercepted in transit | TLS required on every database connection (`sslmode=require`) | `fraud-review/database-url` | Configuration | Server identity not verified; `verify-full` with the RDS certificate bundle would add it |
| I6 | Exposed secret remains valid | Rotation on exposure | Secrets Manager, RDS | During setup the database URL and write token left the vault; both were replaced and the service redeployed | Rotation is manual |
| I7 | Model API key misused | Held in Secrets Manager, injected only into the worker, which accepts no inbound connections; never given to the web service or the browser | `fraud-review/anthropic-api-key`, `fraud-agent-sg` | Configuration | Long-lived key outside AWS's control; Bedrock with IAM was the preferred design but the account was refused access to the model |
| I8 | Sign-up function over-privileged | The Lambda role has AWSLambdaBasicExecutionRole, allowing logs:CreateLogGroup, logs:CreateLogStream and logs:PutLogEvents. The export records no inline policies or other attached managed policies | `aws/config/cognito-presignup-2026-10-11.json` | Read-only export of the role and its attached policy on 11 October 2026 | The logging policy uses Resource "*"; it is not restricted to this function's log group |

## Container and supply chain

| ID | Threat | Control | Configured in | Verified by | Residual risk |
| --- | --- | --- | --- | --- | --- |
| C1 | Escalation inside the container | Non-root user, read-only root filesystem, all Linux capabilities dropped, init process | `task-definition.json`, `Dockerfile.workspace` | Configuration; CI container job | — |
| C2 | Tampered or substituted model | Bundle verified by hash at image build; no pickle loading | `Dockerfile.workspace`, `src/fraud_scoring_native.py` | Build fails on mismatch; `tests/` | — |
| C3 | Image replaced after deployment | Immutable tags; each image tagged with its git commit | `ecr-repository.json`, `ecr-images.json` | Configuration | — |
| C4 | Known vulnerabilities in the image | Scan on push; base image moved to a supported OS release when the scan showed the old one had left support | `ecr-scan-1e119c1d9002.json`, `ecr-scan-a7535bde89df.json` | 28 findings reduced to 2, neither reachable; see below | Basic scanning covers operating-system packages, not Python dependencies; the recorded scans are of images `1e119c1d9002` and `a7535bde89df`, and later images are scanned on push |
| C5 | Unreviewed code reaches production | Pull requests with CI running every test on SQLite and PostgreSQL plus a container build | `.github/workflows/tests.yml` | CI runs on every push | CI starts the container only against SQLite |
| C6 | Base operating system out of security support | Base image pinned by digest, and moved deliberately to Debian 13, the release with full security support | `Dockerfile.workspace` | Scan comparison below | A pinned image receives no fixes until the pin is updated; updates depend on someone acting on scan results |

### Image scan: before and after

The first scan of the deployed image found 28 vulnerabilities in operating-system
packages. The base image was already pinned to the newest `python:3.13-slim-bookworm`, so
no newer image of that line existed. The cause was the operating system itself: regular
security support for Debian 12 ended on 12 July 2026, leaving only Long Term Support for
selected packages. The base image was moved to `python:3.13-slim-trixie`, on Debian 13.

| Severity | Debian 12, image `1e119c1d9002` | Debian 13, image `a7535bde89df` |
| --- | ---: | ---: |
| Critical | 4 | 0 |
| High | 15 | 2 |
| Medium | 8 | 0 |
| Low | 1 | 0 |

Even before the change, none of the four critical findings was reachable: they were in
Perl, which nothing in the container runs, and in OpenSSL functions the service does not
use. The util-linux findings required root or mount privileges, which the non-root
container with every capability dropped does not have.

Two findings remain, both accepted:

| Finding | Why it cannot be reached here |
| --- | --- |
| zlib, CVE-2026-85091, high | The overflow is in `gz_vacate()`, reached only through zlib's gzFile write interface (`gzprintf` after a stalled non-blocking `gzwrite`). The service uses no compression, and Python's gzip support is built on zlib's streaming functions, not the gzFile interface. Every zlib release to 1.3.2 is affected, so no fixed package exists yet |
| perl, CVE-2026-82560, high | Pod::Text loops forever formatting a maliciously nested document. Nothing in the container runs Perl, and the impact is availability only: at worst one task exhausts its 1 GB limit and ECS replaces it |

Both are re-checked each time a new image is scanned.

## Availability and operations

| ID | Threat | Control | Configured in | Verified by | Residual risk |
| --- | --- | --- | --- | --- | --- |
| A1 | Task or zone failure | Two tasks in two zones, AZ rebalancing, connection draining | `ecs-service.json`, `target-group-attributes.json` | A: no failed requests | — |
| A2 | Database outage takes the service down | Load balancer checks `/livez`, which never queries the database | `target-group.json` | C: `/livez` 100% through a 9-minute outage; B: one unrelated 502 in 420 requests, from a keep-alive mismatch since fixed; no task replaced in either | Reviews cannot be saved while the database is down |
| A3 | Database loss | Automated backups, one-day retention; encryption at rest | `rds.json` | Configuration | **Single-AZ**: Multi-AZ is unavailable on the account's free plan |
| A4 | Bad deployment | Deployment circuit breaker with automatic rollback | `ecs-service.json` | Stopped the failed first deployment | — |
| A5 | Load exceeds capacity | Target-tracking auto scaling, 2 to 4 tasks on requests per target | `autoscaling-*.json` | Test E: 600 requests a minute scaled 2 → 4 tasks in about 6 minutes with no failed request, and back to 2 afterwards | Tested with light requests; capacity beyond four tasks and for database-heavy work not measured |
| A6 | Failures go unnoticed | Six alarms emailed through SNS on both ALARM and OK: unhealthy web targets, web server errors, investigation backlog, dead-letter queue, database CPU and database storage | `alarms.json`, `alarm-history-5xx.json`, `sns-subscriptions.json`, `screenshots/2026-10-10-11*` | Monitoring Tests C and D: alerts about 4 and 13 minutes after the failure began | A total outage with no registered tasks is not directly alarmed; the dead-letter, CPU and storage alarms have not fired in a test |
| A7 | Runaway cost | Monthly budget of US$70 with email alerts, tracking spend before credits; 14-day log retention; AI investigations for High-risk cases only; free-plan credits cover continuous running for testing and marking, and tasks and the database can be paused between sessions (runbook step 13) | `log-group.json`, budget `fraud-review-budget`, `screenshots/2026-10-10-12a-budget.png` | Two budget thresholds exceeded by 2026-10-10, alerts sent | A budget alerts after money is spent; it does not stop spending |
| A8 | Model calls fail or run up cost | High-risk cases only; at most four model requests per attempt and three investigation attempts. Failed jobs retain their latest error and attempt count in the database. Further attempts require an operator reset | `src/workspace_store.py`, `src/run_agent_worker.py`, `src/anthropic_agent.py`, `sqs-investigations-2026-10-11.json`, `sqs-investigations-dlq-2026-10-11.json` | `tests/test_investigation.py` checks failure recording, the attempt cap, terminal message deletion and operator reset. Read-only SQS exports confirm the configured DLQ and receive threshold | Caught terminal model failures do not enter the DLQ through the current handler. They require inspection in the database; no dedicated terminal-failure alarm is implemented. DLQ redrive and notification have not been demonstrated in a test |

## Data and AI

| ID | Threat | Control | Configured in | Verified by | Residual risk |
| --- | --- | --- | --- | --- | --- |
| D1 | Personal data exposure | Anonymised public dataset; synthetic demo case and upload sample; replayed test-period transactions held only in the private database | `data/README.md` | — | — |
| D2 | Model output treated as a decision | The score only ranks cases; a person records every decision, and no decision changes a score or label | `src/workspace_store.py` | `tests/` | — |
| D3 | Instructions injected through case data into the agent | Evidence-only agent; case-scoped read-only tools; every cited value checked before a report is shown | `src/anthropic_agent.py`, `src/investigation.py` | `tests/test_anthropic_agent.py`, `tests/test_investigation.py` | Correct citations do not guarantee correct reasoning; usefulness not formally evaluated |
| D4 | Case data leaves AWS | Only the case's anonymised evidence is sent to Anthropic's API, over TLS; never the score, a label or personal data | `src/investigation.py` | `tests/test_investigation.py` (score never sent) | A third-party data flow; processing location not verified |

## Largest remaining risks

1. **Self-signed certificate.** Traffic is encrypted, but browsers cannot verify the server
   and show a warning. A registered domain with an ACM certificate would close it; the
   module lead accepted the self-signed certificate for this project. It also expires and
   must be replaced in time.
2. **Shared identity in the audit trail.** Analysts sign in individually, but every decision
   is recorded as `local-demo-analyst`. Reading the signed identity the load balancer passes
   to the application would close it.
3. **Single-AZ database.** The service degrades safely, but no review can be saved while
   the database is unavailable.
4. **Long-lived keys.** The ingest key and the model API key are rotated by hand.
