# Threat-control map

Each threat to the deployed service is mapped to the control that addresses it, where
that control is configured, how it was verified, and the risk that remains. Configuration
references point to text exports in `evidence/aws/config/`, taken from the live AWS
account on 2026-09-26 and redacted. Test IDs refer to `evidence/test-security.md` (S),
`evidence/test-resilience.md` (A–C) and `evidence/monitoring.md`.

**Summary.** Access is restricted at three independent layers: network, application and
identity. The running application holds no AWS permissions at all. Secrets live only in
Secrets Manager. Every network and application control was attacked directly and held.
The largest remaining risk is that traffic between the analyst and the load balancer is
plain HTTP; the next is the single-AZ database.

## Network

| ID | Threat | Control | Configured in | Verified by | Residual risk |
| --- | --- | --- | --- | --- | --- |
| N1 | Unknown parties reach the service | `fraud-alb-sg` admits HTTP only from listed team addresses | `security-groups.json` | S1 | Address-based: anyone sharing an allowed address is admitted |
| N2 | Load balancer bypassed to reach tasks directly | `fraud-task-sg` admits port 8765 only from `fraud-alb-sg` | `security-groups.json`, `ecs-service.json` | S2 | Tasks hold public IPs for outbound access, since there is no NAT gateway; inbound is still blocked |
| N3 | Database reached from the internet | Private subnets with no internet route; public access disabled; `fraud-db-sg` admits 5432 only from `fraud-task-sg` | `rds.json`, `route-tables.json`, `rds-subnet-group.json`, `security-groups.json` | S3 | — |
| N4 | Compromised database sends data out | `fraud-db-sg` has no outbound rules | `security-groups.json` | Configuration | — |
| N5 | Malformed or smuggled HTTP headers | Load balancer drops invalid header fields | `load-balancer-attributes.json` | Configuration | — |

## Application

| ID | Threat | Control | Configured in | Verified by | Residual risk |
| --- | --- | --- | --- | --- | --- |
| P1 | Host header forgery | Requests must name the load balancer's host | `task-definition.json` (`ALLOWED_HOSTS`), `src/analyst_workspace.py` | S4 | — |
| P2 | Cross-site request forgery | Writes must come from the service's own origin | `task-definition.json` (`ALLOWED_ORIGINS`) | S5 | — |
| P3 | Writes without a session | Writes need a shared write token held in Secrets Manager | `task-definition.json`, `secret-write-token-metadata.json` | S6 | The page gives the token to anyone who can load it, so it guards against forged requests, not against allowed users |
| P4 | Script injection in the UI | Content-Security-Policy; text rendered as text, never as HTML | `src/analyst_workspace.py`, `src/local_review_assets/` | `tests/test_analyst_workspace.py` | — |
| P5 | Repudiation of review decisions | Append-only review history with revision, time and request ID | `src/workspace_store.py` | `tests/test_review_storage_postgres.py` | Every decision is recorded as one shared identity, `local-demo-analyst`, so a decision cannot be tied to a person |
| P6 | Conflicting or duplicated saves | Versioned saves reject stale revisions; request IDs make retries idempotent; writers are serialised | `src/workspace_store.py` | 16 concurrent writers, `tests/test_review_storage_postgres.py` | — |
| P7 | Unauthorised transactions injected into the queue | A separate ingest key from Secrets Manager, never the analysts' write token; the load balancer admits only allowlisted addresses | `src/analyst_workspace.py`, `task-definition.json` | `tests/test_ingestion.py` | Anyone holding the key can add transactions; the key is long-lived |
| P8 | Malformed or oversized input | 1 to 50 transactions and 2 MB per request; exact envelope; full scorer schema; the whole request is validated and scored before anything is stored | `src/analyst_workspace.py`, `src/case_builder.py` | `tests/test_ingestion.py` | — |
| P9 | A received transaction altered after the fact | Each transaction's fingerprint is stored; an identical resend is a duplicate, a changed one is refused and the request stores nothing | `src/workspace_store.py` | 8 concurrent ingestions of one transaction store it once, `tests/test_review_storage_postgres.py` | — |

## Identity and secrets

| ID | Threat | Control | Configured in | Verified by | Residual risk |
| --- | --- | --- | --- | --- | --- |
| I1 | A compromised container uses AWS | The task definition sets **no task role**: the application holds no AWS credentials | `task-definition.json` | Configuration | — |
| I2 | ECS's own role over-used | Execution role limited to the ECS managed policy plus `GetSecretValue` on three named secrets | `iam-execution-role-attached.json`, `iam-execution-role-inline.json` | Configuration | — |
| I3 | Secrets leak through code, image or task definition | Values stored in Secrets Manager and injected by ARN at start | `task-definition.json`, `secret-*-metadata.json` | Configuration; "last retrieved" in the console | No automatic rotation |
| I4 | Deployment credential over-privileged | Push-only IAM user, one repository, no console access | `iam-push-policy.json`, `iam-push-user-attached.json` | S7 | Long-lived access key on one laptop; should be deactivated when not deploying |
| I5 | Database credentials intercepted in transit | TLS required on every database connection (`sslmode=require`) | `fraud-review/database-url` | Configuration | Server identity not verified; `verify-full` with the RDS certificate bundle would add it |
| I6 | Exposed secret remains valid | Rotation on exposure | Secrets Manager, RDS | During setup both secret values left the vault; both were replaced and the service redeployed | Rotation is manual |

## Container and supply chain

| ID | Threat | Control | Configured in | Verified by | Residual risk |
| --- | --- | --- | --- | --- | --- |
| C1 | Escalation inside the container | Non-root user, read-only root filesystem, all Linux capabilities dropped, init process | `task-definition.json`, `Dockerfile.workspace` | Configuration; CI container job | — |
| C2 | Tampered or substituted model | Bundle verified by hash at image build; no pickle loading | `Dockerfile.workspace`, `src/fraud_scoring_native.py` | Build fails on mismatch; `tests/` | — |
| C3 | Image replaced after deployment | Immutable tags; each image tagged with its git commit | `ecr-repository.json`, `ecr-images.json` | Configuration | — |
| C4 | Known vulnerabilities in the image | Scan on push; base image moved to a supported OS release when the scan showed the old one had left support | `ecr-scan-1e119c1d9002.json`, `ecr-scan-a7535bde89df.json` | 28 findings reduced to 2, neither reachable; see below | Basic scanning covers operating-system packages, not Python dependencies |
| C6 | Base operating system out of security support | Base image pinned by digest, and moved deliberately to Debian 13, the release with full security support | `Dockerfile.workspace` | Scan comparison below | A pinned image receives no fixes until the pin is updated; updates depend on someone acting on scan results |
| C5 | Unreviewed code reaches production | Pull requests with CI running every test on SQLite and PostgreSQL plus a container build | `.github/workflows/tests.yml` | CI runs on every push | CI starts the container only against SQLite |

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
| A2 | Database outage takes the service down | Load balancer checks `/livez`, which never queries the database | `target-group.json` | B, C: `/livez` 100% through a 9-minute outage, no task replaced | Reviews cannot be saved while the database is down |
| A3 | Database loss | Automated backups, one-day retention; encryption at rest | `rds.json` | Configuration | **Single-AZ**: Multi-AZ is unavailable on the account's free plan |
| A4 | Bad deployment | Deployment circuit breaker with automatic rollback | `ecs-service.json` | Stopped the failed first deployment | — |
| A5 | Load exceeds capacity | Target-tracking auto scaling, 2 to 4 tasks on requests per target | `autoscaling-*.json` | Configuration | Not load-tested |
| A6 | Failures go unnoticed | Alarms on unhealthy targets and server errors, emailed through SNS on both ALARM and OK | `alarms.json`, `alarm-history-5xx.json`, `sns-subscriptions.json` | Monitoring: alert about 4 minutes after errors began | A total outage with no registered tasks is not directly alarmed |
| A7 | Runaway cost | Free-plan credits; 14-day log retention; tasks and database paused between sessions | `log-group.json` | Configuration | — |

## Data and AI

| ID | Threat | Control | Configured in | Verified by | Residual risk |
| --- | --- | --- | --- | --- | --- |
| D1 | Personal data exposure | Anonymised public dataset; the deployed case is synthetic | `data/README.md` | — | — |
| D2 | Model output treated as a decision | The score only ranks cases; a person records every decision, and no decision changes a score or label | `src/workspace_store.py` | `tests/` | — |
| D3 | Instructions injected through case data into the agent | Evidence-only agent; case-scoped read-only tools; every cited value checked | `src/anthropic_agent.py` | `tests/test_anthropic_agent.py`, 31 tests | Runs offline; its usefulness has not been evaluated |

## Largest remaining risks

1. **Plain HTTP between analyst and load balancer.** Notes and the write token cross the
   internet unencrypted. HTTPS on the load balancer would close it; without a domain name
   the certificate would be self-signed.
2. **No individual identity.** The allowlist limits who can reach the service, but every
   decision is recorded under one shared account. Sign-in at the load balancer, with the
   signed-in identity written to the review history, would close it.
3. **Single-AZ database.** The service degrades safely, but no review can be saved while
   the database is unavailable.
