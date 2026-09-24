# AWS Free Plan setup guide for the fraud review platform

This guide is for **your personal AWS account showing Free plan**. It keeps the original architecture you requested: two ECS Fargate tasks, an Application Load Balancer and a Multi-AZ PostgreSQL database. You create your own IAM execution role. No Learner Lab account, pre-created role or classroom budget is required.

All terminal commands below run in **PowerShell 7 on Windows**, with no Bash commands or command comments. Console labels can vary slightly; use the named service, resource and setting when the layout differs. This document is a guide; no AWS resources have been created by editing it.

**Before creating billable resources:** the checkout inspected on 24 September 2026 does not contain `Dockerfile.workspace` or the `scripts` directory referenced by the supplied runbook. Obtain the deployment-readiness version of the application before building or deploying it. Account preparation and reading this guide can be done first.

## 0. Check your Free plan and understand costs

### 0.1 Check the actual credits and expiry date

1. Sign in at [AWS Console](https://console.aws.amazon.com/).
2. Search for **Billing and Cost Management** in the top search bar and open it.
3. On the billing home page, find the account-plan/Free Tier information. Confirm it says **Free plan**.
4. Record the displayed plan expiry date and remaining credits in private notes.
5. Open **Credits** in the billing navigation and check each credit's remaining amount, expiry and applicable services.
6. Open **Free Tier** and review the offers shown for your account.

Your Free plan uses AWS promotional credits. Eligible service usage consumes those credits; it does not make this architecture permanently free. AWS says the Free plan ends after six months or when credits run out, whichever happens first. A Paid plan can charge for usage beyond applicable credits. Use the actual balance shown in your account, not an assumed USD 100 balance. [AWS account plans](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html).

The older RDS offer of 750 Single-AZ instance-hours is a different program. It does not establish that this Multi-AZ setup is free. [RDS Free Tier and pricing](https://aws.amazon.com/rds/pricing/).

### 0.2 Check that the required configuration is available

The Free plan exposes selected services and features. This guide does not assume that every configuration offered in a Paid account is available in yours. In particular, inspect the RDS **Multi-AZ DB instance** option when you reach section 5. If AWS displays **Upgrade plan** or disables a required option, stop at that point. Keeping the exact architecture may require a deliberate Paid plan upgrade; this guide does not ask you to upgrade automatically. [AWS plan restrictions](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html).

Do not create an AWS Organization or set up Control Tower as part of this tutorial: those actions can automatically change a Free plan to Paid. The IAM setup below works within your existing account. [AWS Free Tier FAQ](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-FAQ.html).

### 0.3 Estimate the cost of the original architecture

The example below uses **US East (N. Virginia), `us-east-1`**, Linux/X86 Fargate, and 730 running hours per month. These are gross usage estimates before credits, offers and taxes, checked against AWS pricing pages on 24 September 2026.

| Component | Calculation | Example monthly usage cost |
| --- | --- | --- |
| Two Fargate tasks, each 0.5 vCPU and 1 GB | `2 × 730 × (0.5 × 0.0404784 + 1 × 0.004446)` | About USD 36.04 |
| One ALB, base hourly charge | `730 × 0.0225` | About USD 16.43, plus traffic-based LCUs |
| Four public IPv4 addresses: two task addresses and a baseline of two ALB addresses | `4 × 730 × 0.005` | About USD 14.60; more addresses increase this |
| RDS PostgreSQL Multi-AZ `db.t3.micro`, 20 GiB gp3 | Multi-AZ compute and storage rates | Add the current calculator quote |
| Logs, Container Insights, alarms, secrets, ECR and data transfer | Depends on retained data and usage | Additional |

The first three rows alone total about **USD 67.07/month**, before the database and other services. This is a subtotal, not the full deployment price. More tasks during scaling or rolling deployments add compute and IP usage. Rate sources: [Fargate](https://aws.amazon.com/fargate/pricing/), [ALB](https://aws.amazon.com/elasticloadbalancing/pricing/), [public IPv4](https://aws.amazon.com/vpc/pricing/).

To obtain your full estimate:

1. Open the [AWS Pricing Calculator](https://calculator.aws/) and choose **Create estimate**.
2. Add **Amazon RDS for PostgreSQL**. Select **US East (N. Virginia)**, **On-Demand**, `db.t3.micro`, a **Multi-AZ DB instance** deployment, 730 hours, and 20 GiB gp3. Ensure the estimate includes standby storage and compute through the Multi-AZ selection; do not select a three-instance cluster.
3. Add **AWS Fargate**, Linux/X86, two concurrent tasks with 0.5 vCPU and 1 GB each. Express the task count and duration so they represent two tasks running for the month, rather than two short tasks.
4. Add one **Application Load Balancer**, and enter your expected traffic. Include public IPv4 costs once, either in the relevant estimate or separately.
5. Add Secrets Manager, ECR and CloudWatch estimates. Container Insights can add monitoring charges beyond basic ECS metrics.
6. Save the estimate. Compare its total with your remaining credits and intended running time. Do not assume a resource is free because its creation screen does not show a price.

### 0.4 Add a cost alert

1. In **Billing and Cost Management**, choose **Budgets → Create budget**.
2. Select **Customize (advanced)** and **Cost budget**, then **Next**.
3. Name it `fraud-review-monthly`.
4. Choose **Monthly**, **Recurring**, **Fixed**, and enter a monitoring threshold you are comfortable with, such as **USD 10**. This is an alert threshold, not the estimated cost of the full architecture.
5. Keep the scope at **All AWS services** so unexpected resources are counted.
6. Expand the cost options and exclude **Credits** and **Refunds** if you want to track service consumption before those offsets. Otherwise a zero net bill can conceal credit consumption.
7. Add an **Actual** alert at **50%** and another at **100%**. Enter your email address for both.
8. Review and choose **Create budget**. Check that it appears in the budget list.
9. Continue checking the **Credits** page during testing; budget data and alerts are delayed and do not stop resources automatically.

AWS documents the budget fields in [Creating a cost budget](https://docs.aws.amazon.com/cost-management/latest/userguide/create-cost-budget.html). If the page is unavailable to your IAM identity, complete billing setup as the account owner or enable IAM billing access; an IAM allow policy alone may not enable billing-console access.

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

Create every resource in your personal account. Other team members use the application from their own computers; they do not need your AWS credentials.

Create resources in this order:

1. Personal account, IAM sign-in and application prerequisites.
2. VPC, subnets and security groups.
3. PostgreSQL and application secrets.
4. ECR repository and container image.
5. Target group and load balancer.
6. CloudWatch logs, ECS task definition and service.
7. Scaling, verification and evidence.
8. Optional HTTPS and sign-in.

For a concrete walkthrough, every example uses **US East (N. Virginia), `us-east-1`**. Select it in the console's top-right Region menu before creating resources. Singapore (`ap-southeast-1`) is also a possible project choice, but requires recalculating costs and changing every Region reference consistently. IAM and Billing are global; their console pages may not have a Region selector.

## 2. Prepare your personal account and laptop

### 2.1 Protect the account owner and create a deployment identity

If you already have a non-root administrator identity, use it and skip creating another. Otherwise, for this standalone personal account:

1. Sign in as the account owner for this one-time setup. Open the account menu in the top-right corner and select **Security credentials**.
2. Under **Multi-factor authentication (MFA)**, select **Assign MFA device** and complete the passkey/security-key or authenticator setup. Do not create root access keys.
3. Search for **IAM**, then open **Users → Create user**.
4. Enter `fraud-deployer`. Select **Provide user access to the AWS Management Console**. If prompted, choose **I want to create an IAM user** for this standalone setup.
5. Set a console password and require changing it at first sign-in. Choose **Next**.
6. Choose **Add user to group → Create group**, name it `fraud-deployment-admins`, and attach the AWS-managed **AdministratorAccess** policy. Create the group, select it and create the user.
7. Save the provided IAM sign-in URL privately. Sign out of the root session and sign in as `fraud-deployer` using that URL. Change its password if prompted.
8. Open **IAM → Users → fraud-deployer → Security credentials → Assign MFA device**, and configure MFA for this user too.

`AdministratorAccess` is broad account administration access, used here to make initial provisioning explicit in your own account. Do not give it to the application or testers. Remove this project's provisioning access when it is no longer needed. The container receives only the narrowly scoped execution role created in section 6.3. [AWS IAM user creation](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_users_create.html).

### 2.2 Install tools and authenticate PowerShell

1. Install [PowerShell 7 for Windows](https://learn.microsoft.com/powershell/scripting/install/installing-powershell-on-windows).
2. Install or update [AWS CLI v2](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html). The browser-login command below requires version **2.32.0 or newer**.
3. Install [Docker Desktop for Windows](https://docs.docker.com/desktop/setup/install/windows-install/), start it, and use Linux containers. Complete its WSL 2 setup if prompted.
4. Open **PowerShell 7**, rather than Windows PowerShell 5.1. Check the tools:

```powershell
$PSVersionTable.PSVersion
aws --version
docker version
```

5. Create a dedicated CLI profile using browser sign-in:

```powershell
aws configure set region us-east-1 --profile fraud-personal
aws configure set output json --profile fraud-personal
aws login --profile fraud-personal
```

6. In the browser, select your personal account's `fraud-deployer` session, approve the local-development sign-in, and return to PowerShell. Do not select a root session. If login permission is denied for a non-admin identity, its administrator needs to grant `SignInLocalDevelopmentAccess` as well as deployment permissions.

This uses temporary credentials, with no access key copied into the project. Re-run `aws login --profile fraud-personal` when the session expires. [AWS browser login for CLI](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sign-in.html).

7. Run this at the start of each new PowerShell window:

```powershell
$env:AWS_PROFILE = "fraud-personal"
$env:AWS_REGION = "us-east-1"
$env:AWS_DEFAULT_REGION = $env:AWS_REGION
$env:AWS_PAGER = ""
aws sts get-caller-identity
```

8. Confirm that `Account` matches your console account and the identity ARN names your deployer, not `root`. If another identity appears, inspect `aws configure list --profile fraud-personal` for credentials overriding the profile. Keep identity output private.

### 2.3 Check the application version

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

### 2.4 Check the Fargate quota

1. Search for **Service Quotas** and confirm Region `us-east-1`.
2. Open **AWS services**, search for **AWS Fargate**, then open **Fargate On-Demand vCPU resource count**.
3. Check the applied quota and any existing usage. Two tasks need 1 vCPU total. A rolling deployment can briefly double the task count: allow 2 vCPUs for the baseline deployment, and 4 vCPUs to accommodate replacement tasks when the service has scaled to four.
4. If the available quota is insufficient, request an increase if the account allows it and wait for approval before relying on that capacity. A quota restriction is separate from a task's CPU setting.

Quotas are regional and account-specific. [AWS ECS and Fargate quotas](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/service-quotas.html).

**Checkpoint:** personal account confirmed, MFA configured, browser CLI sign-in working, required application files present, tests passing and team IP addresses collected.

## 3. Create the VPC and subnets

### 3.1 Create the network

1. Search for **VPC** in the AWS Console and open it.
2. Confirm the Region is **US East (N. Virginia)**.
3. Choose **Your VPCs → Create VPC**.
4. Under **Resources to create**, choose **VPC and more**.
5. Enable Name tag auto-generation and enter `fraud-review`.
6. Enter these values:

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

7. Expand **Customize AZs**. Choose `us-east-1a` and `us-east-1b` if available; otherwise use two available AZs and record their names.
8. Expand **Customize subnets CIDR blocks** and enter these values:

| Subnet name | CIDR | Availability Zone | Purpose |
| --- | --- | --- | --- |
| `fraud-public-a` | `10.0.1.0/24` | First selected AZ | ALB and tasks |
| `fraud-public-b` | `10.0.2.0/24` | Second selected AZ | ALB and tasks |
| `fraud-private-a` | `10.0.11.0/24` | First selected AZ | Database |
| `fraud-private-b` | `10.0.12.0/24` | Second selected AZ | Database |

9. Double-check **NAT gateways = None** and **VPC endpoints = None**. These choices avoid adding resources this design does not need.
10. Choose **Create VPC**, wait for completion, then choose **View VPC**. Copy its `vpc-...` ID into your private worksheet.
11. Open **Subnets**, filter by that VPC ID and rename the four subnets to match the table using each Name tag's edit control. Use the CIDR block to identify each subnet. Copy their `subnet-...` IDs.

### 3.2 Verify the routes

1. Select `fraud-public-a` in **Subnets** and open its **Route table** tab.
2. Confirm a `10.0.0.0/16 → local` route and a `0.0.0.0/0 → igw-...` route.
3. Repeat for `fraud-public-b`.
4. Select each private subnet and check its route table. It should have local VPC routing with no `0.0.0.0/0` route.
5. In **Your VPCs**, select the VPC and check **Actions → Edit VPC settings**. Both **DNS resolution** and **DNS hostnames** should be enabled.

The VPC wizard creates the internet gateway and route-table associations for you. Do not add an internet route to the private database subnets. [AWS VPC creation workflow](https://docs.aws.amazon.com/vpc/latest/userguide/create-vpc.html).

**Checkpoint:** four subnets across two AZs, an attached internet gateway, and the correct route-table associations.

## 4. Create three security groups

### 4.1 Load-balancer security group

1. Search for **EC2** and open **Network & Security → Security Groups**.
2. Choose **Create security group**.
3. Enter name `fraud-alb-sg`, description `HTTP from project team only`, and select the fraud-review VPC by its saved ID.
4. Under **Inbound rules**, choose **Add rule**.
5. Choose **HTTP**. Protocol TCP and port 80 should appear automatically.
6. For **Source**, choose **My IP** to add your current address as `/32`.
7. Add another HTTP rule for each teammate, using **Custom** source and their actual public IPv4 address followed by `/32`.
8. Leave the default outbound allow-all rule, add tag `Project = fraud-review`, and choose **Create security group**. Save its `sg-...` ID.

### 4.2 Application security group

1. Choose **Create security group** again.
2. Name it `fraud-task-sg`, description `Application traffic from ALB only`, in the same VPC.
3. Add an inbound **Custom TCP** rule, port **8765**.
4. Set **Source → Custom**, type the saved `fraud-alb-sg` ID and select the matching group from the dropdown.
5. Keep default outbound access, add the same project tag, create the group and save its ID.

### 4.3 Database security group

1. Create another group named `fraud-db-sg`, description `PostgreSQL from ECS tasks only`, in the same VPC.
2. Add an inbound **PostgreSQL** rule, TCP port **5432**.
3. Set **Source → Custom** to the saved `fraud-task-sg` ID, selecting the group from the dropdown.
4. Keep default outbound access, add the project tag, create the group and save its ID.

Your final inbound rules should be:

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

1. Search for **RDS** and open the service. It may appear as **Aurora and RDS**.
2. In the left navigation, choose **Subnet groups → Create DB subnet group**.
3. Enter name `fraud-review-db-subnets` and description `Private subnets for the review database`.
4. Select your fraud-review VPC ID.
5. Under **Add subnets**, select the two AZs used in section 3.
6. Select only the subnet IDs for `10.0.11.0/24` and `10.0.12.0/24`.
7. Choose **Create** and check that the group's details list those two private subnets.

### Create the database instance

1. Open **Databases → Create database**.
2. Choose **Standard create**, then engine **PostgreSQL**. Do not select Aurora.
3. Under engine version, choose a currently supported version compatible with your application, such as a current PostgreSQL 16 minor version if available. Avoid an engine already in paid Extended Support.
4. Choose the **Production** template so the Multi-AZ options are shown. This is a settings preset, not an instruction to upgrade your account plan. Explicitly change the size and options below; production defaults can be expensive.
5. Under **Availability and durability**, choose **Multi-AZ DB instance deployment (2 instances)**: one primary and one standby. If this exact option is blocked by the Free plan, do not substitute a Single-AZ deployment and claim it has failover.
6. Fill out the remaining sections with these values:

| Setting | Value |
| --- | --- |
| Engine | PostgreSQL |
| Engine version | A supported version compatible with the application |
| Template | Production, then explicitly check the settings below |
| Availability | Multi-AZ DB instance with one standby |
| Identifier | `fraud-review-db` |
| Master username | `reviewadmin` |
| Credentials management | Self managed for this runbook |
| Instance class | Burstable classes → `db.t3.micro` |
| Storage | General Purpose SSD `gp3`, 20 GiB |
| Storage autoscaling | Disabled for a predictable allocation |
| VPC | Fraud-review VPC |
| DB subnet group | `fraud-review-db-subnets` |
| Public access | No |
| Existing security group | Only `fraud-db-sg` |
| Database port | 5432 |
| Initial database name | `reviews` |
| Encryption | Enabled, using the default RDS key |
| Backup retention | 1 day |
| Database authentication | Password authentication |
| Enhanced Monitoring | Disabled for the initial setup |
| Database Insights | Standard, if available; do not select Advanced |
| Deletion protection | Enabled; disable deliberately during teardown |

7. Under **Connectivity**, select **Don't connect to an EC2 compute resource**, choose the VPC and subnet group above, set **Public access → No**, and choose **Existing VPC security groups**. Remove the default group and select only `fraud-db-sg`.
8. Do not enable **RDS Proxy**. Keep database port **5432** and password authentication.
9. Expand **Additional configuration**. Enter `reviews` in **Initial database name**; the DB instance identifier alone does not create a database called `reviews`.
10. Set backup retention to one day, enable storage encryption with `aws/rds`, and review the monitoring and deletion-protection settings in the table.
11. Add tag `Project = fraud-review` if the form offers it.

Choose the **Multi-AZ DB instance** deployment, not the three-instance Multi-AZ DB cluster product. If `db.t3.micro` is absent, check the **Burstable classes** filter and selected deployment type. AWS lists `db.t3.micro` and `db.t4g.micro` as Free plan RDS options, but this does not guarantee every deployment combination is offered. Investigate the actual console restriction instead of accepting a much larger default. [AWS Free plan database options](https://aws.amazon.com/free/database/).

Use a password manager to generate a random 32-character hexadecimal database password and retain it for the next step. Hexadecimal avoids URL-escaping problems. Do not reuse the write token as this password.

12. Enter and confirm the generated database password under self-managed credentials. Review the complete form: PostgreSQL, two-instance Multi-AZ, micro class, 20 GiB, private access, correct security group and initial database name.
13. Review the estimated cost and any plan-upgrade notice. Choose **Create database** only with the intended settings.
14. Wait for **Available** in the database list. This can take tens of minutes. You can work on ECR and the container while it provisions.

Once the status is **Available**, copy the **Endpoint** from **Connectivity & security**. The endpoint is a hostname, without `https://` or a port.

**Checkpoint:** database is available, Multi-AZ is enabled, public access is disabled, encryption is enabled, and `reviews` was supplied as the initial database name.

## 6. Store the two application secrets

### 6.1 Store the database connection URL

1. Search for **Secrets Manager** and confirm Region `us-east-1`.
2. Choose **Store a new secret → Other type of secret**.
3. In **Key/value pairs**, switch the editor to **Plaintext**.
4. Delete the example JSON completely. Paste the database URL shown in the table below, with your actual password and endpoint.
5. Select the encryption key **aws/secretsmanager**, then **Next**.
6. Enter secret name `fraud-review/database-url`, add tag `Project = fraud-review`, then **Next**.
7. Leave automatic rotation off, choose **Next**, review and choose **Store**.
8. Open the newly created secret and copy its complete **Secret ARN** into the private worksheet. It ends in a generated suffix; include that suffix.

### 6.2 Store the shared write token

Repeat the same workflow with name `fraud-review/write-token` and a separate random 64-character hexadecimal token as the raw plaintext. Save its full ARN too. The exact values should be:

| Secret name | Plaintext value |
| --- | --- |
| `fraud-review/database-url` | `postgresql://reviewadmin:YOUR_DB_PASSWORD@YOUR_RDS_ENDPOINT:5432/reviews?sslmode=require` |
| `fraud-review/write-token` | A separate random 64-character hexadecimal token |

Replace both URL placeholders with the actual database password and endpoint. Keep automatic rotation disabled for this initial setup. Copy each secret's complete ARN into your private deployment worksheet.

### 6.3 Create the ECS task execution role

1. Open **IAM → Roles → Create role**.
2. Choose **Trusted entity type → AWS service**.
3. For service/use case choose **Elastic Container Service**, then **Elastic Container Service Task**. The task use case is essential.
4. Choose **Next**, search for `AmazonECSTaskExecutionRolePolicy`, select that AWS-managed policy, then **Next**.
5. Name the role `fraud-review-execution-role`, add a description such as `Pull project image, read startup secrets and write container logs`, and choose **Create role**.
6. Open the role. Under **Trust relationships**, confirm the trusted service is `ecs-tasks.amazonaws.com` and the action is `sts:AssumeRole`.
7. Under **Permissions**, choose **Add permissions → Create inline policy → JSON**.
8. Replace the editor with this policy, replacing both placeholders with the full secret ARNs from sections 6.1 and 6.2:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ReadProjectStartupSecrets",
      "Effect": "Allow",
      "Action": "secretsmanager:GetSecretValue",
      "Resource": [
        "REPLACE_WITH_DATABASE_URL_SECRET_ARN",
        "REPLACE_WITH_WRITE_TOKEN_SECRET_ARN"
      ]
    }
  ]
}
```

9. Choose **Next**, name the policy `fraud-review-read-secrets`, then choose **Create policy**.
10. Return to the role summary and copy its ARN. Its format is `arn:aws:iam::YOUR_ACCOUNT_ID:role/fraud-review-execution-role`.

The managed execution policy covers normal ECR pulls and logging; the inline policy adds access to only your two startup secrets. A customer-managed KMS key would also require decrypt permission, which this default-key setup avoids. [AWS execution-role setup](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/task_execution_IAM_role.html).

The task definition below deliberately omits `taskRoleArn`: this application setup does not require its code to call AWS APIs. ECS uses the **execution role** to inject secrets. Do not attach `AdministratorAccess` to that role or reuse your deployment identity for containers.

**Checkpoint:** both secrets contain raw strings and the database URL contains no placeholders. Never include their values in evidence screenshots.

## 7. Build and upload the container

### Create the ECR repository

1. Search for **Elastic Container Registry** and open **Private registry → Repositories**.
2. Choose **Create repository**, visibility **Private**, name `fraud-review`.
3. Use **Immutable** image tags so an existing commit tag cannot silently point at another image. A changed application should be committed and built with a new tag.
4. Choose **AES-256** encryption and create the repository.
5. Open **Private registry → Settings → Scanning** or **Scanning configuration**, depending on the console layout.
6. Choose **Basic scanning**, configure **Scan on push** for repository filter `fraud-review`, and save. Do not change scanning for unrelated repositories in an existing account.
7. Open the repository and copy its URI to your private worksheet. Do not include an image tag yet.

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

1. Enter the table's settings on **Specify group details**. Expand **Advanced health check settings** for the thresholds, interval, timeout and success codes.
2. Choose **Next** to reach **Register targets**.
3. Leave the target list empty and choose **Create target group**. ECS will register the task IP addresses.
4. Select `fraud-review-tg`, open **Attributes → Edit**, set **Deregistration delay** to **30 seconds**, and save.
5. Copy the target group's ARN from its details to the private worksheet.

Use `/livez` for ALB checks. The runbook expects it to check the process without querying PostgreSQL. `/health` checks deeper dependencies and is used separately to verify database availability.

### Application Load Balancer

1. Open **EC2 → Load Balancing → Load Balancers → Create load balancer**.
2. Under **Application Load Balancer**, choose **Create**.
3. Enter name `fraud-review-alb`, scheme **Internet-facing**, and IP address type **IPv4**.
4. Under **Network mapping**, select your VPC, check both chosen AZs and select `fraud-public-a` and `fraud-public-b` in their respective subnet dropdowns.
5. Under **Security groups**, remove the default group and select only `fraud-alb-sg`.
6. Under **Listeners and routing**, use protocol **HTTP**, port **80**, and default action **Forward to target group → fraud-review-tg**.
7. Leave optional WAF, Global Accelerator and capacity reservations disabled for this setup. Add tag `Project = fraud-review` and review the configuration.
8. Choose **Create load balancer**, then **View load balancer**.
9. Open **Attributes → Edit**, enable **Drop invalid header fields**, and save.
10. Wait for state **Active**. From **Details**, copy **DNS name** and **Load balancer ARN** into the worksheet. The DNS name must not include a protocol prefix.

HTTP follows the supplied runbook's initial demonstration stage. IP allowlisting does not encrypt traffic or identify individual analysts. Use synthetic demo data; complete the HTTPS section before using sensitive data.

**Checkpoint:** ALB is active with the correct listener and target group. Having zero registered targets is expected until the ECS service starts.

## 9. Create logs and the ECS task definition

### Log group and cluster

1. Search for **CloudWatch**, open **Logs → Log groups**, and choose **Create log group**.
2. Enter `/ecs/fraud-review`, select the **Standard** log class, and create it. Leave custom KMS encryption unset for this setup.
3. Select the new group, choose **Actions → Edit retention setting**, set **14 days**, and save. If the creation form already offered retention, verify it there instead.
4. Search for **Elastic Container Service**, open **Clusters → Create cluster**.
5. Enter cluster name `fraud-review`.
6. Under infrastructure, select **AWS Fargate (serverless)** if a selection is shown. Do not select EC2 instances or Managed Instances.
7. Expand monitoring and enable **Container Insights** to match the runbook. Prefer the ordinary enabled option where offered; enhanced observability is an additional monitoring choice with its own pricing. If enabling this exceeds your intended credit use, leave it off and record that monitoring deviation; basic ECS metrics and your log group remain available.
8. Add tag `Project = fraud-review`, create the cluster, and wait until its detail page is available.

### Task definition

1. In ECS, choose **Task definitions** in the left navigation.
2. Open the dropdown beside **Create new task definition** and select **Create new task definition with JSON**.
3. Replace the editor contents with the JSON below.
4. Replace every placeholder using this mapping. Secret ARNs go in `valueFrom`; never paste passwords there.

| Placeholder | Where to copy the value |
| --- | --- |
| `REPLACE_WITH_EXECUTION_ROLE_ARN` | IAM → Roles → fraud-review-execution-role → ARN |
| `REPLACE_WITH_ECR_IMAGE_URI` | The full URI printed in section 7, including the commit tag |
| `REPLACE_WITH_ALB_DNS` | EC2 → Load Balancers → fraud-review-alb → DNS name |
| `REPLACE_WITH_DATABASE_URL_SECRET_ARN` | Secrets Manager → fraud-review/database-url → Secret ARN |
| `REPLACE_WITH_WRITE_TOKEN_SECRET_ARN` | Secrets Manager → fraud-review/write-token → Secret ARN |
| `REPLACE_WITH_REGION` | `us-east-1` |

This uses your own execution role from section 6.3. It has no application task role because startup secret injection does not require one.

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
  "executionRoleArn": "REPLACE_WITH_EXECUTION_ROLE_ARN",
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

5. Search the editor for `REPLACE_` and make sure none remain.
6. Choose **Create** and record the resulting family and revision, for example `fraud-review:1`.
7. Open its **JSON** view and confirm it contains the intended image URI, execution role, secret ARNs and log Region.

`ALLOWED_HOSTS` contains the hostname only. `ALLOWED_ORIGINS` includes `http://` and has no trailing slash. The application must listen on `0.0.0.0:8765` inside the container.

The image must prepare `/tmp` and `/state` so UID 10001 can write to the mounted volumes. Fargate bind mounts default to root ownership unless configured appropriately through the image. A writable mount does not automatically give a non-root user write permission. Fix image/volume ownership if needed; changing the root filesystem to writable will not fix permissions on an overlaid mount. These volumes are temporary; saved reviews must live in PostgreSQL. [AWS bind mount behavior](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/bind-mounts.html).

**Checkpoint:** a task-definition revision exists with the correct image, port, secret references and log group. The revision can be greater than 1 if the family already existed.

## 10. Create the ECS service

### 10.1 Fill out the service form

1. Open **ECS → Clusters → fraud-review**.
2. Select the **Services** tab and choose **Create**.
3. Under compute/environment, select **Launch type → FARGATE**, or a capacity-provider strategy using only **FARGATE** if that is the form shown. Do not choose **FARGATE_SPOT**.
4. Under deployment/application configuration, select task-definition family `fraud-review` and the revision you just created.
5. Choose service type **Replica**, name `workspace`, and desired tasks **2**.
6. Expand the networking, load-balancing and deployment settings and enter:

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

7. Under networking, remove automatically selected subnets and security groups before selecting the two public subnets and `fraud-task-sg`.
8. Explicitly set **Public IP → Turned on**. A public subnet alone does not assign a public IP to a Fargate task.
9. Under load balancing, select **Application Load Balancer → Use an existing load balancer**. Choose `fraud-review-alb`, container `workspace:8765`, existing listener HTTP 80 and existing target group `fraud-review-tg`.
10. Set the grace period and deployment percentages from the table. Enable the circuit breaker and rollback.
11. Leave service auto scaling off until the service is healthy; configure it in section 12.
12. Review and choose **Create**. ECS may create its service-linked role on first use; this is distinct from the execution role you created.

### 10.2 Check startup before opening the app

1. Open `workspace` and inspect **Events**. Allow several minutes for image pulls and startup.
2. Open **Tasks**. Confirm two tasks reach **Running** and container health becomes **Healthy**.
3. Open each task and note its AZ under configuration/networking. The pair should occupy different AZs.
4. In another console tab, open **EC2 → Target Groups → fraud-review-tg → Targets**. Both registered IP targets should show **healthy**.
5. If tasks repeatedly stop, inspect a stopped task's **Stopped reason** and **Logs** before creating another service.

Rollback needs a previously successful deployment; it cannot rescue an initial deployment that never worked.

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

1. Open **ECS → Clusters → fraud-review → Services → workspace**.
2. Choose **Update service** and expand **Service auto scaling**, or use its **Set number of tasks / Configure service auto scaling** action if shown on a separate scaling tab.
3. Enable service auto scaling. Set **Minimum = 2**, **Maximum = 4** and desired count **2**.
4. Add a **Target tracking** policy named `alb-requests-per-target`.
5. Choose metric **ALBRequestCountPerTarget**, load balancer `fraud-review-alb` and target group `fraud-review-tg`.
6. Set target value **50**, scale-out cooldown **60 seconds**, and scale-in cooldown **300 seconds**. Leave scale-in enabled.
7. Save/update the service and confirm the policy appears in its scaling settings.

This is a demonstration threshold of 50 requests per target per minute, not a measured production capacity limit. ECS can now run up to four tasks under load, increasing credit consumption. If creation fails, inspect the exact permission, service-linked-role or account-plan error. Manual scaling is a fallback test, not equivalent evidence of automatic scaling.

### CloudWatch alarms

1. Open **CloudWatch → Alarms → All alarms → Create alarm**.
2. Choose **Select metric → ApplicationELB** and select the metric grouping containing both **LoadBalancer** and **TargetGroup** dimensions.
3. Locate the row matching your ALB and target group. Their metric dimension values contain ARN suffixes rather than the full ARN.
4. Select `UnHealthyHostCount`, then **Select metric**. Enter the first row's statistic, period and condition below. Expand **Additional configuration** to set **Datapoints to alarm = 2 out of 2** and missing data **not breaching**.
5. Choose **Next**. For a console-only alarm, remove the notification action. For email, create/select an SNS topic, enter your address and confirm the subscription email.
6. Name the alarm `fraud-review-unhealthy-targets`, choose **Next**, review and **Create alarm**.
7. Repeat for the second row. If the 5XX metric is not listed yet, it may not have emitted data. Use the PowerShell fallback below to create it with the exact dimensions; do not select a different metric solely because it is visible.

| Alarm name | Metric | Statistic | Period | Condition |
| --- | --- | --- | --- | --- |
| `fraud-review-unhealthy-targets` | `UnHealthyHostCount` | Maximum | 1 minute | At least 1, for 2 of 2 periods |
| `fraud-review-target-5xx` | `HTTPCode_Target_5XX_Count` | Sum | 1 minute | At least 5, for 2 of 2 periods |

Treat missing data as **not breaching**. These alarms appear in CloudWatch without notifications. To receive messages, configure an allowed SNS topic, subscribe your email and confirm the subscription.

If the 5XX metric is absent from the selector, copy both full ARNs from your worksheet and run:

```powershell
$AlbArn = "REPLACE_WITH_LOAD_BALANCER_ARN"
$TargetGroupArn = "REPLACE_WITH_TARGET_GROUP_ARN"
$LoadBalancerDimension = ($AlbArn -split ':loadbalancer/', 2)[1]
$TargetGroupDimension = ($TargetGroupArn -split ':', 6)[5]
aws cloudwatch put-metric-alarm --alarm-name fraud-review-target-5xx --namespace AWS/ApplicationELB --metric-name HTTPCode_Target_5XX_Count --statistic Sum --period 60 --evaluation-periods 2 --datapoints-to-alarm 2 --threshold 5 --comparison-operator GreaterThanOrEqualToThreshold --treat-missing-data notBreaching --dimensions "Name=LoadBalancer,Value=$LoadBalancerDimension" "Name=TargetGroup,Value=$TargetGroupDimension"
```

Refresh **All alarms** and open the new alarm. This fallback creates a console-only alarm; use **Actions → Edit** if you want to add its notification topic.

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

Complete the baseline deployment first. This optional extension needs a certificate, DNS control for a trusted custom hostname, and access to ACM and Cognito under your account plan. Domain registration and DNS hosting can add costs. If a service requests an upgrade, make that account-plan decision separately.

### 14.1 Add a trusted HTTPS hostname

1. Choose a subdomain of a domain you own, such as `fraud.your-domain.example`. Replace this example everywhere with your real hostname.
2. Open **Certificate Manager (ACM)** in `us-east-1` and choose **Request → Request a public certificate → Next**.
3. Enter your hostname, choose **DNS validation**, keep RSA 2048, and request the certificate. If an export option is shown, choose a non-exportable certificate for this ALB setup.
4. Open the pending certificate and copy the validation CNAME name/value to your DNS provider. If the domain is already in Route 53 in this account, use **Create records in Route 53**.
5. Wait until ACM shows **Issued**. You cannot validate ownership of the AWS-owned `elb.amazonaws.com` hostname.
6. Create a DNS record for your application subdomain pointing to the ALB: a CNAME at your existing DNS provider, or a Route 53 alias A record to the ALB. Keep the separate ACM validation record for renewal.

See [AWS public certificate request steps](https://docs.aws.amazon.com/acm/latest/userguide/acm-public-certificates.html) for certificate issuance and validation details.

Without a domain, the supplied runbook's alternative is an imported self-signed certificate matching the ALB DNS name. That requires separately preparing a PEM certificate and private key and importing them under **ACM → Import certificate**. Browsers will not trust it automatically. The steps below assume the issued certificate and your own hostname.

### 14.2 Create the analyst user pool

1. Open **Cognito → User pools** and choose **Create user pool** or **Create application**, whichever your console offers.
2. Use name `fraud-review-analysts`, a traditional/confidential web application, and a sign-in identifier such as **Username**. Disable self-registration so only you create analyst accounts.
3. Create the user pool and open its details. Under **Branding → Domain** or **App integration → Domain**, create an available Cognito domain prefix, such as `fraud-review-YOUR_UNIQUE_SUFFIX`.
4. Under **App clients**, create or select a client named `fraud-review-alb`. It must have a **client secret**; if the generated client has none, create a new confidential client.
5. In that client's **Login pages / Managed login / Hosted UI** settings, select **Cognito user pool** as identity provider, **Authorization code grant**, and scopes **openid** and **email**. Set allowed callback URL to `https://YOUR_APP_HOSTNAME/oauth2/idpresponse`, using the actual lowercase hostname.
6. Save the login-page settings. Record the user-pool ARN, app-client ID and Cognito domain prefix. Keep the client secret private.
7. Under **Users → Create user**, create each analyst, supply any required email attribute, and provide a temporary password privately. They will change it on first login.

### 14.3 Connect HTTPS and sign-in to the ALB

1. In **EC2 → Security Groups → fraud-alb-sg → Edit inbound rules**, add **HTTPS**, TCP **443**, for each team `/32` IP and save.
2. Open **Load Balancers → fraud-review-alb → Listeners and rules → Add listener**.
3. Choose **HTTPS**, port **443**, and select the issued ACM certificate. Use the currently recommended TLS security policy offered by AWS.
4. Configure the default rule to **Authenticate → Amazon Cognito** using your pool, client and domain, with unauthenticated requests set to authenticate. The next action must **Forward → fraud-review-tg**. Save the listener. If the creation form only allows forwarding, immediately edit its default rule to add authentication before forwarding.
5. In **ECS → Task definitions → fraud-review → Create new revision with JSON**, change `ALLOWED_HOSTS` to your application hostname and `ALLOWED_ORIGINS` to `https://YOUR_APP_HOSTNAME`. Preserve the other settings and create the revision.
6. Open **Clusters → fraud-review → Services → workspace → Update service**. Select that revision and update. Wait for two healthy tasks and targets.
7. Open the ALB's **HTTP:80** default listener rule, choose **Edit**, replace forwarding with **Redirect to URL**, protocol **HTTPS**, port **443**, status **HTTP_301**. Set the hostname to your application hostname and preserve the original path and query using the console's preserve options.
8. Visit `https://YOUR_APP_HOSTNAME` in a private browser window. Confirm a Cognito sign-in page appears, complete the first password change, then save and reopen a review.

ALB authentication requires an HTTPS listener and a compatible Cognito app client; the deployer also needs `cognito-idp:DescribeUserPoolClient`. [AWS ALB authentication setup](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/listener-authenticate-users.html).

The original unauthenticated curl/load/probe commands no longer test application behavior through the ALB once sign-in is enforced; they may receive login redirects. ALB target health checks still go directly to tasks. Sign-in also does not automatically change the analyst identity stored by the application: the runbook identifies that as a separate code change.

## 15. Pause, resume and remove the deployment

### Pause between sessions

1. In your configured PowerShell window, suspend auto scaling with the command below. Lowering the minimum alone does not prevent auto scaling from starting tasks again.
2. Open **ECS → Clusters → fraud-review → Services → workspace → Update service**. Set **Desired tasks = 0**, leave the task definition unchanged and choose **Update**. Check **Tasks** until no task is running.
3. Open **RDS → Databases → fraud-review-db → Actions → Stop temporarily**. Acknowledge automatic restart after seven days and confirm. Wait for status **Stopped**.

Run this before reducing the service count, only if section 12 registered service auto scaling:

```powershell
aws application-autoscaling register-scalable-target --service-namespace ecs --scalable-dimension ecs:service:DesiredCount --resource-id service/fraud-review/workspace --min-capacity 0 --max-capacity 4 --suspended-state "DynamicScalingInSuspended=true,DynamicScalingOutSuspended=true,ScheduledScalingSuspended=true"
```

Run it only if the service was registered for auto scaling. Confirm success before continuing. [AWS scaling suspension and resumption](https://docs.aws.amazon.com/autoscaling/application/userguide/application-auto-scaling-suspend-resume-scaling.html).

RDS automatically starts a stopped database after seven days. Storage and applicable backup charges continue while it is stopped. [AWS RDS stop/start behavior](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/USER_StopInstance.html). The ALB, its public IPv4 addresses and retained logs, images and secrets can also continue consuming credits. Signing out of the console or closing PowerShell does not stop resources.

An ALB cannot be paused. Keeping it for 730 hours with two public IPv4 addresses costs approximately USD 23.73 in base ALB/IP usage before LCUs and credit offsets, using section 0's rates. Delete it when finished to stop that usage. Recreating it changes its DNS name, so update the task's host/origin settings and any DNS or authentication configuration afterwards.

### Resume

1. Sign into your personal account. In PowerShell, restore the environment variables from section 2.2 and run `aws login --profile fraud-personal` if authentication has expired.
2. Open **RDS → Databases → fraud-review-db → Actions → Start** and wait for **Available**.
3. Open **ECS → Clusters → fraud-review → Services → workspace → Update service**, set desired tasks to **2**, update and wait for two healthy tasks and targets.
4. Restore scaling minimum two, maximum four and the policy, if removed. If you suspended scaling, re-enable it:

```powershell
aws application-autoscaling register-scalable-target --service-namespace ecs --scalable-dimension ecs:service:DesiredCount --resource-id service/fraud-review/workspace --min-capacity 2 --max-capacity 4 --suspended-state "DynamicScalingInSuspended=false,DynamicScalingOutSuspended=false,ScheduledScalingSuspended=false"
```

5. Update changed team IP rules and repeat the functional check.

### Teardown when the project is finished

Download and redact evidence first. Decide whether the database needs a final snapshot; deleting without one permanently loses its stored reviews.

Delete only this project's resources, in dependency order:

1. Complete the ECS portion of the pause steps above to reach zero tasks. Leave RDS available for the deletion-protection change in step 5. In the service's auto scaling settings remove its scaling policies. If auto scaling was registered, deregister the target using the command below.
2. Open **ECS → Clusters → fraud-review → Services**, select `workspace`, choose **Delete service**, and confirm. Wait until it disappears.
3. Open **ECS → Task definitions → fraud-review**, select the project's active revisions and choose **Actions → Deregister**. Return to **Clusters**, open `fraud-review` and choose **Delete cluster** once it has no services/tasks.
4. Open **EC2 → Load Balancers**, select `fraud-review-alb`, choose **Actions → Delete load balancer** and confirm. Wait until it disappears. Then open **Target Groups**, select `fraud-review-tg`, and choose **Actions → Delete**.
5. Open **RDS → Databases → fraud-review-db**. If it is stopped, choose **Actions → Start** and wait for **Available** before modifying it. Choose **Modify**, clear **Enable deletion protection**, continue, select **Apply immediately**, and apply. When modification is complete, choose **Actions → Delete**. Select a final snapshot if retaining the data, or explicitly acknowledge deletion without one. Review whether to retain automated backups. Confirm deletion and wait for the instance to disappear. Under **Subnet groups**, delete `fraud-review-db-subnets`.
6. In **Secrets Manager**, open each `fraud-review/` secret, choose **Actions → Delete secret**, and schedule deletion using the recovery window. In **ECR → Private repositories**, select `fraud-review`, choose **Delete** and confirm image deletion. In **CloudWatch**, delete `/ecs/fraud-review` from **Log groups** and the two named alarms from **All alarms**.
7. If created, remove the project's Cognito domain and user pool, unused ACM certificate, application DNS record and dedicated SNS topic. Keep any domain or hosted zone used by other projects.
8. In **EC2 → Network Interfaces**, filter by your VPC and wait for ECS, ALB and RDS interfaces to be released. In **Security Groups**, delete `fraud-db-sg`, then `fraud-task-sg`, then `fraud-alb-sg`. In **VPC → Your VPCs**, select the exact project VPC ID and choose **Actions → Delete VPC**. Review its subnet, route-table and internet-gateway dependencies before confirming. If blocked by a remaining interface, identify its owning service and remove that project resource first.
9. Delete `fraud-review-execution-role` in **IAM → Roles** after the project is removed. Keep AWS service-linked roles that other resources use. Remove the dedicated deployer's administrative access if no longer needed, retaining a way to administer your account.
10. In **Billing → Bills** and **Credits**, review remaining usage after billing data updates. Check for retained RDS snapshots/backups and other project resources that still consume credits.

For step 1, run this only when removing the project's configured auto scaling:

```powershell
aws application-autoscaling deregister-scalable-target --service-namespace ecs --scalable-dimension ecs:service:DesiredCount --resource-id service/fraud-review/workspace
```

## 16. Troubleshooting

Start with **ECS → Service → Events**, then the stopped task's reason, then its CloudWatch logs.

| Symptom | Check or fix |
| --- | --- |
| AWS CLI reports expired credentials | Run `aws login --profile fraud-personal`; check for older environment/file credentials overriding the profile |
| Console asks to upgrade the account plan | The requested feature may be unavailable on Free plan; decide explicitly whether to upgrade or defer that feature |
| `LabRole` cannot be found | This personal account uses `fraud-review-execution-role`, created in section 6.3 |
| ECS reports `iam:PassRole` denied | Your deployer must be allowed to pass `fraud-review-execution-role` to ECS; this is a deployer permission, not an application permission |
| Tasks cannot start because of a vCPU quota | Check the regional Fargate On-Demand quota in section 2.4, including capacity needed during deployments |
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
| Auto scaling denied | Inspect deployer permissions, service-linked-role creation and account-plan restrictions; manual scaling does not prove auto scaling works |

**Deployment completion check:** two healthy tasks across two AZs, two healthy ALB targets, a private encrypted Multi-AZ database, shared review persistence, working logs, recorded test results and a documented pause/teardown plan.
