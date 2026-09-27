# AWS deployment runbook

This is how the fraud review platform was deployed on 25–26 September 2026: two Fargate
tasks in two availability zones behind an Application Load Balancer, PostgreSQL on RDS in a
private subnet, secrets in Secrets Manager, and logs and alarms in CloudWatch. Every
resource was created in the AWS console; the only commands are the image build and push,
and read-only exports for evidence.

| | |
| --- | --- |
| Account | Personal AWS account on the free plan |
| Region | `ap-southeast-1`, Singapore, chosen for proximity to its users and so transaction data stays in Singapore |
| Time | About three hours for a first deployment, much of it waiting for the database |
| Running cost | Roughly USD 3 a day; roughly USD 1 a day paused. See [Pause and resume](#13-pause-and-resume) |

Each step ends with a check. Do not continue past a check that fails.

| Resource | Name | Purpose |
| --- | --- | --- |
| VPC, 2 public + 2 private subnets | `fraud-review-vpc` | Network across two availability zones |
| Security groups | `fraud-alb-sg`, `fraud-task-sg`, `fraud-db-sg` | Internet → load balancer → tasks → database, each admitting only the one before |
| RDS PostgreSQL | `fraud-review-db` | Review state shared by every task |
| Secrets Manager | `fraud-review/database-url`, `fraud-review/write-token`, `fraud-review/ingest-key` | Connection URL, shared write token, key for sending transactions |
| ECR repository | `fraud-review` | Images, tagged with the git commit |
| IAM | `fraud-review-task-execution-role`, `fraud-review-image-pusher` | Least-privilege roles for ECS and for pushing images |
| Load balancer, target group | `fraud-review-alb`, `fraud-review-tg` | Entry point and health checks |
| ECS cluster and service | `fraud-review`, `fraud-review-service-s70gg4vi` | Keeps two tasks running |
| CloudWatch and SNS | `/ecs/fraud-review`, two alarms, `fraud-review-alerts` | Logs, metrics, email alerts |

---

## 0. Account safety

1. **Stay on the free plan.** Usage is covered by credits and never billed. Never accept an
   "upgrade plan" prompt; the one consequence of staying is that RDS Multi-AZ is
   unavailable (step 3).
2. **Budget alert.** Billing and Cost Management → Budgets → Create budget → **Customize
   (advanced)** → Cost budget, monthly, USD 25. Under Scope, choose **Filter specific AWS
   cost dimensions**, dimension **Charge type**, **Excludes**, value **Credit**, so the
   budget measures usage rather than usage net of credits. On a new account this list stays
   empty until Cost Explorer has collected about a day of data.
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
| `fraud-alb-sg` | HTTP 80 from each team member's address as `/32` | Default |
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
3. Add an inline policy, `read-fraud-review-secrets`, naming both secret ARNs exactly as
   copied from Secrets Manager:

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

There is deliberately **no task role**: the application calls no AWS API, so it holds no
AWS credentials.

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
    "image": "<account-id>.dkr.ecr.ap-southeast-1.amazonaws.com/fraud-review:<tag>",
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

**Check:** both alarms show **OK**, not "Insufficient data".

## 11. Verify

1. `http://<load balancer DNS name>/livez` returns `{"status":"alive"}`; `/health` reports
   `postgresql` storage.
2. The workspace shows the **Shared PostgreSQL** badge. Save a review, reload several
   times, and confirm the same revision each time.
3. The security, resilience and monitoring tests are recorded in `evidence/`; their
   commands are in each record, and `scripts/probe_availability.py` measures availability
   during a test.
4. Send transactions. With the Kaggle files in `data/raw/` and the ingest key copied from
   Secrets Manager:

```powershell
$env:INGEST_KEY = (Get-Clipboard).Trim()
python scripts/replay_transactions.py --base http://<load balancer DNS name> --count 200 --out evidence/aws/<date>-replay.txt
Remove-Item Env:INGEST_KEY
```

   The queue fills with received transactions, highest score first. The key is read from
   the environment so it never appears in the shell history.

## 12. Releasing a new version

1. Merge to `main` through a pull request with CI passing.
2. Build and push from `main` (step 5). Tags are immutable, so each release has a new tag,
   and the previous tag remains available for rollback.
3. Task definitions → the current revision → Create new revision with JSON → change only
   the image tag.
4. Service → Update service → the new revision → **Force new deployment**.

Tasks read secrets only when they start, so after changing a secret, force a new
deployment with the same revision.

## 13. Pause and resume

**Pause** — Service → Update service: desired tasks 0 and auto scaling minimum 0 (or the
scaler restores 2). RDS → Actions → Stop temporarily. The load balancer keeps charging;
keeping it avoids a new DNS name, which would change the task definition.

**Resume** — Start the database and wait for Available, then set desired tasks and auto
scaling minimum back to 2. RDS restarts a stopped database automatically after seven days.

| Resource | Approximate daily cost running |
| --- | --- |
| Two Fargate tasks, 0.5 vCPU and 1 GB each | USD 1.50 |
| Load balancer and its public addresses | USD 0.90, also while paused |
| RDS `db.t4g.micro` and 20 GB storage | USD 0.60 |
| Secrets, logs, image storage | A few cents |

## 14. Teardown

After every piece of evidence is committed: delete the ECS service and cluster;
deregister the task definitions; delete the load balancer, then the target group; delete
the database without a final snapshot; delete the subnet group, secrets, ECR repository,
log group, alarms and SNS topic; delete the IAM user's access key, the user, the policy and
the execution role; delete the VPC, which removes its subnets, route tables, gateway and
security groups.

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
