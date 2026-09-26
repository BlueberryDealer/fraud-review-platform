# Security test: controls on the deployed AWS service

**Result: PASS, 8 of 8.** Attacks on the deployed service were each stopped by the
control designed for them, at three layers: the network (security groups and private
subnets), the application (Host, Origin and write-token checks), and IAM (a push-only
user denied everything outside its one repository). A normal request through the load
balancer succeeded, showing the tests measure the controls rather than an outage.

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

- The running application holds **no AWS permissions**: its task definition sets no task
  role. The execution role used by ECS can read exactly two named secrets.
- Secret values never appear in the image, repository or task definition, which holds
  only their ARNs.
- The container runs as a non-root user with a read-only root filesystem and every Linux
  capability dropped.
- The database is encrypted at rest; connections require TLS (`sslmode=require`).
- The image repository is immutable and scans each image on push.

## Limitations

- **The service uses plain HTTP.** Review notes and the write token cross the internet
  unencrypted between the analyst and the load balancer. The deployment itself exposed
  a consequence: the browser withholds `crypto.randomUUID()` from insecure pages, which
  broke saving until a fallback was added.
- **One shared identity.** Every decision is recorded as `local-demo-analyst`. The
  allowlist limits who can reach the service, but not which person made a decision.
- **The allowlist is address-based.** Anyone sharing an allowed address, such as a
  household or campus network, is admitted.
- **No web application firewall.** Considered and not enabled, on cost; the allowlist is
  the stronger restriction for a closed analyst tool.
- During setup, both secret values were exposed outside Secrets Manager. Both were
  rotated and the service redeployed before these tests.

## Artefacts

- `evidence/aws/2026-09-26-security-tests.txt`: S2 to S6 and the control, as run
- `evidence/aws/2026-09-26-iam-push-user-least-privilege.txt`: S7, account ID redacted
- `evidence/screenshots/2026-09-26-s1-unknown-address-timeout.png`: S1
- `evidence/screenshots/2026-09-26-02a-sg-alb-inbound.png` to `02d-sg-db-outbound.png`: the security group rules