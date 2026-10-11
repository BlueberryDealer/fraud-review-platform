# AWS deployment runbook

This is how the fraud review platform was deployed between 25 September and 11 October
2026: two Fargate web tasks in two availability zones behind an Application Load Balancer,
PostgreSQL on RDS in a private subnet, an SQS queue feeding an investigation worker that
calls Claude through Anthropic's API, HTTPS with Cognito sign-in for analysts, secrets in
Secrets Manager, and logs and alarms in CloudWatch. Steps 0–14 build the core service;
steps 15–18 add the investigation worker, HTTPS, sign-in and public access. Resources
were created in the AWS console, except the four queue and database alarms (step 10,
CLI) and the self-signed certificate (step 16, OpenSSL). The 11 October security and application image
rollouts also used the AWS CLI. Commands below cover build/push, configuration and evidence;
mutating commands should be run only for the deployment or test being performed.

| | |
| --- | --- |
| Account | Personal AWS account on the free plan |
| Region | `ap-southeast-1`, Singapore, chosen for proximity to its users and so stored transaction data remains in Singapore; evidence sent to Anthropic may be processed outside the region |
| Time | About three hours for a first deployment, much of it waiting for the database |
| Running cost | About USD 4.20–4.80 a day with the worker; about USD 1 a day paused. See [Pause and resume](#13-pause-and-resume) |

Each step ends with a check. Do not continue past a check that fails.

| Resource | Name | Purpose |
| --- | --- | --- |
| VPC, 2 public + 2 private subnets | `fraud-review-vpc` | Network across two availability zones |
| Security groups | `fraud-alb-sg`, `fraud-task-sg`, `fraud-agent-sg`, `fraud-db-sg` | Internet → load balancer → tasks → database, each admitting only the one before; the worker admits nothing |
| RDS PostgreSQL | `fraud-review-db` | Review state shared by every task |
| Secrets Manager | `fraud-review/database-url`, `fraud-review/write-token`, `fraud-review/ingest-key`, `fraud-review/anthropic-api-key` | Connection URL, shared write token, key for sending transactions, the worker's model API key |
| ECR repository | `fraud-review` | Images, tagged with the git commit |
| IAM | `fraud-review-task-execution-role`, `fraud-review-web-task-role`, `fraud-review-agent-task-role`, `fraud-review-image-pusher` | Least-privilege roles for ECS, each service, and pushing images |
| SQS | `fraud-review-investigations`, `fraud-review-investigations-dlq` | High-risk case delivery; DLQ fallback for undeleted messages exceeding the receive threshold |
| Cognito and Lambda | `fraud-review-analysts-v2`, `fraud-review-presignup` | Sign-in by emailed code; sign-up for SIT email addresses only |
| Load balancer, target group, certificate | `fraud-review-alb`, `fraud-review-tg`, self-signed certificate in ACM | Entry point, health checks, HTTPS |
| ECS cluster and services | `fraud-review`, `fraud-review-service-s70gg4vi`, `fraud-review-agent-service` | Two web tasks; one investigation worker |
| CloudWatch and SNS | `/ecs/fraud-review`, six alarms, `fraud-review-alerts`; budget `fraud-review-budget` | Logs, metrics, email alerts, cost alerts |

---

## 0. Account safety

1. **Account plan and credits.** This deployment used the personal account's free plan
   and credits. Check the current plan, remaining credits and billing before running
   resources; do not treat credits as unlimited or make an unintended plan upgrade.
   RDS Multi-AZ was unavailable in the recorded account configuration (step 3).
2. **Budget alert.** Billing and Cost Management → Budgets → Create budget → **Customize
   (advanced)** → Cost budget, monthly, USD 70, named `fraud-review-budget`. Under Scope, choose **Filter specific AWS
   cost dimensions**, dimension **Charge type**, **Excludes**, value **Credit**, so the
   budget measures usage rather than usage net of credits. On a new account this list stays
   empty until Cost Explorer has collected about a day of data. Email alerts on actual
   spend at 10% of the budget and on forecast spend at 100%.
3. **MFA on the root user**, and check IAM for users created by anyone else.
4. **Region**: select **Asia Pacific (Singapore)** at the top right, and check it before
   every step. Nearly every resource is regional.

## 1. Network

VPC → **Create VPC** → **VPC and more**:

| Setting | Value |
| --- | --- |
| Name tag auto-generation | `fraud-review` |
| IPv4 CIDR | `10.0.0.0/16`, no IPv6 |
| Availability Zones | 2: `ap-southeast-1a`, `ap-southeast-1b` |
| Public subnets | 2: `10.0.1.0/24`, `10.0.2.0/24` |
| Private subnets | 2: `10.0.11.0/24`, `10.0.12.0/24` |
| NAT gateways | **None** — about USD 1 a day per zone; tasks reach AWS services from the public subnets instead |
| VPC endpoints | None |
| DNS options | Both enabled |

**Check:** the VPC's **Resource map** shows four subnets across two zones and one internet
gateway, noted as routing to 2 public subnets and **0 private subnets**.

## 2. Security groups

VPC → Security groups → Create, in this order, each in `fraud-review-vpc`:

| Name | Inbound | Outbound |
| --- | --- | --- |
| `fraud-alb-sg` | HTTP 80 from each team member's address as `/32`; replaced in step 18 by HTTPS 443 and HTTP 80 from anywhere, once sign-in is required | Default |
| `fraud-task-sg` | TCP 8765 from `fraud-alb-sg` | Default: tasks reach ECR, Secrets Manager and CloudWatch |
| `fraud-db-sg` | PostgreSQL 5432 from `fraud-task-sg` | **Delete the default rule**; security groups are stateful, so replies still flow |

Rules that name another security group follow tasks as their addresses change. A member
finds their address at `https://checkip.amazonaws.com`; home addresses change, so update
the rule when access stops.

**Check:** each group's Inbound rules tab matches the table, and `fraud-db-sg` has no
outbound rules.

## 3. Database

1. Generate a password. Hexadecimal avoids characters that break a URL:
   `python -c "import secrets; print(secrets.token_hex(16))"`
2. RDS → Subnet groups → Create: `fraud-review-db-subnets`, VPC `fraud-review-vpc`, zones
   1a and 1b, **only the two private subnets**. The database wizard's own default includes
   public subnets.
3. RDS → Create database → **Full configuration**. "Express" and "Easy create" choose the
   network themselves and put the database outside this design.

| Setting | Value |
| --- | --- |
| Engine | PostgreSQL, default version |
| Template | **Free tier** — the only one the free plan allows |
| Availability | **Single-AZ DB instance deployment**; the Multi-AZ options are unavailable on the free plan |
| Identifier / username | `fraud-review-db` / `reviewadmin` |
| Credentials | Self managed; the password from item 1 |
| Instance | Burstable, `db.t4g.micro` |
| Storage | gp3, 20 GiB, storage autoscaling **off** |
| Connectivity | `fraud-review-vpc`, `fraud-review-db-subnets`, public access **No**, security group **`fraud-db-sg` only** (remove `default`) |
| Monitoring | Database Insights standard; Enhanced Monitoring off; export the PostgreSQL log |
| Additional configuration | Initial database name **`reviews`**; encryption on; 1-day backups; deletion protection off |

**Check:** Connectivity & security shows Publicly accessible **No**, `fraud-db-sg`, and the
two private subnets. Note the endpoint.

## 4. Secrets

Secrets Manager → Store a new secret → **Other type of secret** → **Plaintext** tab, with
**View as JSON** off. ECS copies the whole stored value into an environment variable, so
the value must be the bare string, never key/value JSON.

| Secret | Value |
| --- | --- |
| `fraud-review/write-token` | `python -c "import secrets; print(secrets.token_hex(32))"` |
| `fraud-review/ingest-key` | Another value generated the same way; it must differ from the write token |
| `fraud-review/database-url` | `postgresql://reviewadmin:<password>@<endpoint>:5432/reviews?sslmode=require` |

Build the URL rather than editing it by hand. This takes the password from the clipboard,
checks it, and puts the finished URL back on the clipboard:

```powershell
$pw = (Get-Clipboard).Trim()
if ($pw -match '^[0-9a-f]{32}$') {
  "postgresql://reviewadmin:$pw@<endpoint>:5432/reviews?sslmode=require" | Set-Clipboard; "OK"
} else { "Not a 32-character password: $($pw.Length) characters" }
```

Delete the password from anywhere else once it is stored. Never paste secret values into
chats, tickets or screenshots; if one leaks, replace it (step 12).

**Check:** three secrets listed. After step 9, their **Last retrieved** column shows a date.

## 5. Image

### Repository

ECR → Create repository: `fraud-review`, **Immutable** tags, AES-256. Then Private
registry → Features & Settings → **Scanning** → Basic scanning with a scan-on-push filter
of `*`.

### A push-only user

IAM → Policies → Create policy → JSON, then create user `fraud-review-image-pusher` with
**no console access** and this policy attached directly:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Sid": "SignInToRegistry", "Effect": "Allow",
     "Action": "ecr:GetAuthorizationToken", "Resource": "*"},
    {"Sid": "PushToFraudReviewOnly", "Effect": "Allow",
     "Action": ["ecr:BatchCheckLayerAvailability", "ecr:InitiateLayerUpload",
                "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage",
                "ecr:BatchGetImage", "ecr:DescribeImages", "ecr:DescribeImageScanFindings"],
     "Resource": "arn:aws:ecr:ap-southeast-1:<account-id>:repository/fraud-review"}
  ]
}
```

Create a CLI access key for it and store the file **outside** the repository. Install the
AWS CLI v2 and configure a separate profile:

```powershell
aws configure --profile fraud-review     # region ap-southeast-1, output json
aws sts get-caller-identity --profile fraud-review
aws ecr describe-repositories --profile fraud-review    # expected: AccessDenied
```

The last command should be refused; that refusal is a security test.

### Build and push

From `main`, with a clean working tree and Docker running:

```powershell
$REGION   = "ap-southeast-1"
$ACCOUNT  = aws sts get-caller-identity --profile fraud-review --query Account --output text
$REGISTRY = "$ACCOUNT.dkr.ecr.$REGION.amazonaws.com"
$TAG      = git rev-parse --short=12 HEAD
aws ecr get-login-password --region $REGION --profile fraud-review | docker login --username AWS --password-stdin $REGISTRY
docker build --platform linux/amd64 -f Dockerfile.workspace -t "$REGISTRY/fraud-review:$TAG" .
docker push "$REGISTRY/fraud-review:$TAG"
```

The build fails deliberately if the model bundle does not verify. Docker attaches a
provenance record, so each tag is an **image index**; the scannable image is the untagged
`Image` entry pushed with it.

**Check:** the tag appears in ECR, and its image's scan results show once scanning completes.

## 6. Load balancer

**Target group** — EC2 → Target Groups → Create: type **IP addresses**, `fraud-review-tg`,
HTTP 8765, `fraud-review-vpc`, HTTP1. Health check path **`/livez`**, thresholds healthy 2
and unhealthy 3, timeout 5 s, interval 15 s, success code 200. Register **no targets**;
ECS does that. Afterwards, Attributes → deregistration delay **30 s**.

`/livez` confirms the task is serving without touching the database, so a database outage
cannot make every task look unhealthy at once.

**Load balancer** — Create → Application Load Balancer: `fraud-review-alb`,
internet-facing, IPv4, `fraud-review-vpc`, the **public** subnet in each zone, security
group **`fraud-alb-sg` only**, listener HTTP:80 forwarding to `fraud-review-tg`, stickiness
off. Leave WAF, CloudFront and Global Accelerator off. Afterwards, Attributes → **drop
invalid header fields** on.

**Check:** state Active; note the DNS name.

## 7. Logs and the execution role

1. CloudWatch → Log groups → Create `/ecs/fraud-review`, retention **2 weeks**.
2. IAM → Roles → Create role → AWS service → Elastic Container Service → **Elastic
   Container Service Task**. Attach only **`AmazonECSTaskExecutionRolePolicy`**. Name it
   `fraud-review-task-execution-role`.
3. Add an inline policy, `read-fraud-review-secrets`, naming each secret ARN exactly as
   copied from Secrets Manager (the fourth is added in step 15):

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Sid": "ReadFraudReviewSecretsOnly", "Effect": "Allow",
    "Action": "secretsmanager:GetSecretValue",
    "Resource": ["<database-url secret ARN>", "<write-token secret ARN>", "<ingest-key secret ARN>"]
  }]
}
```

At this stage the web service needs no task role: it calls no AWS API. Step 15 gives each
service a narrow task role once the investigation queue exists.

**Check:** the role has exactly two policies.

## 8. Task definition

ECS → Task definitions → **Create new task definition with JSON**. The form cannot drop
Linux capabilities, so JSON is used:

```json
{
  "family": "fraud-review",
  "networkMode": "awsvpc",
  "requiresCompatibilities": ["FARGATE"],
  "cpu": "512",
  "memory": "1024",
  "runtimePlatform": {"cpuArchitecture": "X86_64", "operatingSystemFamily": "LINUX"},
  "executionRoleArn": "arn:aws:iam::<account-id>:role/fraud-review-task-execution-role",
  "containerDefinitions": [{
    "name": "workspace",
    "image": "<account-id>.dkr.ecr.ap-southeast-1.amazonaws.com/fraud-review@sha256:<scanned-runnable-image-digest>",
    "essential": true,
    "user": "10001:10001",
    "readonlyRootFilesystem": true,
    "portMappings": [{"containerPort": 8765, "protocol": "tcp"}],
    "environment": [
      {"name": "ALLOWED_HOSTS", "value": "<load balancer DNS name>"},
      {"name": "ALLOWED_ORIGINS", "value": "http://<load balancer DNS name>"},
      {"name": "ACCESS_LOG", "value": "1"},
      {"name": "TRUST_PROXY", "value": "1"}
    ],
    "secrets": [
      {"name": "DATABASE_URL", "valueFrom": "<database-url secret ARN>"},
      {"name": "WORKSPACE_WRITE_TOKEN", "valueFrom": "<write-token secret ARN>"},
      {"name": "INGEST_KEY", "valueFrom": "<ingest-key secret ARN>"}
    ],
    "linuxParameters": {"initProcessEnabled": true, "capabilities": {"drop": ["ALL"]}},
    "mountPoints": [
      {"sourceVolume": "tmp", "containerPath": "/tmp"},
      {"sourceVolume": "state", "containerPath": "/state"}
    ],
    "healthCheck": {
      "command": ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/livez', timeout=3).close()"],
      "interval": 15, "timeout": 5, "retries": 3, "startPeriod": 60
    },
    "logConfiguration": {"logDriver": "awslogs", "options": {
      "awslogs-group": "/ecs/fraud-review", "awslogs-region": "ap-southeast-1",
      "awslogs-stream-prefix": "workspace"}}
  }],
  "volumes": [{"name": "tmp"}, {"name": "state"}]
}
```

The two volumes are the only writable paths. Fargate creates volumes owned by root unless
the image declares them, so `Dockerfile.workspace` declares `VOLUME ["/tmp", "/state"]`
to give them the image's ownership.

**Check:** the task definition shows Task role `-`, and the secrets as ARNs only.

## 9. Cluster and service

**Cluster** — ECS → Clusters → Create: `fraud-review`, **Fargate only**, Container
Insights on (the standard mode).

**Service** — in the cluster → Services → Create:

| Setting | Value |
| --- | --- |
| Compute | Launch type FARGATE, platform LATEST |
| Task definition | `fraud-review`, latest revision |
| Desired tasks | 2, Availability Zone rebalancing on |
| Health check grace period | 120 s |
| Deployment | Rolling, 100% / 200%, **circuit breaker with rollback** |
| Networking | `fraud-review-vpc`, **public subnets only**, security group **`fraud-task-sg` only**, public IP **on** |
| Load balancing | Existing `fraud-review-alb`, listener HTTP:80, target group `fraud-review-tg`, container `workspace 8765` |

Public IPs give the tasks outbound access without a NAT gateway; `fraud-task-sg` still
admits nothing except the load balancer.

**Auto scaling** — the service's **Service auto scaling** tab: minimum 2, maximum 4, then
a target-tracking policy `alb-requests-per-target` on **ALBRequestCountPerTarget**, target
50, cooldowns 60 s out and 300 s in. Check that the tab lists the policy afterwards; the
creation form did not save it the first time.

**Check:** two tasks Running and Healthy in **different zones**; two healthy targets.

## 10. Alarms

1. SNS → Create topic, Standard, `fraud-review-alerts` → subscription, Email → confirm it
   from the inbox.
2. CloudWatch → Alarms → Create, both on metrics for `fraud-review-tg`:

| Alarm | Metric | Statistic | Condition | Datapoints | Missing data |
| --- | --- | --- | --- | --- | --- |
| `fraud-review-unhealthy-targets` | `UnHealthyHostCount` | Maximum, 1 min | ≥ 1 | 2 of 2 | Treat as good |
| `fraud-review-target-5xx` | `HTTPCode_Target_5XX_Count` | Sum, 1 min | ≥ 5 | 2 of 2 | Treat as good |

Notify `fraud-review-alerts` on both **In alarm** and **OK**. A metric appears in the
console only once it has data, and a healthy service has never produced a 5xx: select
`HTTPCode_Target_4XX_Count`, edit its name in the **Source** tab, and click **Update**
before continuing, or the change is discarded.

3. After step 15, add four more with the CLI, where `$TOPIC` is the topic's ARN:

| Alarm | Metric and dimension | Statistic | Condition | Datapoints | Missing data |
| --- | --- | --- | --- | --- | --- |
| `fraud-review-investigation-backlog` | `AWS/SQS` `ApproximateAgeOfOldestMessage`, `fraud-review-investigations` | Maximum, 5 min | ≥ 600 s | 1 of 1 | Treat as good |
| `fraud-review-investigation-dlq` | `AWS/SQS` `ApproximateNumberOfMessagesVisible`, `fraud-review-investigations-dlq` | Maximum, 5 min | ≥ 1 | 1 of 1 | Treat as good |
| `fraud-review-db-cpu` | `AWS/RDS` `CPUUtilization`, `fraud-review-db` | Average, 5 min | ≥ 80% | 3 of 3 | Treat as good |
| `fraud-review-db-storage` | `AWS/RDS` `FreeStorageSpace`, `fraud-review-db` | Minimum, 5 min | < 2 GiB | 1 of 1 | Treat as good |

```bash
aws cloudwatch put-metric-alarm --region ap-southeast-1 --alarm-name fraud-review-investigation-backlog \
  --namespace AWS/SQS --metric-name ApproximateAgeOfOldestMessage \
  --dimensions Name=QueueName,Value=fraud-review-investigations \
  --statistic Maximum --period 300 --evaluation-periods 1 --datapoints-to-alarm 1 --threshold 600 \
  --comparison-operator GreaterThanOrEqualToThreshold --treat-missing-data notBreaching \
  --alarm-actions $TOPIC --ok-actions $TOPIC
```

The other three follow the same pattern with the values in the table. SQS publishes metrics to CloudWatch at one-minute intervals. Our queue
alarms use five-minute evaluation periods, which contributes to the
delay before an alert is raised.

**Check:** all six alarms show **OK**, not "Insufficient data".

## 11. Verify

1. `http://<load balancer DNS name>/livez` returns `{"status":"alive"}`; `/health` reports
   `postgresql` storage.
2. The workspace shows the **Shared PostgreSQL** badge. Save a review, reload several
   times, and confirm the same revision each time.
3. The security, resilience and monitoring tests are recorded in `evidence/`; their
   commands are in each record, and `tests/scripts/probe_availability.py` measures availability
   during a test.
4. Send transactions. With the Kaggle files in `data/raw/` and the ingest key copied from
   Secrets Manager:

```powershell
$env:INGEST_KEY = (Get-Clipboard).Trim()
python tests/scripts/replay_transactions.py --base http://<load balancer DNS name> --count 200 --out evidence/aws/<date>-replay.txt
# after step 16: --base https://<load balancer DNS name> --insecure  (self-signed certificate)
Remove-Item Env:INGEST_KEY
```

   The queue fills with received transactions, highest score first. The key is read from
   the environment so it never appears in the shell history.

## 12. Releasing a new version

1. Merge to `main` through a pull request with CI passing.
2. Build and push from `main` (step 5). Tags are immutable, so each release has a new tag,
   and the previous tag remains available for rollback.
3. Resolve the runnable image within the pushed image index and review its completed
   ECR scan. Retain the scan result and unresolved findings.
4. Create new web and worker task-definition revisions by changing only the image to
   the scanned runnable digest (`repository@sha256:<digest>`). Preserve commands, roles,
   environment, secrets, mounts and hardening settings.
5. Update the web service first. Verify rollout completion, two running tasks using the
   digest, and healthy current ALB targets before updating the worker.
6. Update the worker with one desired task, `minimumHealthyPercent=0`,
   `maximumPercent=100`, Availability Zone Rebalancing **DISABLED**, and the existing
   deployment circuit breaker with rollback enabled. This permits a brief processing
   pause and avoids starting a replacement alongside the old worker. Enabled AZ
   rebalancing is incompatible with `maximumPercent=100`.
7. Verify the worker rollout, running digest, settings and the same task's stability
   for at least 60 seconds. Run one authenticated investigation smoke test and retain
   the rollout, verification and manual-test evidence.

Tasks read secrets only when they start, so after changing a secret, force a new
deployment with the same revision.

### Verified application release: 11 October 2026

Release source commit and image tag: `9d9e89edc763`. This release includes the
fail-closed database configuration and queue pagination changes.

| Service | Task definition | Verified outcome |
| --- | --- | --- |
| `fraud-review-service-s70gg4vi` | `fraud-review:17` | Completed rollout; two running tasks; both current ALB targets healthy |
| `fraud-review-agent-service` | `fraud-review-agent:11` | Completed rollout; one running task; same task observed stable for at least 60 seconds; rollback enabled |

Both services ran the scanned runnable image digest:

`sha256:4ed17cba0b3f33cc7c96aedc256ad4306d4e67ee086d31e70ff5954ad8b22b3a`

The completed release scan retained one HIGH finding: `CVE-2026-85091` in zlib
`1.3.dfsg+really1.3.1-1`. It remains unresolved; deployment verification is not a
zero-vulnerability result.

The project owner reported successful authenticated sign-in, queue sorting and
available pagination controls, analyst-note persistence, and a new synthetic
transaction's investigation completion, report and persistence after refresh.
See [the manual release verification note](../../evidence/release-verification-9d9e89edc763-2026-10-11.md).
The worker has no ECS container health check; running stability and this smoke test
do not replace the full functional/security suites.

Evidence under `evidence/aws/config/`:

- `ecr-release-scan-9d9e89edc763-2026-10-11.json`
- `ecs-release-task-definitions-9d9e89edc763-2026-10-11-081440-346990.json`
- `ecs-web-release-update-9d9e89edc763-2026-10-11.json`
- `ecs-web-release-verification-9d9e89edc763-2026-10-11.json`
- `ecs-worker-release-update-9d9e89edc763-2026-10-11.json`
- `ecs-worker-release-verification-9d9e89edc763-2026-10-11.json`

During the earlier security release, a worker update using `maximumPercent=100`
with AZ rebalancing enabled was rejected. The corrected update disabled rebalancing
and succeeded. This application release preserved those corrected settings.
The first application-release task-definition registration attempt was also rejected
because an empty tags list was supplied; the successful registration evidence is
the timestamped file listed above.

## 13. Pause and resume

**Pause** — Web service → Update service: desired tasks 0 and auto scaling minimum 0 (or
the scaler restores 2); agent service: desired tasks 0. RDS → Actions → Stop temporarily. The load balancer keeps charging;
keeping it avoids a new DNS name, which would change the task definition.

**Resume** — Start the database and wait for Available, then set the web service's desired
tasks and auto scaling minimum back to 2 and the agent service to 1. RDS restarts a stopped database automatically after seven days.

| Resource | Approximate daily cost running |
| --- | --- |
| Three Fargate tasks (two web, one worker), 0.5 vCPU and 1 GB each | USD 2.22 |
| RDS `db.t4g.micro` and 20 GB storage | USD 0.69 |
| Load balancer | USD 0.60, also while paused |
| Public IPv4 addresses (tasks and load balancer) | USD 0.60 |
| CloudWatch logs, metrics and alarms | About USD 0.55 |
| Secrets, image storage, SQS, SNS, Cognito, Lambda | A few cents |

Figures are from Cost Explorer for early October 2026, before credits. Anthropic API calls
are billed separately by Anthropic.

## 14. Teardown

After marking is complete and evidence is committed, preserve any required database
export/final snapshot and verify it before deleting resources. Keep the service available
for any required live assessment. Then delete both ECS services and the cluster;
deregister task definitions; delete the load balancer, target group and ACM certificate;
delete the database after preserving the required data; delete the subnet group,
secrets, ECR repository, both SQS queues, log group, alarms, SNS topic and budget; delete the
Cognito user pool and the `fraud-review-presignup` Lambda function and its role; delete the
IAM user's access key, the user, the policy, the execution role and both task roles; delete
the VPC, which removes its subnets, route tables, gateway and security groups; revoke the
Anthropic API key.

## 15. Investigation queue and worker

**Queues** — SQS → Create queue, Standard, first `fraud-review-investigations-dlq` (retention
14 days), then `fraud-review-investigations`: visibility timeout **10 minutes**, receive wait
**20 seconds**, retention 4 days, dead-letter queue **enabled** → the DLQ, **maximum receives
4**. The SQS receive threshold and the investigation-attempt limit are separate
controls. Caught terminal model failures remain in the database, and the
worker deletes their queue messages. The DLQ handles undeleted messages
that exceed the configured receive threshold; it does not receive every
failed investigation.

**Model API key** — create a key in the Anthropic Console for the worker alone and store it as
`fraud-review/anthropic-api-key` (Other type of secret, Plaintext). Add its ARN to
`read-fraud-review-secrets` as the fourth resource.

**Task roles** — IAM → Create role → Elastic Container Service Task, with no managed policies,
then one inline policy each:

| Role | Inline policy | Allows |
| --- | --- | --- |
| `fraud-review-web-task-role` | `send-investigations` | `sqs:SendMessage` on the main queue only |
| `fraud-review-agent-task-role` | `investigate-cases` | `sqs:ReceiveMessage`, `sqs:DeleteMessage`, `sqs:ChangeMessageVisibility` on the main queue only |

**Network** — security group `fraud-agent-sg` in `fraud-review-vpc` with **no inbound rules**
and default outbound; add an inbound rule to `fraud-db-sg`: 5432 from `fraud-agent-sg`.

**Web service** — new revision: add `"taskRoleArn"` for the web role and the environment
variable `INVESTIGATION_QUEUE_URL`. At start-up it upgrades the database schema and queues
any High-risk case that has no investigation yet. **Take an RDS snapshot first**: schema
upgrades are one-way.

**Worker** — a second task definition, `fraud-review-agent`: the same image, entry point
`["python", "src/run_agent_worker.py"]`, the same user, read-only filesystem, dropped
capabilities, volumes and log group (stream prefix `agent`), task role
`fraud-review-agent-task-role`, environment `INVESTIGATION_QUEUE_URL`, and secrets
`DATABASE_URL` and `ANTHROPIC_API_KEY`. Create service `fraud-review-agent-service`: FARGATE,
**1** task, public subnets, security group **`fraud-agent-sg` only**, public IP on, **no load
balancer** and no ECS container health check. Use `minimumHealthyPercent=0`,
`maximumPercent=100`, Availability Zone Rebalancing **DISABLED**, and a circuit breaker
with rollback. These are the worker settings applied during the 11 October rollout;
the two-task web service retains its separate rolling-deployment settings.

**Check:** the worker's log stream starts with `{"event": "started", "route": "anthropic_api"}`,
then one line per case with its status and token counts; High-risk cases show "· AI report".

**Operator retry** — after three automatic investigation attempts, a case is not
automatically retried. After diagnosing and fixing the cause, an operator may deploy
the worker once with `RETRY_FAILED_INVESTIGATIONS=1`, then deploy again without it.
This startup flag resets **all failed investigations**, not just one selected case,
and can incur additional model charges. Review affected cases before using it and
keep the flag absent from normal deployments.

**Inspect terminal failures** — run this read-only query against the
review database:

```sql
SELECT case_id, status, attempts, finished_utc, error
FROM workspace_investigations
WHERE status = 'failed' AND attempts >= 3
ORDER BY finished_utc DESC;
```

Check the cause before resetting attempts. Keep
`RETRY_FAILED_INVESTIGATIONS` absent from the normal worker deployment.
This is a manual check; it does not provide automatic failure alerts.

## 16. HTTPS

No domain is registered, so ACM cannot issue a trusted certificate. Generate a self-signed
certificate for the load balancer's DNS name, import it into **ACM**, and add an
**HTTPS:443** listener using it, forwarding to `fraud-review-tg`. Change the **HTTP:80**
listener to **Redirect to HTTPS** (`https://#{host}:443/#{path}?#{query}`, 301). Then change
`ALLOWED_ORIGINS` in the web task definition to the `https://` address only and deploy: saves
from the new origin are refused with 403 until it is listed.

**Check:** `http://` redirects to `https://`; a review saves over HTTPS. Note the
certificate's expiry date and replace it before then.

## 17. Analyst sign-in

**Pre sign-up function** — Lambda → Create function `fraud-review-presignup`, Python 3.13,
arm64, new role with **basic execution only** (logs) and no other policy. Paste
`src/infra/cognito-presignup/lambda_function.py`, Deploy, and set `ALLOWED_EMAIL_DOMAINS` to
`sit.singaporetech.edu.sg,singaporetech.edu.sg`.

**User pool** — Cognito → Create user pool: application type **Traditional web application**
(so the client has a secret), application name `alb`, sign-in identifier **Email**,
self-registration **on**, required attribute **email**, return URL
`https://<load balancer DNS name>/oauth2/idpresponse`. Rename it `fraud-review-analysts-v2`.
Then:

1. Feature plan **Essentials**.
2. Sign-in → choice-based sign-in → tick **Email message one-time password**. Sign-up still
   asks for a password, so an analyst can sign in with either a code or the password.
3. Extensions → **Pre sign-up** trigger → `fraud-review-presignup`.
4. Branding → domain uses **Managed login**; note the domain prefix.
5. App client `alb` → Login pages: authorisation code grant, scopes `openid` and `email`.

Sign-in identifiers and required attributes cannot be changed after a pool is created; a
pool created with username sign-in and no required email cannot do this.

**Load balancer** — edit the HTTPS listener's default rule: **Authenticate** with Cognito
(the pool, client `alb`, the domain prefix, scope `openid email`, session timeout **28800**
seconds), then forward to `fraud-review-tg`.

**Check:** in a private window, the site redirects to the sign-in page; signing up with an SIT
address sends a code and opens the workspace; a non-SIT address is refused.

## 18. Public access

Do these in order, so the ingestion path is never public:

1. HTTPS listener → add rule **1**, `ingestion-team-only`: path `/api/transactions` **and**
   source IP the team's addresses as `/32` → forward to `fraud-review-tg`, no sign-in.
2. Add rule **2**, `ingestion-deny-others`: path `/api/transactions` → fixed response **403**,
   `text/plain`, `Ingestion is restricted.`
3. `fraud-alb-sg`: add HTTPS 443 and HTTP 80 from `0.0.0.0/0`, described
   `public — Cognito sign-in required`; delete the per-person rules.

**Check:** from an address outside the team (CloudShell), the commands in
`evidence/test-security.md` round 2 give 302 to sign-in for pages, data and forged cookies,
403 for ingestion, and 301 for plain HTTP.

## Troubleshooting

Every entry below happened during this deployment.

| Symptom | Cause | Fix |
| --- | --- | --- |
| Tasks exit with code 3; log shows `No usable temporary directory found` | Fargate volumes owned by root; the app runs as non-root | Declare `VOLUME ["/tmp", "/state"]` in the Dockerfile |
| Log shows `password authentication failed` | Wrong value in the database URL; here, the write token pasted in place of the password | Correct the secret, force a new deployment |
| Log shows `failed to resolve host 'reviewadmin'` | The `@` before the endpoint was lost while editing the URL | Rebuild the URL with the snippet in step 4 |
| Save review does nothing; browser console shows `crypto.randomUUID is not a function` | Browsers provide it only on HTTPS or localhost pages | The app now falls back to `crypto.getRandomValues()` |
| Occasional 502 on `/livez` | Server closed idle connections after 5 s; the load balancer keeps them 60 s | Server keep-alive set to 65 s |
| Alarm fires from `INSUFFICIENT_DATA` on a single bad minute | Missing data treated as `missing` | Treat missing data as good |
| `An artifact with media type ... image.index ... cannot be scanned` | The tag points to an image index | Scan the untagged `Image` entry pushed with it |
| `The scan quota per image has been exceeded` | Basic scanning allows one scan per image per day, and scan-on-push already ran | Read the existing results instead |
| Scan shows many critical findings | Pinned base image on Debian 12, past regular security support | Base image moved to Debian 13, `python:3.13-slim-trixie` |
| Budget charge-type values will not load | New account; Cost Explorer has no data yet | Retry after about a day |
| Worker fails every case with `Bedrock AccessDeniedException: ... not available for this account` | The account was not approved for Claude on Bedrock | Worker switched to Anthropic's API with its own key (step 15); Bedrock removed from the code |
| Every case marked failed after 3 attempts; new worker logs nothing | The earlier worker used up the attempts | Deploy once with `RETRY_FAILED_INVESTIGATIONS=1`, then without it |
| `Cross-origin writes are not allowed` after HTTPS was enabled | `ALLOWED_ORIGINS` still listed only the `http://` origin | List the `https://` origin (step 16) |
| Scripts fail with a certificate error over HTTPS | Python refuses the self-signed certificate | Add `--insecure`: traffic stays encrypted, the server is not verified |
| Functional check reports `Sign-in required` | Requests without a session cookie are sent to Cognito | Set `FUNCTIONAL_CHECK_COOKIE` from a signed-in browser |
| Sign-in by emailed code impossible on the first user pool | Created with username sign-in, no required email, self-registration off | A new pool with email sign-in (step 17) |
| Worker update rejected: AZ rebalancing does not support `maximumPercent <= 100` | Rebalancing remained enabled while requesting a stop-before-start deployment | Explicitly set worker Availability Zone Rebalancing to `DISABLED` in the same request as `minimumHealthyPercent=0` and `maximumPercent=100`; preserve rollback and verify the deployment |

## Technical references

- [Monitoring Amazon SQS queues using CloudWatch](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/monitoring-using-cloudwatch.html).
- [Using dead-letter queues in Amazon SQS](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-dead-letter-queues.html).
- [Balancing an Amazon ECS service across Availability Zones](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/service-rebalancing.html).
- [AWS CLI: update-service](https://docs.aws.amazon.com/cli/latest/reference/ecs/update-service.html).
