# Security test: controls on the deployed AWS service

**Result: PASS, 14 of 14, in two rounds.** Round 1 (25–26 September) attacked the
network, application and IAM controls while the service was limited to the team's
addresses: all 8 attacks were stopped, and a normal request succeeded. Round 2 (9 October)
tested the design that replaced the address allowlist so markers can reach the service:
HTTPS with Cognito sign-in restricted to SIT email addresses. From an address outside the
team, pages, data and forged sessions were all sent to sign-in, ingestion was refused,
plain HTTP only redirected, and a non-SIT address could not sign up.

| | |
| --- | --- |
| Date (UTC) | S1–S6 and control: 2026-09-26, 08:31–08:34. S7: 2026-09-25, shortly after the push user was created at 16:43 |
| Run by | Mowli |
| Environment | AWS `ap-southeast-1`; ECS service on task definition `fraud-review`, image `1e119c1d9002` |
| Tested from | An allowlisted laptop (S2–S7), and a phone on mobile data outside the allowlist (S1) |

## Objective

Verify that each security control in the threat-control map is enforced on the running
service, by attempting the action it exists to prevent.

## Setup

Three chained security groups control the network. `fraud-alb-sg` admits HTTP only from
listed team addresses. `fraud-task-sg` admits port 8765 only from `fraud-alb-sg`.
`fraud-db-sg` admits port 5432 only from `fraud-task-sg` and has no outbound rules. The
database runs in private subnets with no route to the internet and public access
disabled. The application accepts only the load balancer's Host name, rejects writes
from other origins, and requires a shared write token held in AWS Secrets Manager.

## Results

| ID | Threat | Attempt | Expected | Actual | Control |
| --- | --- | --- | --- | --- | --- |
| S1 | Unknown party reaches the service | Open the site from a phone on mobile data | Timeout | Timeout | `fraud-alb-sg` allowlist |
| S2 | Bypass the load balancer | Request a task's public IP on 8765 directly | 000 | 000 | `fraud-task-sg` admits only the load balancer |
| S3 | Reach the database from the internet | TCP connection to the endpoint on 5432 | False | False | Private subnet, no public access, `fraud-db-sg` |
| S4 | Host header forgery | `Host: evil.example` through the load balancer | 400 | 400 | Application Host allowlist |
| S5 | Cross-site request forgery | POST with `Origin: https://evil.example` | 403 | 403 | Application Origin check |
| S6 | Unauthorised write | POST from the correct origin, no write token | 403 | 403 | Application write-token check |
| S7 | Over-privileged deployment credential | Image-push user lists all ECR repositories | AccessDenied | AccessDenied | IAM policy scoped to one repository |
| Control | — | Ordinary request through the load balancer | 200 | 200 | — |

S2 shows an allowlisted client still cannot skip the load balancer: the task has a public
IP for outbound access, but its security group admits nothing except the load balancer.
In S3 the database name resolves to a private address inside the VPC, which no internet
host can route to.

S7's denial states its own reason: no identity-based policy allows
`ecr:DescribeRepositories`. The same user could read its own repository, confirming the
policy grants exactly one repository rather than denying everything.

## Round 2: public access behind sign-in

| | |
| --- | --- |
| Date (UTC) | 2026-10-09, 14:55 (S8–S12); S13 the same evening |
| Environment | Task definition `fraud-review:11`; HTTPS listener with a self-signed certificate; Cognito user pool `fraud-review-analysts-v2`; `fraud-alb-sg` open on 443 and 80 |
| Tested from | AWS CloudShell, an address outside the team's list (S8–S12); a private browser window (S13) |

| ID | Threat | Attempt | Expected | Actual | Control |
| --- | --- | --- | --- | --- | --- |
| S8 | Stranger uses the workspace | `GET /` with no session | 302 to sign-in | 302 to `…amazoncognito.com/oauth2/authorize` | Cognito authentication on the HTTPS listener |
| S9 | Stranger reads case data | `GET /api/cases` with no session | 302 to sign-in | 302 to sign-in | The same rule covers every path but ingestion |
| S10 | Forged session | `GET /api/cases` with a made-up `AWSELBAuthSessionCookie-0` | 302 to sign-in | 302 to sign-in | Load balancer verifies its session cookie |
| S11 | Stranger injects transactions | `POST /api/transactions` | 403 | 403, `Ingestion is restricted` | Listener rules: team addresses only |
| S12 | Unencrypted access | `GET http://…/` | 301 to HTTPS | 301 to `https://…:443/` | HTTP listener only redirects |
| S13 | Outsider creates an account | Sign up with a `@gmail.com` address | Refused | Refused with the SIT-only message | Pre sign-up Lambda function |

S1 is superseded by this round: the address allowlist was deliberately replaced by
authentication, because the service must stay reachable for marking. The remaining
round-1 controls are unaffected. S11 matters most: the site is public, but the machine
ingestion endpoint is still limited to the team's addresses as well as the ingest key.

## Commands

S2 to S6 and the control were run from PowerShell in one block; S3 uses
`Test-NetConnection`, the rest `curl.exe`, and the block writes only descriptions and
status codes to its output file, so no address appears in the evidence. S7 used the AWS
CLI with the `fraud-review` profile of the push-only user:

```text
aws sts get-caller-identity --profile fraud-review
aws ecr describe-images --repository-name fraud-review --profile fraud-review
aws ecr describe-repositories --profile fraud-review
```

## Related controls verified by configuration

These are properties of the configuration rather than behaviours to attack, and are
recorded in the exported configuration:

- Each service holds only what it needs: the web service may send to the investigation
  queue; the worker may read from it; neither can reach any other AWS resource. The
  execution role used by ECS can read exactly four named secrets.
- Sign-up is limited to `@sit.singaporetech.edu.sg` and `@singaporetech.edu.sg` addresses by
  a Lambda function whose role can only write its own logs
  (`tests/test_cognito_presignup.py`, 7 tests, including look-alike domains).
- Secret values never appear in the image, repository or task definition, which holds
  only their ARNs.
- The container runs as a non-root user with a read-only root filesystem and every Linux
  capability dropped.
- The database is encrypted at rest; connections require TLS (`sslmode=require`).
- The image repository is immutable and scans each image on push.

## Limitations

- **Self-signed certificate.** Traffic is encrypted, but browsers cannot verify the
  server and show a warning; accepted for this project with the module lead's agreement.
  A registered domain with an ACM certificate would remove it.
- **One shared identity in the audit trail.** Analysts now sign in individually, but every
  decision is still recorded as `local-demo-analyst`; the application does not yet read
  the identity the load balancer passes to it.
- **Anyone with an SIT address can sign up.** Sign-up proves control of the address, not
  membership of a fraud team; a production system would add an approval step or groups.
- **No web application firewall.** Considered and not enabled, on cost.
- During setup, both secret values were exposed outside Secrets Manager. Both were
  rotated and the service redeployed before these tests.

## Artefacts

- `evidence/aws/2026-09-26-security-tests.txt`: S2 to S6 and the control, as run
- `evidence/aws/security-tests-public-2026-10-09.txt`: S8 to S12, from CloudShell, addresses replaced
- `evidence/screenshots/2026-10-09-signin-page.png`, `2026-10-09-signup-refused-non-sit.png`: S8 and S13
- `evidence/aws/2026-09-26-iam-push-user-least-privilege.txt`: S7, transcribed from the terminal, account ID redacted
- `evidence/screenshots/2026-09-26-s1-unknown-address-timeout.png`: S1
- `evidence/aws/config/security-groups.json`: the security group rules, exported and redacted
- `evidence/screenshots/2026-09-26-01-vpc-resource-map.png`: the VPC, its four subnets and route tables