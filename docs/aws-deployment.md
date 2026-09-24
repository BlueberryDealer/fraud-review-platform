# AWS deployment runbook

This runbook builds the fraud review platform on AWS: two Fargate tasks across two
availability zones behind an Application Load Balancer, a Multi-AZ PostgreSQL
database, secrets in Secrets Manager, and logs and alarms in CloudWatch. Each phase
ends with a checkpoint. Do not continue past a checkpoint that fails.

| Resource | Purpose |
| --- | --- |
| VPC, 2 public + 2 private subnets | Network across two availability zones |
| Security groups (ALB, tasks, database) | Chained access: internet → ALB → tasks → database |
| RDS PostgreSQL, Multi-AZ | Shared review state with automatic failover |
| Secrets Manager (2 secrets) | Database URL and shared write token |
| ECR repository | Container image, tagged with the git commit |
| Application Load Balancer | Single entry point, health checks, spreads traffic |
| ECS Fargate cluster and service | Two tasks, replaced automatically when they fail |
| Application Auto Scaling | Adds tasks under load, 2 to 4 |
| CloudWatch logs, Container Insights, alarms | Monitoring evidence |

**Time:** about 2 hours for the first run, most of it waiting for the database.
**Cost:** roughly USD 3–4 per day while running. See [Cost control](#14-pause-between-sessions).

---

## 0. Read this first

**Everything is built in one Learner Lab account** — the deployer's. Other members
cannot sign in to it. Their jobs are to send the deployer their public IP address,
check the running service from their own machine, and write up the evidence.

| Role | Who | Phases |
| --- | --- | --- |
| Deployer | Russell | 2–9, 11, 12, 14, 15 |
| Image builder | Deployer's laptop (needs the account's credentials) | 6 |
| Functional check | Derrick | 10 |
| Monitoring evidence | Daryl | 11, 12.3 |
| Data/AI and resilience write-up | Mowli | 12.2 |

**Two places run commands.** Blocks marked **[CloudShell]** run in AWS CloudShell
(the `>_` icon in the AWS console). Blocks marked **[Laptop]** run in PowerShell on
the deployer's machine from the repository root.

**Redact before committing.** Account IDs, the load balancer address, the database
host and public IP addresses must not appear in anything committed. Phase 12 pipes
every output through a redaction script.

**Region.** Learner Lab normally allows only `us-east-1`. The architecture diagram
currently says `ap-southeast-1`; update it to whatever Phase 2 reports.

---

## 1. Prerequisites

**[Laptop]** The repository must include the deployment-readiness changes
(`/livez`, shared write token, request logging) and a clean working tree, because
the image is tagged with the commit hash.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" 2>&1 | Select-Object -Last 3
git status --porcelain          # must print nothing
git rev-parse --short=12 HEAD   # this becomes the image tag
```

Also needed on the deployer's laptop: Docker Desktop running, and AWS CLI v2
(`aws --version`).

Every member runs this and sends the result to the deployer:

```powershell
(Invoke-RestMethod https://checkip.amazonaws.com).Trim()
```

Home and campus networks change address. If the service stops loading for someone,
their IP has changed; re-run Phase 4.3 for the new address.

---

## 2. Check what the account allows

**[CloudShell]** Start the Learner Lab session, open CloudShell, and run:

```bash
aws configure get region
for c in "sts get-caller-identity" "ecs list-clusters" "ecr describe-repositories" \
         "rds describe-db-instances" "elbv2 describe-load-balancers" \
         "secretsmanager list-secrets" "logs describe-log-groups --limit 1" \
         "application-autoscaling describe-scalable-targets --service-namespace ecs" \
         "cognito-idp list-user-pools --max-results 1" "acm list-certificates"; do
  printf "%-60s " "$c"; aws $c >/dev/null 2>&1 && echo OK || echo DENIED
done
aws iam list-roles --query "Roles[?RoleName=='LabRole'].Arn" --output text
aws iam create-role --role-name probe-delete-me \
  --assume-role-policy-document '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"ecs-tasks.amazonaws.com"},"Action":"sts:AssumeRole"}]}' \
  >/dev/null 2>&1 && { echo "custom IAM roles: ALLOWED"; aws iam delete-role --role-name probe-delete-me; } \
  || echo "custom IAM roles: DENIED"
```

| Result | What it means |
| --- | --- |
| `ecs`, `ecr`, `rds`, `elbv2` DENIED | Stop. Fargate cannot be deployed from this account |
| `LabRole` ARN printed, custom roles DENIED | Normal for Learner Lab. This runbook uses `LabRole` for the tasks |
| `application-autoscaling` DENIED | Skip Phase 9.2; demonstrate scaling by changing desired count manually |
| `cognito-idp` or `acm` DENIED | Skip Phase 13; the IP allowlist is the access control |

Keep the output. It belongs in the report as the record of platform constraints.

---

## 3. Session setup

**[CloudShell]** Create an environment file. Every resource ID is saved to it, so a
new CloudShell session only needs `source ~/fraud-env.sh`. Replace the IPs with
every member's address from Phase 1.

```bash
cat > ~/fraud-env.sh << 'EOF'
save() { echo "export $1=\"$2\"" >> ~/fraud-env.sh; export "$1=$2"; }
EOF
source ~/fraud-env.sh
save AWS_REGION "$(aws configure get region)"
save ACCOUNT_ID "$(aws sts get-caller-identity --query Account --output text)"
save LAB_ROLE_ARN "arn:aws:iam::${ACCOUNT_ID}:role/LabRole"
save TEAM_CIDRS "203.0.113.10/32 198.51.100.24/32"   # replace with the team's IPs
```

**Every new CloudShell session starts with `source ~/fraud-env.sh`.**

---

## 4. Network

### 4.1 VPC, subnets and routing

**[CloudShell]** Public subnets hold the load balancer and the tasks. Private
subnets hold the database and have no route to the internet.

```bash
source ~/fraud-env.sh
save VPC_ID "$(aws ec2 create-vpc --cidr-block 10.0.0.0/16 \
  --tag-specifications 'ResourceType=vpc,Tags=[{Key=Name,Value=fraud-review-vpc}]' \
  --query Vpc.VpcId --output text)"
aws ec2 modify-vpc-attribute --vpc-id "$VPC_ID" --enable-dns-hostnames '{"Value":true}'

save AZ1 "$(aws ec2 describe-availability-zones --query 'AvailabilityZones[0].ZoneName' --output text)"
save AZ2 "$(aws ec2 describe-availability-zones --query 'AvailabilityZones[1].ZoneName' --output text)"

subnet() { aws ec2 create-subnet --vpc-id "$VPC_ID" --cidr-block "$1" --availability-zone "$2" \
  --tag-specifications "ResourceType=subnet,Tags=[{Key=Name,Value=$3}]" --query Subnet.SubnetId --output text; }
save PUB1  "$(subnet 10.0.1.0/24  "$AZ1" fraud-public-a)"
save PUB2  "$(subnet 10.0.2.0/24  "$AZ2" fraud-public-b)"
save PRIV1 "$(subnet 10.0.11.0/24 "$AZ1" fraud-private-a)"
save PRIV2 "$(subnet 10.0.12.0/24 "$AZ2" fraud-private-b)"

save IGW_ID "$(aws ec2 create-internet-gateway --query InternetGateway.InternetGatewayId --output text)"
aws ec2 attach-internet-gateway --internet-gateway-id "$IGW_ID" --vpc-id "$VPC_ID"
save PUBLIC_RT "$(aws ec2 create-route-table --vpc-id "$VPC_ID" --query RouteTable.RouteTableId --output text)"
aws ec2 create-route --route-table-id "$PUBLIC_RT" --destination-cidr-block 0.0.0.0/0 --gateway-id "$IGW_ID"
aws ec2 associate-route-table --route-table-id "$PUBLIC_RT" --subnet-id "$PUB1"
aws ec2 associate-route-table --route-table-id "$PUBLIC_RT" --subnet-id "$PUB2"
```

The private subnets keep the VPC's main route table, which has no internet route.

### 4.2 Security groups

**[CloudShell]** Each tier accepts traffic only from the tier in front of it.

```bash
source ~/fraud-env.sh
sg() { aws ec2 create-security-group --group-name "$1" --description "$2" --vpc-id "$VPC_ID" \
  --query GroupId --output text; }
save ALB_SG  "$(sg fraud-alb-sg  'Load balancer: team IP addresses only')"
save TASK_SG "$(sg fraud-task-sg 'Tasks: port 8765 from the load balancer only')"
save DB_SG   "$(sg fraud-db-sg   'Database: port 5432 from the tasks only')"

aws ec2 authorize-security-group-ingress --group-id "$TASK_SG" --protocol tcp --port 8765 --source-group "$ALB_SG"
aws ec2 authorize-security-group-ingress --group-id "$DB_SG"   --protocol tcp --port 5432 --source-group "$TASK_SG"
```

### 4.3 Allow the team's IP addresses

**[CloudShell]** Re-run this block whenever someone's address changes.

```bash
source ~/fraud-env.sh
for cidr in $TEAM_CIDRS; do
  aws ec2 authorize-security-group-ingress --group-id "$ALB_SG" --protocol tcp --port 80 --cidr "$cidr"
done
```

**Checkpoint 4**

```bash
aws ec2 describe-security-groups --group-ids "$ALB_SG" "$TASK_SG" "$DB_SG" \
  --query 'SecurityGroups[].{name:GroupName,in:IpPermissions[].{port:FromPort,from:[IpRanges[].CidrIp,UserIdGroupPairs[].GroupId]}}' --output json
```

The ALB group lists only team `/32` addresses; the task group lists only the ALB
group's ID; the database group lists only the task group's ID. No group allows
`0.0.0.0/0` inbound.

---

## 5. Secrets and database

### 5.1 Secrets

**[CloudShell]** The database password goes straight into Secrets Manager and is
never written to the environment file. The host is filled in once the database
exists. A hex password avoids characters that need escaping in a URL.

```bash
source ~/fraud-env.sh
DB_PASSWORD="$(openssl rand -hex 16)"
save DB_URL_SECRET_ARN "$(aws secretsmanager create-secret --name fraud-review/database-url \
  --description 'PostgreSQL connection URL for the review service' \
  --secret-string "postgresql://reviewadmin:${DB_PASSWORD}@__DB_HOST__:5432/reviews?sslmode=require" \
  --query ARN --output text)"
save TOKEN_SECRET_ARN "$(aws secretsmanager create-secret --name fraud-review/write-token \
  --description 'Write token shared by every task behind the load balancer' \
  --secret-string "$(openssl rand -hex 32)" --query ARN --output text)"
```

Keep this CloudShell tab open until 5.2 has started — `DB_PASSWORD` exists only in
this session.

### 5.2 PostgreSQL, Multi-AZ

**[CloudShell]**

```bash
aws rds create-db-subnet-group --db-subnet-group-name fraud-review-db-subnets \
  --db-subnet-group-description 'Private subnets for the review database' \
  --subnet-ids "$PRIV1" "$PRIV2"

aws rds create-db-instance \
  --db-instance-identifier fraud-review-db \
  --engine postgres --db-instance-class db.t3.micro \
  --allocated-storage 20 --storage-type gp3 --storage-encrypted \
  --master-username reviewadmin --master-user-password "$DB_PASSWORD" \
  --db-name reviews \
  --db-subnet-group-name fraud-review-db-subnets --vpc-security-group-ids "$DB_SG" \
  --multi-az --no-publicly-accessible --backup-retention-period 1
unset DB_PASSWORD
```

The database takes 15–30 minutes. Continue with Phase 6 meanwhile, then return:

```bash
source ~/fraud-env.sh
aws rds wait db-instance-available --db-instance-identifier fraud-review-db
save DB_HOST "$(aws rds describe-db-instances --db-instance-identifier fraud-review-db \
  --query 'DBInstances[0].Endpoint.Address' --output text)"
aws secretsmanager put-secret-value --secret-id "$DB_URL_SECRET_ARN" --secret-string \
  "$(aws secretsmanager get-secret-value --secret-id "$DB_URL_SECRET_ARN" --query SecretString --output text \
     | sed "s/__DB_HOST__/${DB_HOST}/")"
```

If CloudShell times out during the wait, just run the block again; the password is
already safe in Secrets Manager.

**Checkpoint 5**

```bash
aws rds describe-db-instances --db-instance-identifier fraud-review-db --query \
 'DBInstances[0].{status:DBInstanceStatus,multiAZ:MultiAZ,public:PubliclyAccessible,encrypted:StorageEncrypted,primary:AvailabilityZone,standby:SecondaryAvailabilityZone}'
aws secretsmanager get-secret-value --secret-id "$DB_URL_SECRET_ARN" --query SecretString --output text | grep -c __DB_HOST__
```

Expect `available`, `multiAZ: true`, `public: false`, `encrypted: true`, two
different availability zones, and the final command printing `0`.

---

## 6. Container image

### 6.1 Repository

**[CloudShell]** Images are scanned for known vulnerabilities on every push.

```bash
source ~/fraud-env.sh
aws ecr create-repository --repository-name fraud-review \
  --image-scanning-configuration scanOnPush=true --encryption-configuration encryptionType=AES256
```

### 6.2 Build and push

**[Laptop]** In the Learner Lab page, open **AWS Details → AWS CLI → Show**, and paste
the whole block into `%USERPROFILE%\.aws\credentials`. These credentials expire with
the session.

```powershell
$REGION   = "us-east-1"                      # the region from Phase 2
$ACCOUNT  = (aws sts get-caller-identity --query Account --output text)
$REGISTRY = "$ACCOUNT.dkr.ecr.$REGION.amazonaws.com"
$TAG      = (git rev-parse --short=12 HEAD)

aws ecr get-login-password --region $REGION | docker login --username AWS --password-stdin $REGISTRY
docker build --platform linux/amd64 -f Dockerfile.workspace -t "$REGISTRY/fraud-review:$TAG" .
docker push "$REGISTRY/fraud-review:$TAG"
$TAG
```

`--platform linux/amd64` matters: Fargate runs x86 by default, and an image built on
an Apple Silicon Mac fails with `exec format error` without it. The build itself
fails if the model bundle does not verify, which is intentional.

**[CloudShell]** Record the tag the laptop printed:

```bash
source ~/fraud-env.sh
save IMAGE_TAG "paste-the-12-character-tag-here"
save IMAGE_URI "${ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com/fraud-review:${IMAGE_TAG}"
```

**Checkpoint 6**

```bash
aws ecr describe-images --repository-name fraud-review --image-ids imageTag="$IMAGE_TAG" \
  --query 'imageDetails[0].{tag:imageTags[0],digest:imageDigest,pushed:imagePushedAt}'
aws ecr describe-image-scan-findings --repository-name fraud-review --image-id imageTag="$IMAGE_TAG" \
  --query 'imageScanFindings.findingSeverityCounts'
```

Record the digest and the severity counts. Critical findings belong in the threat map.

---

## 7. Load balancer

**[CloudShell]** The target group health check uses `/livez`, which does not query
the database. A database failover then makes requests return 503 briefly instead
of every task being marked unhealthy and replaced at once.

```bash
source ~/fraud-env.sh
save ALB_ARN "$(aws elbv2 create-load-balancer --name fraud-review-alb --type application \
  --scheme internet-facing --subnets "$PUB1" "$PUB2" --security-groups "$ALB_SG" \
  --query 'LoadBalancers[0].LoadBalancerArn' --output text)"
save ALB_DNS "$(aws elbv2 describe-load-balancers --load-balancer-arns "$ALB_ARN" \
  --query 'LoadBalancers[0].DNSName' --output text)"
aws elbv2 modify-load-balancer-attributes --load-balancer-arn "$ALB_ARN" \
  --attributes Key=routing.http.drop_invalid_header_fields.enabled,Value=true

save TG_ARN "$(aws elbv2 create-target-group --name fraud-review-tg --protocol HTTP --port 8765 \
  --vpc-id "$VPC_ID" --target-type ip \
  --health-check-path /livez --health-check-interval-seconds 15 --health-check-timeout-seconds 5 \
  --healthy-threshold-count 2 --unhealthy-threshold-count 3 --matcher HttpCode=200 \
  --query 'TargetGroups[0].TargetGroupArn' --output text)"
aws elbv2 modify-target-group-attributes --target-group-arn "$TG_ARN" \
  --attributes Key=deregistration_delay.timeout_seconds,Value=30

aws elbv2 create-listener --load-balancer-arn "$ALB_ARN" --protocol HTTP --port 80 \
  --default-actions Type=forward,TargetGroupArn="$TG_ARN"

save LB_SUFFIX "${ALB_ARN#*:loadbalancer/}"
save TG_SUFFIX "${TG_ARN##*:}"
echo "$ALB_DNS"
```

**Checkpoint 7:** `aws elbv2 describe-load-balancers --load-balancer-arns "$ALB_ARN" --query 'LoadBalancers[0].State.Code'` prints `active`.

---

## 8. Logs, cluster and task definition

**[CloudShell]**

```bash
source ~/fraud-env.sh
aws logs create-log-group --log-group-name /ecs/fraud-review
aws logs put-retention-policy --log-group-name /ecs/fraud-review --retention-in-days 14
aws ecs create-cluster --cluster-name fraud-review --settings name=containerInsights,value=enabled
```

The task definition keeps the container's local hardening: non-root user,
read-only root filesystem, all Linux capabilities dropped. Secrets are referenced by
ARN, so their values never appear in the task definition.

```bash
cat > ~/taskdef.json << EOF
{
  "family": "fraud-review",
  "networkMode": "awsvpc",
  "requiresCompatibilities": ["FARGATE"],
  "cpu": "512",
  "memory": "1024",
  "runtimePlatform": {"cpuArchitecture": "X86_64", "operatingSystemFamily": "LINUX"},
  "executionRoleArn": "${LAB_ROLE_ARN}",
  "taskRoleArn": "${LAB_ROLE_ARN}",
  "containerDefinitions": [{
    "name": "workspace",
    "image": "${IMAGE_URI}",
    "essential": true,
    "user": "10001:10001",
    "readonlyRootFilesystem": true,
    "portMappings": [{"containerPort": 8765, "protocol": "tcp"}],
    "environment": [
      {"name": "ALLOWED_HOSTS", "value": "${ALB_DNS}"},
      {"name": "ALLOWED_ORIGINS", "value": "http://${ALB_DNS}"},
      {"name": "ACCESS_LOG", "value": "1"},
      {"name": "TRUST_PROXY", "value": "1"}
    ],
    "secrets": [
      {"name": "DATABASE_URL", "valueFrom": "${DB_URL_SECRET_ARN}"},
      {"name": "WORKSPACE_WRITE_TOKEN", "valueFrom": "${TOKEN_SECRET_ARN}"}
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
    "logConfiguration": {
      "logDriver": "awslogs",
      "options": {"awslogs-group": "/ecs/fraud-review", "awslogs-region": "${AWS_REGION}", "awslogs-stream-prefix": "workspace"}
    }
  }],
  "volumes": [{"name": "tmp"}, {"name": "state"}]
}
EOF
aws ecs register-task-definition --cli-input-json file://$HOME/taskdef.json \
  --query 'taskDefinition.{family:family,revision:revision}'
```

**Checkpoint 8:** the command prints `"revision": 1`. Then confirm no secret value
is visible:

```bash
aws ecs describe-task-definition --task-definition fraud-review \
  --query 'taskDefinition.containerDefinitions[0].{environment:environment,secrets:secrets}'
```

---

## 9. Service and auto scaling

### 9.1 Service

**[CloudShell]** The deployment circuit breaker rolls back automatically if a new
revision never becomes healthy.

```bash
source ~/fraud-env.sh
aws ecs create-service --cluster fraud-review --service-name workspace \
  --task-definition fraud-review --desired-count 2 --launch-type FARGATE \
  --network-configuration "awsvpcConfiguration={subnets=[$PUB1,$PUB2],securityGroups=[$TASK_SG],assignPublicIp=ENABLED}" \
  --load-balancers "targetGroupArn=$TG_ARN,containerName=workspace,containerPort=8765" \
  --health-check-grace-period-seconds 120 \
  --deployment-configuration "maximumPercent=200,minimumHealthyPercent=100,deploymentCircuitBreaker={enable=true,rollback=true}" \
  --query 'service.serviceName'
aws ecs wait services-stable --cluster fraud-review --services workspace
```

Tasks sit in public subnets with a public IP so they can reach ECR, Secrets Manager
and CloudWatch without a NAT gateway, which Learner Lab restricts. The task security
group still admits nothing except the load balancer.

**Checkpoint 9.1**

```bash
aws ecs describe-tasks --cluster fraud-review \
  --tasks $(aws ecs list-tasks --cluster fraud-review --service-name workspace --query 'taskArns' --output text) \
  --query 'tasks[].{az:availabilityZone,status:lastStatus,health:healthStatus}' --output table
aws elbv2 describe-target-health --target-group-arn "$TG_ARN" \
  --query 'TargetHealthDescriptions[].TargetHealth.State' --output text
```

Two tasks, `RUNNING`, `HEALTHY`, in **two different** availability zones; two
`healthy` targets. If not, see [Troubleshooting](#troubleshooting).

### 9.2 Auto scaling

**[CloudShell]** Skip if Phase 2 showed `application-autoscaling` DENIED.

```bash
source ~/fraud-env.sh
aws application-autoscaling register-scalable-target --service-namespace ecs \
  --scalable-dimension ecs:service:DesiredCount --resource-id service/fraud-review/workspace \
  --min-capacity 2 --max-capacity 4
aws application-autoscaling put-scaling-policy --service-namespace ecs \
  --scalable-dimension ecs:service:DesiredCount --resource-id service/fraud-review/workspace \
  --policy-name alb-requests-per-target --policy-type TargetTrackingScaling \
  --target-tracking-scaling-policy-configuration "{\"TargetValue\":50.0,\"PredefinedMetricSpecification\":{\"PredefinedMetricType\":\"ALBRequestCountPerTarget\",\"ResourceLabel\":\"${LB_SUFFIX}/${TG_SUFFIX}\"},\"ScaleOutCooldown\":60,\"ScaleInCooldown\":300}"
```

---

## 10. Verify the service

**[Laptop]** From an allowlisted machine, with the address from Phase 7:

```powershell
$ALB = "paste-the-alb-dns-name"
curl.exe -s "http://$ALB/livez"
curl.exe -s "http://$ALB/health"
```

Expect `{"status":"alive"}`, and `/health` reporting `"storage":"postgresql"`.
Every later **[Laptop]** block uses `$ALB`; set it again in any new PowerShell window.

Then open `http://<alb-dns>/` in a browser, open the case, and save a review with a
note. Reload the page several times: the review history must stay the same on every
reload, because each reload may be served by a different task. A save that fails with
403 means the tasks are not sharing the write token.

---

## 11. Monitoring

**[CloudShell]**

```bash
source ~/fraud-env.sh
alarm() { aws cloudwatch put-metric-alarm --alarm-name "$1" --namespace AWS/ApplicationELB \
  --metric-name "$2" --statistic "$3" --period 60 --evaluation-periods 2 --threshold "$4" \
  --comparison-operator GreaterThanOrEqualToThreshold --treat-missing-data notBreaching \
  --dimensions Name=TargetGroup,Value="$TG_SUFFIX" Name=LoadBalancer,Value="$LB_SUFFIX"; }
alarm fraud-review-unhealthy-targets UnHealthyHostCount Maximum 1
alarm fraud-review-target-5xx HTTPCode_Target_5XX_Count Sum 5
aws cloudwatch describe-alarms --alarm-name-prefix fraud-review \
  --query 'MetricAlarms[].{name:AlarmName,state:StateValue}' --output table
```

Request log query, excluding health checks:

```bash
cat > ~/requests-query.txt << 'EOF'
fields @timestamp, @message
| filter @message like /HTTP\/1.1"/ and @message not like /livez/
| parse @message /"(?<method>[A-Z]+) (?<path>\S+) HTTP\/1.1" (?<status>\d{3})/
| stats count() as requests by method, status
EOF
QID=$(aws logs start-query --log-group-name /ecs/fraud-review \
  --start-time $(date -d '3 hours ago' +%s) --end-time $(date +%s) \
  --query-string "$(cat ~/requests-query.txt)" --query queryId --output text)
sleep 8; aws logs get-query-results --query-id "$QID"
```

---

## 12. Tests and evidence

Set up redaction and an evidence folder once:

```bash
source ~/fraud-env.sh
cat > ~/redact.py << 'EOF'
import ipaddress, os, re, sys
text = sys.stdin.read()
for key in ("ACCOUNT_ID", "ALB_DNS", "DB_HOST"):
    if os.environ.get(key):
        text = text.replace(os.environ[key], f"<{key.lower().replace('_', '-')}>")
def ip(m):
    try:
        a = ipaddress.ip_address(m.group(0))
    except ValueError:
        return m.group(0)
    return "<public-ip>" if a.is_global else m.group(0)
sys.stdout.write(re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", ip, text))
EOF
mkdir -p ~/evidence-aws/config
cat >> ~/fraud-env.sh << 'EOF'
R() { python3 ~/redact.py; }
stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }
EOF
source ~/fraud-env.sh
```

`R` redacts whatever is piped into it and `stamp` prints the UTC time. Both are
restored by `source ~/fraud-env.sh` in any later session.

### 12.1 Security → `evidence/test-security.md`

**[CloudShell]** CloudShell is outside the VPC and not on the allowlist, which makes it
the attacker's position.

```bash
source ~/fraud-env.sh
{
echo "Run: $(stamp)"
echo "1. Load balancer from a non-allowlisted address (expect timeout, 000):"
curl -s -m 8 -o /dev/null -w '%{http_code}\n' "http://$ALB_DNS/livez" || true
echo "2. Database from outside the VPC (expect not reachable):"
timeout 8 bash -c "</dev/tcp/$DB_HOST/5432" 2>/dev/null && echo "REACHABLE - FAIL" || echo "not reachable - PASS"
echo "3. Task definition holds secret ARNs, not values:"
aws ecs describe-task-definition --task-definition fraud-review --query 'taskDefinition.containerDefinitions[0].secrets'
echo "4. Database encryption, public access and Multi-AZ:"
aws rds describe-db-instances --db-instance-identifier fraud-review-db \
  --query 'DBInstances[0].{encrypted:StorageEncrypted,public:PubliclyAccessible,multiAZ:MultiAZ}'
echo "5. Image scan findings:"
aws ecr describe-image-scan-findings --repository-name fraud-review --image-id imageTag="$IMAGE_TAG" \
  --query 'imageScanFindings.findingSeverityCounts'
} 2>&1 | R | tee ~/evidence-aws/security-cloudshell.txt

TASK_ENI=$(aws ecs describe-tasks --cluster fraud-review \
  --tasks $(aws ecs list-tasks --cluster fraud-review --service-name workspace --query 'taskArns[0]' --output text) \
  --query "tasks[0].attachments[0].details[?name=='networkInterfaceId'].value" --output text)
aws ec2 describe-network-interfaces --network-interface-ids "$TASK_ENI" \
  --query 'NetworkInterfaces[0].Association.PublicIp' --output text
```

**[Laptop]** An allowlisted client still cannot bypass the load balancer or spoof the
host. Use the task IP just printed; redact it before committing.

```powershell
$TASK_IP = "paste-the-task-public-ip"
& {
  "Run: $((Get-Date).ToUniversalTime().ToString('s'))Z"
  "6. Task directly, bypassing the load balancer (expect 000, timed out):"
  curl.exe -s -m 8 -o NUL -w "%{http_code}`n" "http://${TASK_IP}:8765/livez"
  "7. Spoofed Host header through the load balancer (expect 400):"
  curl.exe -s -o NUL -w "%{http_code}`n" -H "Host: evil.example" "http://$ALB/api/session"
  "8. Cross-origin write (expect 403):"
  curl.exe -s -o NUL -w "%{http_code}`n" -X POST -H "Origin: https://evil.example" -H "Content-Type: application/json" -d "{}" "http://$ALB/api/cases/x/reviews"
  "9. Write without the token (expect 403):"
  curl.exe -s -o NUL -w "%{http_code}`n" -X POST -H "Origin: http://$ALB" -H "Content-Type: application/json" -d "{}" "http://$ALB/api/cases/x/reviews"
} | Out-File -Encoding utf8 evidence\aws\security-laptop.txt
Get-Content evidence\aws\security-laptop.txt
```

The output contains status codes only, never the address being tested.

### 12.2 Resilience → `evidence/test-resilience.md`

Run the probe from an allowlisted laptop, then trigger the failure from CloudShell
about 30 seconds after the probe starts.

**Test A: stop a running task.** Expected: the service keeps answering from the other
task, and ECS starts a replacement.

```powershell
.\.venv\Scripts\python.exe scripts\probe_availability.py --base "http://$ALB" --paths /livez /health --seconds 300 --out evidence\aws\resilience-task-stop.csv
```

```bash
source ~/fraud-env.sh
echo "Stopped at $(stamp)"
aws ecs stop-task --cluster fraud-review --reason "resilience test" \
  --task $(aws ecs list-tasks --cluster fraud-review --service-name workspace --query 'taskArns[0]' --output text) \
  --query 'task.desiredStatus'
sleep 240
aws ecs describe-services --cluster fraud-review --services workspace \
  --query 'services[0].events[0:8].[createdAt,message]' --output text | R > ~/evidence-aws/resilience-task-stop-ecs-events.txt
```

**Test B: database failover.** Expected: `/livez` stays available; `/health` returns
errors for roughly one to two minutes and then recovers; no task is replaced; the
saved review is still there afterwards.

```powershell
.\.venv\Scripts\python.exe scripts\probe_availability.py --base "http://$ALB" --paths /livez /health --seconds 420 --out evidence\aws\resilience-db-failover.csv
```

```bash
source ~/fraud-env.sh
echo "Failover requested at $(stamp)"
aws rds reboot-db-instance --db-instance-identifier fraud-review-db --force-failover \
  --query 'DBInstance.DBInstanceStatus'
aws rds wait db-instance-available --db-instance-identifier fraud-review-db
aws rds describe-events --source-identifier fraud-review-db --source-type db-instance --duration 60 \
  --query 'Events[].[Date,Message]' --output text | R > ~/evidence-aws/resilience-db-failover-rds-events.txt
aws rds describe-db-instances --db-instance-identifier fraud-review-db \
  --query 'DBInstances[0].{primary:AvailabilityZone,standby:SecondaryAvailabilityZone}' | R >> ~/evidence-aws/resilience-db-failover-rds-events.txt
aws ecs describe-services --cluster fraud-review --services workspace \
  --query 'services[0].events[0:8].[createdAt,message]' --output text | R > ~/evidence-aws/resilience-db-failover-ecs-events.txt
```

The primary and standby availability zones should have swapped. Open the case in the
browser afterwards and confirm the review from Phase 10 is still in its history.

**Test C: scaling** (only if 9.2 ran). Expected: desired count rises above 2 within a
few minutes of sustained load, and falls back afterwards.

```powershell
.\.venv\Scripts\python.exe scripts\generate_load.py --url "http://$ALB/livez" --workers 8 --minutes 8
```

```bash
aws application-autoscaling describe-scaling-activities --service-namespace ecs \
  --resource-id service/fraud-review/workspace --max-items 5 \
  --query 'ScalingActivities[].[StartTime,StatusCode,Description]' --output text | R > ~/evidence-aws/scaling-activities.txt
```

### 12.3 Monitoring → `evidence/monitoring.md`

**[CloudShell]** Run after Test A so the alarm has something to show.

```bash
source ~/fraud-env.sh
aws cloudwatch describe-alarm-history --alarm-name fraud-review-unhealthy-targets \
  --history-item-type StateUpdate --max-items 10 --query 'AlarmHistoryItems[].[Timestamp,HistorySummary]' \
  --output text | R > ~/evidence-aws/alarm-history.txt
QID=$(aws logs start-query --log-group-name /ecs/fraud-review \
  --start-time $(date -d '3 hours ago' +%s) --end-time $(date +%s) \
  --query-string "$(cat ~/requests-query.txt)" --query queryId --output text)
sleep 8; aws logs get-query-results --query-id "$QID" | R > ~/evidence-aws/logs-insights-requests.json
```

### 12.4 Configuration export → `evidence/threat-control-map.md`

```bash
source ~/fraud-env.sh
C=~/evidence-aws/config
aws ecs describe-task-definition --task-definition fraud-review | R > $C/task-definition.json
aws ecs describe-services --cluster fraud-review --services workspace | R > $C/ecs-service.json
aws ec2 describe-security-groups --group-ids "$ALB_SG" "$TASK_SG" "$DB_SG" | R > $C/security-groups.json
aws elbv2 describe-load-balancers --load-balancer-arns "$ALB_ARN" | R > $C/load-balancer.json
aws elbv2 describe-target-groups --target-group-arns "$TG_ARN" | R > $C/target-group.json
aws rds describe-db-instances --db-instance-identifier fraud-review-db | R > $C/rds.json
aws ec2 describe-subnets --filters Name=vpc-id,Values="$VPC_ID" | R > $C/subnets.json
cd ~ && zip -qr evidence-aws.zip evidence-aws && ls -l evidence-aws.zip
```

Download `evidence-aws.zip` with **Actions → Download file** in CloudShell (path
`evidence-aws.zip`), unzip it, and move its contents into `evidence/aws/` in the
repository alongside the laptop files. Then check nothing unredacted remains:

```powershell
Select-String -Path evidence\aws\* -Pattern "\d{12}", "elb\.amazonaws\.com", "rds\.amazonaws\.com" -List
```

Review anything it prints. A 12-digit number is usually the account ID, and any
`elb` or `rds` hostname means a value slipped past redaction.

---

## 13. HTTPS and analyst sign-in (Cognito)

Do this after Phase 12 works over HTTP, and only if Phase 2 showed `cognito-idp` and
`acm` as OK. It adds encryption in transit and makes every analyst sign in before
reaching the service. Without a domain name the certificate is self-signed, so
browsers show a warning that each user accepts once.

**[CloudShell]**

```bash
source ~/fraud-env.sh
openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=${ALB_DNS}" \
  -addext "subjectAltName=DNS:${ALB_DNS}" -keyout "$HOME/alb.key" -out "$HOME/alb.crt" 2>/dev/null
save CERT_ARN "$(aws acm import-certificate --certificate "fileb://$HOME/alb.crt" \
  --private-key "fileb://$HOME/alb.key" --query CertificateArn --output text)"
rm -f "$HOME/alb.key"

save POOL_ID "$(aws cognito-idp create-user-pool --pool-name fraud-review-analysts \
  --admin-create-user-config AllowAdminCreateUserOnly=true --query UserPool.Id --output text)"
save POOL_ARN "$(aws cognito-idp describe-user-pool --user-pool-id "$POOL_ID" --query UserPool.Arn --output text)"
save POOL_DOMAIN "fraud-review-${ACCOUNT_ID}"
aws cognito-idp create-user-pool-domain --domain "$POOL_DOMAIN" --user-pool-id "$POOL_ID"
save CLIENT_ID "$(aws cognito-idp create-user-pool-client --user-pool-id "$POOL_ID" --client-name alb \
  --generate-secret --allowed-o-auth-flows code --allowed-o-auth-scopes openid email \
  --allowed-o-auth-flows-user-pool-client --supported-identity-providers COGNITO \
  --callback-urls "https://${ALB_DNS}/oauth2/idpresponse" --query UserPoolClient.ClientId --output text)"

for member in mowli derrick daryl russell jinghong; do
  pw="Tmp-$(openssl rand -hex 6)A1!"
  aws cognito-idp admin-create-user --user-pool-id "$POOL_ID" --username "$member" \
    --temporary-password "$pw" --message-action SUPPRESS >/dev/null && echo "$member  $pw"
done

for cidr in $TEAM_CIDRS; do
  aws ec2 authorize-security-group-ingress --group-id "$ALB_SG" --protocol tcp --port 443 --cidr "$cidr"
done

aws elbv2 create-listener --load-balancer-arn "$ALB_ARN" --protocol HTTPS --port 443 \
  --certificates CertificateArn="$CERT_ARN" --ssl-policy ELBSecurityPolicy-TLS13-1-2-2021-06 \
  --default-actions "[{\"Type\":\"authenticate-cognito\",\"Order\":1,\"AuthenticateCognitoConfig\":{\"UserPoolArn\":\"${POOL_ARN}\",\"UserPoolClientId\":\"${CLIENT_ID}\",\"UserPoolDomain\":\"${POOL_DOMAIN}\"}},{\"Type\":\"forward\",\"Order\":2,\"TargetGroupArn\":\"${TG_ARN}\"}]"

HTTP_LISTENER=$(aws elbv2 describe-listeners --load-balancer-arn "$ALB_ARN" \
  --query 'Listeners[?Port==`80`].ListenerArn' --output text)
aws elbv2 modify-listener --listener-arn "$HTTP_LISTENER" \
  --default-actions 'Type=redirect,RedirectConfig={Protocol=HTTPS,Port=443,StatusCode=HTTP_301}'
```

Send each member their temporary password privately; they set their own on first
sign-in. Then allow the HTTPS origin and roll the service:

```bash
sed -i "s#\"http://${ALB_DNS}\"#\"https://${ALB_DNS}\"#" ~/taskdef.json
aws ecs register-task-definition --cli-input-json file://$HOME/taskdef.json --query 'taskDefinition.revision'
aws ecs update-service --cluster fraud-review --service workspace --task-definition fraud-review \
  --query 'service.taskDefinition'
aws ecs wait services-stable --cluster fraud-review --services workspace
```

Load balancer health checks go straight to the tasks and are not affected by sign-in.
The review history still records the demo actor until the application reads the
signed-in identity the load balancer forwards; that is a separate small code change.

---

## 14. Pause between sessions

Stopping tasks and the database between work sessions keeps the Learner Lab budget
intact. The load balancer keeps a small hourly charge.

**Pause [CloudShell]**

```bash
source ~/fraud-env.sh
aws application-autoscaling register-scalable-target --service-namespace ecs \
  --scalable-dimension ecs:service:DesiredCount --resource-id service/fraud-review/workspace \
  --min-capacity 0 --max-capacity 4 2>/dev/null
aws ecs update-service --cluster fraud-review --service workspace --desired-count 0 --query 'service.desiredCount'
aws rds stop-db-instance --db-instance-identifier fraud-review-db --query 'DBInstance.DBInstanceStatus'
```

**Resume [CloudShell]**

```bash
source ~/fraud-env.sh
aws rds start-db-instance --db-instance-identifier fraud-review-db --query 'DBInstance.DBInstanceStatus'
aws rds wait db-instance-available --db-instance-identifier fraud-review-db
aws application-autoscaling register-scalable-target --service-namespace ecs \
  --scalable-dimension ecs:service:DesiredCount --resource-id service/fraud-review/workspace \
  --min-capacity 2 --max-capacity 4 2>/dev/null
aws ecs update-service --cluster fraud-review --service workspace --desired-count 2 --query 'service.desiredCount'
aws ecs wait services-stable --cluster fraud-review --services workspace
```

RDS restarts a stopped database automatically after seven days.

| Item | Approximate cost while running |
| --- | --- |
| 2 Fargate tasks (0.5 vCPU, 1 GB) | USD 1.20 / day |
| Application Load Balancer | USD 0.60 / day, also while paused |
| RDS db.t3.micro Multi-AZ, 20 GB | USD 1.00 / day |
| Public IPv4 addresses | USD 0.50 / day |
| Secrets, logs, ECR storage | under USD 0.10 / day |

Figures are estimates for `us-east-1`; check current AWS pricing for the report.

---

## 15. Teardown

Only after every piece of evidence in Phase 12 is downloaded, redacted and committed.
The brief accepts decommissioned resources when dated evidence exists.

**[CloudShell]**

```bash
source ~/fraud-env.sh
aws ecs update-service --cluster fraud-review --service workspace --desired-count 0 >/dev/null
aws ecs delete-service --cluster fraud-review --service workspace --force >/dev/null
aws ecs wait services-inactive --cluster fraud-review --services workspace
for td in $(aws ecs list-task-definitions --family-prefix fraud-review --query 'taskDefinitionArns' --output text); do
  aws ecs deregister-task-definition --task-definition "$td" >/dev/null; done
aws ecs delete-cluster --cluster fraud-review >/dev/null

for l in $(aws elbv2 describe-listeners --load-balancer-arn "$ALB_ARN" --query 'Listeners[].ListenerArn' --output text); do
  aws elbv2 delete-listener --listener-arn "$l"; done
aws elbv2 delete-load-balancer --load-balancer-arn "$ALB_ARN"
aws elbv2 wait load-balancers-deleted --load-balancer-arns "$ALB_ARN"
aws elbv2 delete-target-group --target-group-arn "$TG_ARN"

aws rds delete-db-instance --db-instance-identifier fraud-review-db --skip-final-snapshot --delete-automated-backups >/dev/null
aws rds wait db-instance-deleted --db-instance-identifier fraud-review-db
aws rds delete-db-subnet-group --db-subnet-group-name fraud-review-db-subnets

aws secretsmanager delete-secret --secret-id "$DB_URL_SECRET_ARN" --force-delete-without-recovery >/dev/null
aws secretsmanager delete-secret --secret-id "$TOKEN_SECRET_ARN" --force-delete-without-recovery >/dev/null
aws ecr delete-repository --repository-name fraud-review --force >/dev/null
aws logs delete-log-group --log-group-name /ecs/fraud-review
aws cloudwatch delete-alarms --alarm-names fraud-review-unhealthy-targets fraud-review-target-5xx
[ -n "$POOL_ID" ] && aws cognito-idp delete-user-pool-domain --domain "$POOL_DOMAIN" --user-pool-id "$POOL_ID" \
  && aws cognito-idp delete-user-pool --user-pool-id "$POOL_ID"
[ -n "$CERT_ARN" ] && aws acm delete-certificate --certificate-arn "$CERT_ARN"

sleep 60   # network interfaces release after the load balancer and tasks are gone
for g in "$DB_SG" "$TASK_SG" "$ALB_SG"; do aws ec2 delete-security-group --group-id "$g"; done
aws ec2 detach-internet-gateway --internet-gateway-id "$IGW_ID" --vpc-id "$VPC_ID"
aws ec2 delete-internet-gateway --internet-gateway-id "$IGW_ID"
for s in "$PUB1" "$PUB2" "$PRIV1" "$PRIV2"; do aws ec2 delete-subnet --subnet-id "$s"; done
aws ec2 delete-route-table --route-table-id "$PUBLIC_RT"
aws ec2 delete-vpc --vpc-id "$VPC_ID"
```

If a security group refuses to delete because of a dependent object, wait another
minute and run that line again.

---

## Troubleshooting

Task logs: **CloudWatch → Log groups → /ecs/fraud-review**, or ECS → cluster →
service → Tasks → a stopped task → **Stopped reason**.

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| `CannotPullContainerError` | No route to ECR, or wrong image tag | Check `assignPublicIp=ENABLED`, the public route table, and `IMAGE_URI` |
| `ResourceInitializationError` mentioning secrets | Task cannot read Secrets Manager | Confirm `LAB_ROLE_ARN` and the secret ARNs in `~/taskdef.json` |
| `exec format error` | Image built for ARM | Rebuild with `--platform linux/amd64` |
| Permission error writing to `/tmp` | Volume permissions on Fargate | Set `"readonlyRootFilesystem": false`, re-register, record as a limitation |
| Log shows database connection refused or timeout | Security group or URL | Check `DB_SG` allows the task group; check the secret no longer contains `__DB_HOST__` |
| `Case/model/evidence changed` at startup | Database holds reviews from a different image or model | Intended protection. Use a fresh database, or drop the review tables |
| Targets unhealthy, tasks running | Task group does not admit the load balancer | Re-run the 8765 rule in 4.2 |
| Browser shows `Host not allowed` | `ALLOWED_HOSTS` does not match | It must be exactly the ALB DNS name |
| Save fails with 403 | Write token not shared, or scheme mismatch | Check both secrets are in the task definition; `ALLOWED_ORIGINS` scheme must match http or https |
| Page will not load for one member | Their IP changed | Add their new address with 4.3 |
| `docker login` fails in Windows PowerShell | Known issue with 5.1 | Use PowerShell 7 (`pwsh`) or Git Bash |
| Laptop AWS commands fail with expired token | Learner Lab session ended | Copy fresh credentials from AWS Details |
| Auto scaling `AccessDenied` | Learner Lab blocks the service-linked role | Skip 9.2; record as a platform constraint |

---

## Report justification pointers

| Decision | Chosen because | Rejected alternative |
| --- | --- | --- |
| Fargate | No OS to patch; image is the deployable unit; scales per task | EC2 Auto Scaling Group (host patching, idle cost); Lambda (package size, cold start loading the model) |
| Two tasks, two AZs | One task or one AZ can fail without an outage | Single task (no redundancy) |
| RDS PostgreSQL Multi-AZ | Shared state for several tasks; automatic failover | SQLite (single file, single task); DynamoDB (queue ordering and audit history need relational queries) |
| `/livez` for load balancer checks | A database failover does not remove every task at once | Deep health check (cascading replacement) |
| Secrets Manager | Values injected at start, never in image, repo or task definition | Plain environment variables |
| Chained security groups | Only the load balancer reaches tasks; only tasks reach the database | Open task or database ports |
| Public subnets for tasks | Learner Lab restricts NAT gateways | Private subnets with NAT (preferred where available) |
| Image tagged with commit hash | Running service traces to exact code | `latest` tag |
| Scan on push | Known vulnerabilities reported for every image | No image scanning |
