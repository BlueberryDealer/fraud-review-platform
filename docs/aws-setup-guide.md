# AWS setup guide for the fraud review platform

This guide translates the supplied `aws-deployment.md` into AWS Console steps and Windows PowerShell commands. It follows the document's Learner Lab architecture. No Bash commands or comments are used. Creating this guide does not deploy any resources.

**Before spending lab budget:** the checkout inspected on 24 September 2026 does not contain `Dockerfile.workspace` or the `scripts` directory referenced by the runbook. Obtain the deployment-readiness version of the application before building or deploying it. Do not substitute the current API without checking its deployment requirements.

## 1. Understand what you are building

```mermaid
flowchart LR
    Client[Allowlisted team laptops] --> ALB[Application Load Balancer]
    ALB --> A[Fargate task in AZ A]
    ALB --> B[Fargate task in AZ B]
    A --> DB[(Private RDS PostgreSQL)]
    B --> DB
    DB --- Standby[(Standby in another AZ)]
    Secrets[Secrets Manager] -. startup secrets .-> A
    Secrets -. startup secrets .-> B
    A -. logs .-> Logs[CloudWatch]
    B -. logs .-> Logs
```

The load balancer and application tasks use public subnets. Only the load balancer accepts connections from team laptops. The database uses private subnets. Tasks have public IP addresses to reach ECR, Secrets Manager and CloudWatch without a NAT gateway; their security group blocks direct incoming connections from the internet. [AWS Fargate networking](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/fargate-task-networking.html).

Use one deployer's Learner Lab account for all resources, as specified in the supplied runbook. Other team members test from their own computers. Keep temporary AWS credentials with the deployer.

Create resources in this order:

1. Lab access and application prerequisites.
2. VPC, subnets and security groups.
3. PostgreSQL and application secrets.
4. ECR repository and container image.
5. Target group and load balancer.
6. CloudWatch logs, ECS task definition and service.
7. Scaling, verification and evidence.
8. Optional HTTPS and sign-in.

Use the same AWS Region throughout. `us-east-1` is the runbook's example; your actual lab instructions determine which Regions and services are allowed. Do not assume that every Learner Lab has the same restrictions.

## 2. Prepare the lab and laptop

### Start the AWS session

1. Open AWS Academy Learner Lab and select **Start Lab**.
2. Wait until the console link is ready, then open **AWS**.
3. Select your permitted Region in the top-right corner.
4. Search for **IAM**, open **Roles**, and inspect `LabRole` if permitted.
5. Confirm access to VPC, EC2 networking, ECR, ECS, RDS, Secrets Manager and CloudWatch. Record any permission errors.

Being able to open a service or list resources does not prove you can create them. The deployer also needs permission to pass the selected role to ECS. If a required creation action is denied, record the exact action and consult the lab administrator. Do not work around lab restrictions.

### Set up your Windows tools

Use PowerShell 7, AWS CLI v2 and Docker Desktop configured for Linux containers. Run the commands in this guide on the deployer's laptop, not in the default Bash CloudShell session.

In **Learner Lab → AWS Details → AWS CLI**, obtain the temporary access key, secret key and session token. Store them under a dedicated profile in `%USERPROFILE%\.aws\credentials`, preserving any other profiles:

```ini
[fraud-lab]
aws_access_key_id = REPLACE_WITH_LAB_ACCESS_KEY
aws_secret_access_key = REPLACE_WITH_LAB_SECRET_KEY
aws_session_token = REPLACE_WITH_LAB_SESSION_TOKEN
```

These values belong only in the local AWS credentials file. Refresh all three when the lab issues new credentials.

Run this at the start of each new PowerShell window, using your permitted Region:

```powershell
$env:AWS_PROFILE = "fraud-lab"
$env:AWS_REGION = "us-east-1"
$env:AWS_DEFAULT_REGION = $env:AWS_REGION
$env:AWS_PAGER = ""
aws --version
docker version
aws sts get-caller-identity
```

Confirm the account matches the lab console. Do not publish the identity output unredacted.

### Check the application version

From the deployment-ready repository root:

```powershell
Test-Path .\Dockerfile.workspace
Test-Path .\scripts\probe_availability.py
Test-Path .\scripts\generate_load.py
git status --porcelain
git rev-parse --short=12 HEAD
```

The first three commands should return `True`. Set up the Python environment using that version's project instructions, then run:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
```

Tests must pass. The application must provide `/livez`, PostgreSQL support, a shared `WORKSPACE_WRITE_TOKEN`, proxy-aware origin handling and request logging. Check those features in the deployment-ready code. Use a clean, committed application checkout when building so the commit tag identifies the image contents.

Every tester obtains their current public IPv4 address with:

```powershell
(Invoke-RestMethod https://checkip.amazonaws.com).Trim()
```

Keep a private deployment worksheet outside the repository containing the Region, VPC/subnet/security-group IDs, role ARN, secret ARNs, image URI, target-group ARN and load-balancer DNS name. Keep passwords in a password manager or Secrets Manager.

**Checkpoint:** correct lab account, working Docker and CLI, required application files present, tests passing and team IP addresses collected.

## 3. Create the VPC and subnets

Open **VPC → Create VPC**, select **VPC and more**, and configure:

| Setting | Value |
| --- | --- |
| Name prefix | `fraud-review` |
| IPv4 CIDR | `10.0.0.0/16` |
| IPv6 | None |
| Availability Zones | 2 |
| Public subnets | 2 |
| Private subnets | 2 |
| NAT gateways | None |
| VPC endpoints | None for this setup |
| DNS resolution and DNS hostnames | Enabled |

Expand the subnet CIDR options and use:

| Subnet name | CIDR | Availability Zone | Purpose |
| --- | --- | --- | --- |
| `fraud-public-a` | `10.0.1.0/24` | First selected AZ | ALB and tasks |
| `fraud-public-b` | `10.0.2.0/24` | Second selected AZ | ALB and tasks |
| `fraud-private-a` | `10.0.11.0/24` | First selected AZ | Database |
| `fraud-private-b` | `10.0.12.0/24` | Second selected AZ | Database |

Create the VPC. Rename the generated subnet Name tags if necessary. In **Subnets → Route table**, verify both public subnets have `0.0.0.0/0` pointing to the VPC's internet gateway. Private subnets must have only local VPC routing, with no internet gateway or NAT default route.

**Checkpoint:** four subnets across two AZs, an attached internet gateway, and the correct route-table associations.

## 4. Create three security groups

Open **EC2 → Security Groups → Create security group**. Create the following groups in the new VPC. Keep the default outbound allow-all rule for this lab setup.

| Group name | Inbound protocol/port | Source |
| --- | --- | --- |
| `fraud-alb-sg` | TCP 80 | Each team member's public IPv4 address followed by `/32` |
| `fraud-task-sg` | TCP 8765 | Security group `fraud-alb-sg` |
| `fraud-db-sg` | TCP 5432 | Security group `fraud-task-sg` |

For the task and database rules, select the source security group ID from the source field. Do not use the team's IP addresses for those two rules.

Do not add inbound `0.0.0.0/0` rules. If a teammate changes networks, replace their outdated ALB rule with their new address. The **My IP** shortcut adds only your current IP, not the whole team's.

**Checkpoint:** laptops can reach only the ALB; the ALB can reach task port 8765; tasks can reach database port 5432.

## 5. Create PostgreSQL

### Create the database subnet group

Open **RDS → Subnet groups → Create DB subnet group**:

- Name: `fraud-review-db-subnets`.
- Description: `Private subnets for the review database`.
- VPC: the new fraud-review VPC.
- AZs: both selected AZs.
- Subnets: only `fraud-private-a` and `fraud-private-b`.

### Create the database instance

Open **RDS → Databases → Create database**, select **Standard create**, and enter:

| Setting | Value |
| --- | --- |
| Engine | PostgreSQL |
| Engine version | A version supported by the application and permitted by the lab |
| Template | Production, then explicitly check the settings below |
| Availability | Multi-AZ DB instance with one standby |
| Identifier | `fraud-review-db` |
| Master username | `reviewadmin` |
| Credentials management | Self managed for this runbook |
| Instance class | `db.t3.micro`, if offered and permitted |
| Storage | General Purpose SSD `gp3`, 20 GiB |
| Storage autoscaling | Disabled for a predictable lab allocation |
| VPC | Fraud-review VPC |
| DB subnet group | `fraud-review-db-subnets` |
| Public access | No |
| Existing security group | Only `fraud-db-sg` |
| Database port | 5432 |
| Initial database name | `reviews` |
| Encryption | Enabled, using the default RDS key |
| Backup retention | 1 day |

Choose the **Multi-AZ DB instance** deployment, not the separate three-instance Multi-AZ DB cluster product. If the suggested class is unavailable, check the lab's permitted PostgreSQL classes and cost before choosing another.

Use a password manager to generate a random 32-character hexadecimal database password and retain it for the next step. Hexadecimal avoids URL-escaping problems. Do not reuse the write token as this password.

Leave optional monitoring features that require extra roles or charges disabled unless your lab requires them. Inspect the final summary, then create the database. You can build the container while RDS provisions.

Once the status is **Available**, copy the **Endpoint** from **Connectivity & security**. The endpoint is a hostname, without `https://` or a port.

**Checkpoint:** database is available, Multi-AZ is enabled, public access is disabled, encryption is enabled, and `reviews` was supplied as the initial database name.

## 6. Store the two application secrets

Open **Secrets Manager → Store a new secret**. For both secrets, select **Other type of secret**, switch to **Plaintext**, and replace the editor contents with the raw value. Do not wrap it in JSON or quotes. Use the default Secrets Manager encryption key.

| Secret name | Plaintext value |
| --- | --- |
| `fraud-review/database-url` | `postgresql://reviewadmin:YOUR_DB_PASSWORD@YOUR_RDS_ENDPOINT:5432/reviews?sslmode=require` |
| `fraud-review/write-token` | A separate random 64-character hexadecimal token |

Replace both URL placeholders with the actual database password and endpoint. Keep automatic rotation disabled for this initial setup. Copy each secret's complete ARN into your private deployment worksheet.

The execution role needs ECR image-pull and CloudWatch logging permissions plus `secretsmanager:GetSecretValue` for these two secrets. `AmazonECSTaskExecutionRolePolicy` alone does not grant access to application secrets. If using a customer-managed KMS key, additional decrypt permission is required. In Learner Lab, use `LabRole` only if it has the required permissions and trusts `ecs-tasks.amazonaws.com`. [AWS execution-role permissions](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/task_execution_IAM_role.html).

**Checkpoint:** both secrets contain raw strings and the database URL contains no placeholders. Never include their values in evidence screenshots.

## 7. Build and upload the container

### Create the ECR repository

Open **ECR → Private repositories → Create repository**:

- Name: `fraud-review`.
- Encryption: AES-256.
- Enable basic image scanning on push for this repository through the repository or private-registry scanning settings offered by your console.

### Build from the deployment-ready checkout

In your configured PowerShell window, from the repository root:

```powershell
$AccountId = (aws sts get-caller-identity --query Account --output text).Trim()
if ($LASTEXITCODE -ne 0) { throw "AWS identity lookup failed." }
$Registry = "$AccountId.dkr.ecr.$env:AWS_REGION.amazonaws.com"
$ImageTag = (git rev-parse --short=12 HEAD).Trim()
if ($LASTEXITCODE -ne 0) { throw "Git commit lookup failed." }
$ImageUri = "${Registry}/fraud-review:${ImageTag}"
$LoginPassword = aws ecr get-login-password --region $env:AWS_REGION
if ($LASTEXITCODE -ne 0) { throw "ECR login password lookup failed." }
$LoginPassword | docker login --username AWS --password-stdin $Registry
if ($LASTEXITCODE -ne 0) { throw "Docker login failed." }
Remove-Variable LoginPassword
docker build --platform linux/amd64 -f Dockerfile.workspace -t $ImageUri .
if ($LASTEXITCODE -ne 0) { throw "Container build failed." }
docker push $ImageUri
if ($LASTEXITCODE -ne 0) { throw "Container push failed." }
$ImageUri
```

Save the printed image URI. In ECR, confirm the tag exists and inspect its digest and scan results. Wait for the scan to finish; an unavailable result does not mean there are no vulnerabilities. Record findings for the report.

**Checkpoint:** the commit-tagged Linux AMD64 image is present in ECR and the build's model-verification step passed.

## 8. Create the target group and load balancer

### Target group

Open **EC2 → Target Groups → Create target group**:

| Setting | Value |
| --- | --- |
| Target type | IP addresses |
| Name | `fraud-review-tg` |
| Protocol / port | HTTP / 8765 |
| IP address type | IPv4 |
| VPC | Fraud-review VPC |
| Health check protocol / path | HTTP / `/livez` |
| Health check port | Traffic port |
| Healthy threshold | 2 |
| Unhealthy threshold | 3 |
| Timeout | 5 seconds |
| Interval | 15 seconds |
| Success codes | 200 |

Skip manually registering targets; ECS will register task IP addresses. After creation, edit the target group's attributes and set **Deregistration delay** to 30 seconds.

Use `/livez` for ALB checks. The runbook expects it to check the process without querying PostgreSQL. `/health` checks deeper dependencies and is used separately to verify database availability.

### Application Load Balancer

Open **EC2 → Load Balancers → Create load balancer → Application Load Balancer**:

- Name: `fraud-review-alb`.
- Scheme: Internet-facing.
- IP address type: IPv4.
- VPC: fraud-review VPC.
- Network mappings: both public subnets, one per AZ.
- Security group: only `fraud-alb-sg`.
- Listener: HTTP port 80, forwarding to `fraud-review-tg`.

Create the ALB. Under its attributes, enable **Drop invalid header fields**. Wait for its state to become **Active**, then copy its DNS name.

HTTP here follows the runbook's temporary lab stage. IP allowlisting does not encrypt traffic or identify individual analysts. Use synthetic demo data; complete the HTTPS section before using sensitive data.

**Checkpoint:** ALB is active with the correct listener and target group. Having zero registered targets is expected until the ECS service starts.

## 9. Create logs and the ECS task definition

### Log group and cluster

1. Open **CloudWatch → Logs → Log groups → Create log group**.
2. Name it `/ecs/fraud-review` and set retention to **14 days**.
3. Open **ECS → Clusters → Create cluster**.
4. Name it `fraud-review` and use Fargate infrastructure without EC2 instances.
5. Enable Container Insights if permitted, and create the cluster.

### Task definition

Open **ECS → Task definitions → Create new task definition with JSON**. Replace every `REPLACE_...` value below before creating it. Secret ARNs go in `valueFrom`; never paste passwords there.

The template mirrors the runbook's use of `LabRole` for both roles. A separate application task role is only needed for AWS API calls made by application code; in an unrestricted account, scope roles separately to the permissions actually needed. [AWS execution and task role distinction](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/task_execution_IAM_role.html).

```json
{
  "family": "fraud-review",
  "networkMode": "awsvpc",
  "requiresCompatibilities": ["FARGATE"],
  "cpu": "512",
  "memory": "1024",
  "runtimePlatform": {
    "cpuArchitecture": "X86_64",
    "operatingSystemFamily": "LINUX"
  },
  "executionRoleArn": "REPLACE_WITH_LAB_ROLE_ARN",
  "taskRoleArn": "REPLACE_WITH_LAB_ROLE_ARN",
  "containerDefinitions": [
    {
      "name": "workspace",
      "image": "REPLACE_WITH_ECR_IMAGE_URI",
      "essential": true,
      "user": "10001:10001",
      "readonlyRootFilesystem": true,
      "portMappings": [{"containerPort": 8765, "protocol": "tcp"}],
      "environment": [
        {"name": "ALLOWED_HOSTS", "value": "REPLACE_WITH_ALB_DNS"},
        {"name": "ALLOWED_ORIGINS", "value": "http://REPLACE_WITH_ALB_DNS"},
        {"name": "ACCESS_LOG", "value": "1"},
        {"name": "TRUST_PROXY", "value": "1"}
      ],
      "secrets": [
        {"name": "DATABASE_URL", "valueFrom": "REPLACE_WITH_DATABASE_URL_SECRET_ARN"},
        {"name": "WORKSPACE_WRITE_TOKEN", "valueFrom": "REPLACE_WITH_WRITE_TOKEN_SECRET_ARN"}
      ],
      "linuxParameters": {
        "initProcessEnabled": true,
        "capabilities": {"drop": ["ALL"]}
      },
      "mountPoints": [
        {"sourceVolume": "tmp", "containerPath": "/tmp", "readOnly": false},
        {"sourceVolume": "state", "containerPath": "/state", "readOnly": false}
      ],
      "healthCheck": {
        "command": [
          "CMD", "python", "-c",
          "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/livez', timeout=3).close()"
        ],
        "interval": 15,
        "timeout": 5,
        "retries": 3,
        "startPeriod": 60
      },
      "logConfiguration": {
        "logDriver": "awslogs",
        "options": {
          "awslogs-group": "/ecs/fraud-review",
          "awslogs-region": "REPLACE_WITH_REGION",
          "awslogs-stream-prefix": "workspace"
        }
      }
    }
  ],
  "volumes": [{"name": "tmp"}, {"name": "state"}]
}
```

`ALLOWED_HOSTS` contains the hostname only. `ALLOWED_ORIGINS` includes `http://` and has no trailing slash. The application must listen on `0.0.0.0:8765` inside the container.

The image must prepare `/tmp` and `/state` so UID 10001 can write to the mounted volumes. Fargate bind mounts default to root ownership unless configured appropriately through the image. A writable mount does not automatically give a non-root user write permission. Fix image/volume ownership if needed; changing the root filesystem to writable will not fix permissions on an overlaid mount. These volumes are temporary; saved reviews must live in PostgreSQL. [AWS bind mount behavior](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/bind-mounts.html).

**Checkpoint:** a task-definition revision exists with the correct image, port, secret references and log group. The revision can be greater than 1 if the family already existed.

## 10. Create the ECS service

Open **ECS → Clusters → fraud-review → Services → Create**:

| Setting | Value |
| --- | --- |
| Compute | Fargate, not Fargate Spot |
| Task definition | The revision created above |
| Service name | `workspace` |
| Scheduling | Replica |
| Desired tasks | 2 |
| VPC | Fraud-review VPC |
| Subnets | Both public subnets only |
| Security group | Only `fraud-task-sg` |
| Public IP | Enabled |
| Load balancer | Existing `fraud-review-alb` |
| Container / port | `workspace:8765` |
| Listener / target group | Existing HTTP 80 / `fraud-review-tg` |
| Health check grace period | 120 seconds |
| Deployment | Rolling update |
| Minimum healthy percentage | 100 |
| Maximum percentage | 200 |
| Deployment circuit breaker | Enabled, with rollback |
| Availability Zone rebalancing | Enabled, if available |

Create the service and inspect **Events** while it starts. Rollback needs a previously successful deployment; it cannot rescue an initial deployment that never worked.

**Checkpoint:** two running, healthy tasks in different AZs and two healthy targets under **EC2 → Target Groups → fraud-review-tg → Targets**. A running task alone is not enough: its ALB health check must pass.

## 11. Verify the app and shared database

From an allowlisted laptop:

```powershell
$AlbDns = "REPLACE_WITH_ALB_DNS"
$BaseUrl = "http://$AlbDns"
curl.exe --fail-with-body --max-time 15 "$BaseUrl/livez"
curl.exe --fail-with-body --max-time 15 "$BaseUrl/health"
```

The deployment-ready application should return `{"status":"alive"}` from `/livez` and report `"storage":"postgresql"` from `/health`.

Open the base URL in a browser, select a case and save a review with a note. Reload and reopen the case several times. The saved history must persist. Later, repeat after replacing a task to provide stronger evidence that state is stored outside the container.

Check **CloudWatch → Log groups → /ecs/fraud-review** for logs from both tasks. If a secret changes, deploy replacement tasks so they receive its updated value.

## 12. Set up scaling and monitoring

### Service auto scaling

In the ECS service's scaling settings, configure:

- Minimum tasks: 2.
- Maximum tasks: 4.
- Policy: target tracking.
- Metric: `ALBRequestCountPerTarget` for `fraud-review-tg` and its ALB.
- Target: 50 requests per target per minute, matching the demonstration runbook.
- Scale-out cooldown: 60 seconds.
- Scale-in cooldown: 300 seconds.

This is a demonstration threshold, not a measured production capacity limit. If auto scaling or its service-linked role is blocked, retain two tasks and demonstrate manual scaling from two to three and back. Record that limitation.

### CloudWatch alarms

Open **CloudWatch → Alarms → Create alarm → Select metric → ApplicationELB**. Choose metrics for your load balancer and target group.

| Alarm name | Metric | Statistic | Period | Condition |
| --- | --- | --- | --- | --- |
| `fraud-review-unhealthy-targets` | `UnHealthyHostCount` | Maximum | 1 minute | At least 1, for 2 of 2 periods |
| `fraud-review-target-5xx` | `HTTPCode_Target_5XX_Count` | Sum | 1 minute | At least 5, for 2 of 2 periods |

Treat missing data as **not breaching**. These alarms appear in CloudWatch without notifications. To receive messages, configure an allowed SNS topic, subscribe your email and confirm the subscription.

In **Logs Insights**, choose `/ecs/fraud-review`, set a recent time range and run the query from the supplied runbook:

```text
fields @timestamp, @message
| filter @message like /HTTP\/1.1"/ and @message not like /livez/
| parse @message /"(?<method>[A-Z]+) (?<path>\S+) HTTP\/1.1" (?<status>\d{3})/
| stats count() as requests by method, status
```

The query assumes the runbook's access-log format. Inspect actual messages and adapt it if the deployed version logs structured JSON instead.

## 13. Collect functional, security and resilience evidence

Use synthetic cases. Record UTC time, image tag, task-definition revision, expected behavior and actual results for each test. Create a local evidence folder:

```powershell
New-Item -ItemType Directory -Force -Path .\evidence\aws | Out-Null
(Get-Date).ToUniversalTime().ToString("o")
```

### Security checks

Before enabling Cognito, run these from an allowlisted laptop:

```powershell
curl.exe -s -o NUL -w "%{http_code}`n" --max-time 15 -H "Host: evil.example" "$BaseUrl/api/session"
curl.exe -s -o NUL -w "%{http_code}`n" --max-time 15 -X POST -H "Origin: https://evil.example" -H "Content-Type: application/json" -d "{}" "$BaseUrl/api/cases/x/reviews"
curl.exe -s -o NUL -w "%{http_code}`n" --max-time 15 -X POST -H "Origin: $BaseUrl" -H "Content-Type: application/json" -d "{}" "$BaseUrl/api/cases/x/reviews"
```

The runbook expects `400`, `403` and `403`, respectively. Verify these expectations against the deployed application version.

Copy a running task's public IP from its ECS networking details and test:

```powershell
$TaskPublicIp = "REPLACE_WITH_TASK_PUBLIC_IP"
curl.exe -s -o NUL -w "%{http_code}`n" --max-time 8 "http://${TaskPublicIp}:8765/livez"
```

Expect a timeout and `000`, showing the task cannot be accessed directly. Also test the ALB from a connection whose public IP is not allowlisted; it should time out. Save screenshots of the chained security groups, private/encrypted Multi-AZ database and secret ARN references. A timeout alone is not proof of the database's security configuration.

### Task replacement

Start the probe from the deployment-ready repository:

```powershell
.\.venv\Scripts\python.exe scripts\probe_availability.py --base $BaseUrl --paths /livez /health --seconds 300 --out evidence\aws\resilience-task-stop.csv
```

After about 30 seconds, use **ECS → workspace → Tasks** to select and stop one task. Leave the second task running. Observe service responses, replacement task creation and restored healthy-target count. Record any actual failed requests rather than assuming zero interruption.

### Database failover

With both tasks healthy again, start:

```powershell
.\.venv\Scripts\python.exe scripts\probe_availability.py --base $BaseUrl --paths /livez /health --seconds 420 --out evidence\aws\resilience-db-failover.csv
```

After about 30 seconds, open **RDS → fraud-review-db → Actions → Reboot**, select the failover option and confirm. Observe `/livez` remaining available while `/health` may briefly fail, then recover. Check the primary AZ changes, task IDs remain the same and the saved review still exists. Recovery time varies; report what you measure.

### Scaling

If automatic scaling is configured, run:

```powershell
.\.venv\Scripts\python.exe scripts\generate_load.py --url "$BaseUrl/livez" --workers 8 --minutes 8
```

Observe request-count metrics and scaling activities. Record whether desired task count rises above two and later returns to two after load ends and cooldowns pass.

Save results in the existing `evidence/test-functional.md`, `evidence/test-security.md`, `evidence/test-resilience.md`, `evidence/monitoring.md` and `evidence/threat-control-map.md` as appropriate. Review screenshots and exports before committing: redact credentials, tokens, account IDs, public IPs and ALB/RDS hostnames as required by the supplied runbook.

A stopped task can deregister before the unhealthy-target alarm's two-minute evaluation condition is met. Lack of an alarm during that test does not automatically mean monitoring is broken; keep the actual alarm history and explain it.

## 14. Optional HTTPS and Cognito sign-in

Complete the baseline deployment first. Use this section if the lab permits ACM and Cognito and you can supply a certificate.

1. For a domain you control, request a public certificate in **ACM**, in the ALB's Region, and complete DNS validation. Create a DNS record pointing that hostname to the ALB. You cannot validate ownership of the AWS-owned ALB hostname. For the runbook's no-domain lab variant, import a separately prepared self-signed certificate and matching private key into ACM; browsers will not trust it automatically.
2. In **Cognito**, create a user pool named `fraud-review-analysts` and disable public self-registration.
3. Create a user-pool domain and a confidential app client with a client secret, authorization-code grant, Cognito identity provider and the `openid` and `email` scopes.
4. Set the allowed callback URL to `https://YOUR_APP_HOSTNAME/oauth2/idpresponse`. Use the actual hostname users will visit, in lowercase.
5. Create analyst users administratively and distribute their temporary passwords privately.
6. Add TCP 443 inbound rules to `fraud-alb-sg` for the team's `/32` addresses.
7. Add an HTTPS 443 listener to the ALB using your certificate. Its ordered actions must first authenticate with the Cognito pool/client/domain, then forward to `fraud-review-tg`.
8. Create a task-definition revision with `ALLOWED_HOSTS` set to the chosen app hostname and `ALLOWED_ORIGINS` set to `https://YOUR_APP_HOSTNAME`. Update the service to that revision and wait for healthy tasks.
9. Change the HTTP 80 listener to redirect to HTTPS 443, preserving the request host, path and query. If using a custom domain, set the redirect hostname explicitly to that domain.
10. Verify sign-in, review saving and reload behavior in a browser.

ALB authentication requires an HTTPS listener and a compatible Cognito app client; the deployer also needs `cognito-idp:DescribeUserPoolClient`. [AWS ALB authentication setup](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/listener-authenticate-users.html).

The original unauthenticated curl/load/probe commands no longer test application behavior through the ALB once sign-in is enforced; they may receive login redirects. ALB target health checks still go directly to tasks. Sign-in also does not automatically change the analyst identity stored by the application: the runbook identifies that as a separate code change.

## 15. Pause, resume and remove the deployment

### Pause between sessions

1. If auto scaling was enabled, suspend its dynamic scale-in, dynamic scale-out and scheduled scaling, or remove the demo scaling policy and scheduled actions before pausing. Set the scaling minimum to zero. Lowering the minimum alone does not prevent auto scaling from starting tasks again.
2. Update ECS service `workspace` to desired count **0** and wait for all tasks to stop.
3. In RDS, select `fraud-review-db` and choose **Actions → Stop temporarily**.

If the console does not expose scaling suspension, use this PowerShell command before reducing the service count:

```powershell
aws application-autoscaling register-scalable-target --service-namespace ecs --scalable-dimension ecs:service:DesiredCount --resource-id service/fraud-review/workspace --min-capacity 0 --max-capacity 4 --suspended-state "DynamicScalingInSuspended=true,DynamicScalingOutSuspended=true,ScheduledScalingSuspended=true"
```

Run it only if the service was registered for auto scaling. Confirm success before continuing. [AWS scaling suspension and resumption](https://docs.aws.amazon.com/autoscaling/application/userguide/application-auto-scaling-suspend-resume-scaling.html).

RDS automatically starts a stopped database after seven days. Storage and applicable backup charges continue while it is stopped. [AWS RDS stop/start behavior](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/USER_StopInstance.html). The ALB, its public IPv4 addresses and retained logs, images and secrets can also continue to incur charges. Do not treat ending a lab session as a complete teardown.

The supplied runbook's USD 3–4/day estimate is not a verified quote. Check the lab budget and estimate your selected configuration using the [AWS Pricing Calculator](https://calculator.aws/), including Multi-AZ RDS, Fargate, ALB capacity, public IPv4 addresses, Container Insights, logs, ECR and Secrets Manager.

### Resume

1. Start a new lab session and refresh the laptop credentials.
2. Start the RDS instance and wait until it is available.
3. Restore service desired count to two and wait for healthy tasks and targets.
4. Restore scaling minimum two, maximum four and the policy, if removed. If you suspended scaling, re-enable it:

```powershell
aws application-autoscaling register-scalable-target --service-namespace ecs --scalable-dimension ecs:service:DesiredCount --resource-id service/fraud-review/workspace --min-capacity 2 --max-capacity 4 --suspended-state "DynamicScalingInSuspended=false,DynamicScalingOutSuspended=false,ScheduledScalingSuspended=false"
```

5. Update changed team IP rules and repeat the functional check.

### Teardown when the project is finished

Download and redact evidence first. Decide whether the database needs a final snapshot; deleting without one permanently loses its stored reviews.

Delete only this project's resources, in dependency order:

1. Remove scaling policies and deregister the ECS scalable target; set desired tasks to zero and delete the service.
2. Wait for tasks to stop, deregister its task-definition revisions and delete the empty ECS cluster.
3. Delete the ALB/listeners, wait for deletion, then delete the target group.
4. Delete the database using your chosen snapshot option; disable deletion protection first if enabled. Wait for deletion, then delete its DB subnet group.
5. Delete the two project secrets, ECR repository/images, log group and alarms. Prefer the normal secret recovery window unless immediate deletion is specifically needed.
6. If created, remove the Cognito domain and pool, unused ACM certificate, project DNS record and dedicated SNS resources.
7. Wait for service-managed network interfaces to disappear. Remove the database, task and ALB security groups in that order.
8. Delete the four subnets and custom route tables, detach/delete the internet gateway, then delete the project VPC. The console VPC deletion workflow can remove eligible dependencies after you review its list.
9. Review retained snapshots, backups, secrets pending deletion and any other remaining project resources that may still incur charges. Keep the shared lab IAM role.

## 16. Troubleshooting

Start with **ECS → Service → Events**, then the stopped task's reason, then its CloudWatch logs.

| Symptom | Check or fix |
| --- | --- |
| AWS CLI reports expired credentials | Restart the lab if needed and replace all three temporary profile values |
| Container build cannot find `Dockerfile.workspace` | Obtain the deployment-readiness checkout; the inspected workspace lacks it |
| `CannotPullContainerError` | Image URI/tag, execution role, public IP assignment and public subnet internet route |
| Secret-related `ResourceInitializationError` | Correct secret ARN/Region, execution-role permissions and network access |
| `exec format error` | Rebuild the image for `linux/amd64` |
| Permission denied in `/tmp` or `/state` | Fix UID 10001 permissions on the mounted volume through the image/volume setup |
| Database connection failure | RDS availability, exact URL, database name and 5432 rule from `fraud-task-sg` |
| Tasks run but targets stay unhealthy | App listens on `0.0.0.0:8765`, `/livez` exists, ALB-to-task SG rule is correct |
| `Host not allowed` | `ALLOWED_HOSTS` matches the hostname the user visits |
| Saving returns 403 | Shared write-token secret on both tasks and matching HTTP/HTTPS origin |
| One teammate cannot load the page | Their current public IPv4 address matches an ALB `/32` rule |
| Task exits or is killed for memory | Inspect stopped reason and memory metrics; increase task memory if needed |
| Model/evidence mismatch at startup | Deploy a compatible image and database or plan a migration; do not casually drop review tables |
| No alarm during task replacement | Inspect deregistration timing and alarm evaluation periods before claiming an alarm failure |
| Auto scaling denied | Record the lab constraint and use manual desired-count changes |

**Deployment completion check:** two healthy tasks across two AZs, two healthy ALB targets, a private encrypted Multi-AZ database, shared review persistence, working logs, recorded test results and a documented pause/teardown plan.
