# Threat-control map

Each threat to the deployed service is mapped to the control that addresses it, where
that control is configured, how it was verified, and the risk that remains. Configuration
references point to text exports in `evidence/aws/config/`, taken from the live AWS
account between 26 September and 11 October 2026 and redacted. Test IDs refer to
`evidence/test-security.md` (S), `evidence/test-resilience.md` (A–C) and
`evidence/monitoring.md` (C, D).

**Summary.** Analyst pages and case APIs require Cognito sign-in on the default
HTTPS route; only the two configured SIT email domains can register. The machine
ingestion endpoint is separately limited by source-address rules and an ingest key.
The application checks hosts, write origins and a write token. Web and worker task
roles have distinct, queue-scoped SQS permissions; secrets are injected from Secrets
Manager; and the database is private. The named attacks in `evidence/test-security.md`
were tested, while other controls are supported by configuration exports. These tests
do not establish protection against every possible attack. Remaining risks include the
self-signed certificate, shared review identity, single-AZ database, terminal failures
without a dedicated alarm, and one HIGH image-scan finding retained at the latest rollout.

## Network

| ID | Threat | Control | Configured in | Verified by | Residual risk |
| --- | --- | --- | --- | --- | --- |
| N1 | Unknown parties use the service | Cognito authentication on the default HTTPS route, with eight-hour sessions. The pool allows password and email OTP sign-in. A pre sign-up Lambda limits registration to the two configured SIT domains. Machine ingestion has separate controls under N6 and P7 | `alb-listener-rules-2026-10-11.json`, `cognito-presignup-2026-10-11.json`, `src/infra/cognito-presignup/` | Listener and Cognito configuration exports; deployed Lambda line contents and Python syntax match the repository; `tests/test_cognito_presignup.py` | An SIT email address does not establish membership of a fraud review team. MFA is disabled |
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
| I8 | Sign-up function over-privileged | The Lambda role has AWSLambdaBasicExecutionRole, allowing logs:CreateLogGroup, logs:CreateLogStream and logs:PutLogEvents. The export records no inline policies or other attached managed policies | `cognito-presignup-2026-10-11.json` | Read-only export of the role and its attached policy on 11 October 2026 | The logging policy uses Resource "*"; it is not restricted to this function's log group |

## Container and supply chain

| ID | Threat | Control | Configured in | Verified by | Residual risk |
| --- | --- | --- | --- | --- | --- |
| C1 | Escalation inside the container | Non-root user `10001:10001`, read-only root filesystem, all Linux capabilities dropped, init process | `ecs-release-task-definitions-9d9e89edc763-2026-10-11-081440-346990.json`, `Dockerfile.workspace` | Task-definition export and worker preflight; CI container job covers its recorded image | These restrictions reduce privileges but do not remove package vulnerabilities |
| C2 | Tampered or substituted model | Bundle verified by hash at image build; no pickle loading | `Dockerfile.workspace`, `src/fraud_scoring_native.py` | Build fails on mismatch; `tests/` | — |
| C3 | Image replaced after deployment | Immutable commit tags; the current web and worker task definitions pin the scanned runnable image by digest | `ecr-repository.json`, `ecs-release-task-definitions-9d9e89edc763-2026-10-11-081440-346990.json` | `ecs-web-release-verification-9d9e89edc763-2026-10-11.json`, `ecs-worker-release-verification-9d9e89edc763-2026-10-11.json` confirm the running digest | A new release still requires scan review and deployment verification |
| C4 | Known vulnerabilities in the image | Scan on push; review the runnable image scan before deployment and retain the finding record | `ecr-release-scan-9d9e89edc763-2026-10-11.json`, earlier `ecr-scan-*.json` | The 11 October candidate scan was recorded as COMPLETE with one HIGH zlib finding; both services were verified on that digest | The remaining finding is unresolved; exploitability has not been conclusively established. Basic OS-package scanning does not replace Python dependency review |
| C5 | Unreviewed code reaches production | Pull requests with CI running every test on SQLite and PostgreSQL plus a container build | `.github/workflows/tests.yml` | CI runs on every push | CI starts the container only against SQLite |
| C6 | Outdated or unreviewed base image | Base image pinned by digest; the project moved from Debian 12 to the Debian 13 image line and reviews scan results before release | `Dockerfile.workspace`, `ecr-release-scan-9d9e89edc763-2026-10-11.json` | Historical scan comparison and the current candidate scan | A pin receives no fixes until it is deliberately updated, rebuilt and rescanned |

### Image scans and the deployed digest

Historical scan exports show the following package findings. They describe those
specific images and are not a substitute for the latest candidate scan.

| Severity | Image `1e119c1d9002` | Image `a7535bde89df` | Release `9d9e89edc763`, 11 October 2026 |
| --- | ---: | ---: | ---: |
| Critical | 4 | 0 | 0 |
| High | 15 | 2 | 1 |
| Medium | 8 | 0 | 0 |
| Low | 1 | 0 | 0 |

The latest candidate scan was recorded as COMPLETE. The image tag points to an OCI
image index; the scanned and deployed runnable image has this digest:

```text
sha256:4ed17cba0b3f33cc7c96aedc256ad4306d4e67ee086d31e70ff5954ad8b22b3a
```

The registered task definitions were `fraud-review:17` and `fraud-review-agent:11`.
The subsequent verification records confirm that both services ran this exact digest;
the web had two running tasks with healthy ALB targets, and the worker had one stable
running task. Scan status and deployment health are distinct checks.

The deployed application release is from source commit `9d9e89edc763`.
The project owner's authenticated workflow test is recorded in
[the release verification note](release-verification-9d9e89edc763-2026-10-11.md).

| Remaining finding | Treatment at the recorded rollout |
| --- | --- |
| zlib, `CVE-2026-85091`, HIGH | Retained as an unresolved scan finding. The earlier claim that it is unreachable, and that every older zlib version is affected, is not established by the scan alone. Review the installed package and current upstream/Debian advisory before selecting a fix; do not downgrade solely to make a scanner result disappear |

The remaining finding prevents a zero-vulnerability claim. Non-root execution,
read-only filesystems and dropped capabilities are additional controls, not proof that
the finding cannot be exploited. Rebuild and rescan when a suitable fix is available.
Historical Perl/OpenSSL reachability claims are not treated as verified security results.

Evidence under `evidence/aws/config/`:

- `ecr-release-scan-9d9e89edc763-2026-10-11.json`
- `ecs-release-task-definitions-9d9e89edc763-2026-10-11-081440-346990.json`
- `ecs-web-release-verification-9d9e89edc763-2026-10-11.json`
- `ecs-worker-release-verification-9d9e89edc763-2026-10-11.json`

## Availability and operations

| ID | Threat | Control | Configured in | Verified by | Residual risk |
| --- | --- | --- | --- | --- | --- |
| A1 | Task or zone failure | Two web tasks across two zones, web Availability Zone Rebalancing and connection draining | `ecs-service.json`, `target-group-attributes.json`, `ecs-web-release-verification-9d9e89edc763-2026-10-11.json` | Test A: no failed requests during one web-task loss; latest web rollout: two healthy targets | This redundancy applies to the web service. The worker has one task and the database is single-AZ; a complete zone outage was not demonstrated |
| A2 | Database outage takes the service down | Load balancer checks `/livez`, which never queries the database | `target-group.json` | C: `/livez` 100% through a 9-minute outage; B: one unrelated 502 in 420 requests, from a keep-alive mismatch since fixed; no task replaced in either | Reviews cannot be saved while the database is down |
| A3 | Database loss | Automated backups, one-day retention; encryption at rest | `rds.json` | Configuration | **Single-AZ**: Multi-AZ is unavailable on the account's free plan |
| A4 | Bad deployment | Deployment circuit breaker with automatic rollback on both services; worker uses stop-before-start replacement (`0% / 100%`, AZ rebalancing disabled) | `ecs-service.json`, `ecs-web-release-verification-9d9e89edc763-2026-10-11.json`, `ecs-worker-release-verification-9d9e89edc763-2026-10-11.json` | Earlier failed deployment rolled back; latest web and worker rollouts completed | Worker replacement may pause processing; the worker has no ECS container health check, so functional smoke testing is also needed |
| A5 | Load exceeds capacity | Target-tracking auto scaling, 2 to 4 tasks on requests per target | `autoscaling-*.json` | Test E: 600 requests a minute scaled 2 → 4 tasks in about 6 minutes with no failed request, and back to 2 afterwards | Tested with light requests; capacity beyond four tasks and for database-heavy work not measured |
| A6 | Failures go unnoticed | Six alarms emailed through SNS on ALARM and OK: unhealthy web targets, web server errors, investigation backlog, DLQ, database CPU and storage | `alarms.json`, `alarm-history-5xx.json`, `sns-subscriptions.json`, `screenshots/2026-10-10-11*` | Monitoring Tests C and D: alerts about 4 and 13 minutes after observed failures/backlog began | A total outage and deleted terminal investigation failures have no dedicated alarm; DLQ, CPU and storage alarms have not fired in a live test |
| A7 | Runaway cost | Monthly US$70 budget with email alerts tracking spend before credits; 14-day log retention; High-risk investigations with capped attempts; documented pause procedure | `log-group.json`, budget `fraud-review-budget`, `screenshots/2026-10-10-12a-budget.png` | Two budget thresholds exceeded by 10 October 2026; notifications recorded | Budgets notify after usage and do not stop spending. Credits covered the recorded period, not guaranteed future usage; per-case caps do not cap the total number of jobs |
| A8 | Model calls fail or run up cost | High-risk cases only; at most four model requests per attempt and three automatic investigation attempts per case before an operator reset. Failed jobs retain their latest error and attempt count in the database. Further attempts require an operator reset | `src/workspace_store.py`, `src/run_agent_worker.py`, `src/anthropic_agent.py`, `sqs-investigations-2026-10-11.json`, `sqs-investigations-dlq-2026-10-11.json` | `tests/test_investigation.py` checks failure recording, the attempt cap, terminal message deletion and operator reset. Read-only SQS exports confirm the configured DLQ and receive threshold | Caught terminal model failures do not enter the DLQ through the current handler. They require inspection in the database; no dedicated terminal-failure alarm is implemented. DLQ redrive and notification have not been demonstrated in a test |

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

5. **Unresolved image-scan finding.** The latest candidate retained one HIGH zlib finding.
   Its application-level exploitability is not conclusively established; retain the scan,
   review advisories and rebuild when a suitable fix is available.
6. **Terminal investigation failures without an alarm.** Database records and logs retain
   failure details, but deleted messages do not trigger the DLQ alarm. Inspection is manual.
