# Monitoring: logs, metrics and alarms on the deployed service

**Result: PASS for the recorded web-error and worker-backlog alarm tests.** Six alarms cover the web service, the AI agent worker and the database,
and a monthly budget monitors cost. In two live tests the right alarm fired and cleared:
during a nine-minute database outage the server-error alarm emailed the team about four
minutes after errors began and again after they stopped (Test C); with the agent worker
stopped, the investigation-backlog alarm emailed about thirteen minutes after two
High-risk cases were queued, and again once the restarted worker had cleared them
(Test D). In each test the alarms for unaffected parts stayed OK. Logs in CloudWatch were
used to diagnose two deployment failures, and an earlier alarm that fired for the wrong
reason was traced and corrected from its own notification.

| | |
| --- | --- |
| Date | Test C 2026-09-26; Test D 2026-10-10 (UTC) |
| Run by | Mowli |
| Objective | Show that failures in the deployed service raise an email alert within minutes and clear on recovery, and that logs and alarms explain what went wrong |
| Environment | AWS `ap-southeast-1`. Test C: web service on `fraud-review:3`. Test D: web service on `fraud-review:15`, agent worker on `fraud-review-agent:8`, queue `fraud-review-investigations` with dead-letter queue `fraud-review-investigations-dlq` |

## What is monitored

| Source | What it records | Where |
| --- | --- | --- |
| Application logs | Startup, errors and one line per request | CloudWatch log group `/ecs/fraud-review`, 14-day retention |
| Container Insights | CPU and memory per task and service | CloudWatch, `fraud-review` cluster |
| Load balancer metrics | Requests, response codes, healthy and unhealthy targets | CloudWatch `AWS/ApplicationELB` |
| Investigation queue | Messages waiting, age of the oldest, messages in the dead-letter queue | CloudWatch `AWS/SQS`, published at one-minute intervals; queue alarms use five-minute evaluation periods |
| Database | PostgreSQL log and performance metrics | RDS log export to CloudWatch; Database Insights standard mode |
| Service events | Task starts, stops, draining and deployments | ECS service events |
| Alerts | State changes of the six alarms | SNS topic `fraud-review-alerts`, email subscription confirmed |
| Cost | Monthly spend against a budget | AWS Budgets `fraud-review-budget`, email alerts |

## Alarms

| Alarm | Metric | Statistic | Fires when | Missing data | Notifies on |
| --- | --- | --- | --- | --- | --- |
| `fraud-review-unhealthy-targets` | `UnHealthyHostCount` | Maximum | ≥ 1 in 2 of 2 one-minute periods | Treated as good | ALARM and OK |
| `fraud-review-target-5xx` | `HTTPCode_Target_5XX_Count` | Sum | ≥ 5 in 2 of 2 one-minute periods | Treated as good | ALARM and OK |
| `fraud-review-investigation-backlog` | `ApproximateAgeOfOldestMessage`, main queue | Maximum | ≥ 600 s in 1 five-minute period | Treated as good | ALARM and OK |
| `fraud-review-investigation-dlq` | `ApproximateNumberOfMessagesVisible`, dead-letter queue | Maximum | ≥ 1 in 1 five-minute period | Treated as good | ALARM and OK |
| `fraud-review-db-cpu` | `CPUUtilization` | Average | ≥ 80% in 3 of 3 five-minute periods | Treated as good | ALARM and OK |
| `fraud-review-db-storage` | `FreeStorageSpace` | Minimum | < 2 GiB in 1 five-minute period | Treated as good | ALARM and OK |

The console also lists two alarms that Application Auto Scaling created for the web
service's target-tracking policy (`TargetTracking-…-AlarmHigh` and `-AlarmLow`). They
drive scaling, not notifications, and Test E in `evidence/test-resilience.md` exercises
them. `AlarmLow` stays "In alarm" while traffic is light, which only means the service
would scale in if it were above its minimum of two tasks
(`evidence/screenshots/2026-10-10-11e-alarms-overview.png`).

Each covers a different failure:

- **Unhealthy targets:** a web task has stopped answering the load balancer's health check.
- **Server errors:** the web service is failing requests while its tasks stay healthy,
  which is what happens when the database is unavailable.
- **Investigation backlog:** the oldest visible queue message is at least ten minutes
  old. This can indicate that the worker is stopped, delayed or unable to keep up. The
  metric is approximate and does not track every case or deleted terminal failure.
- **Dead-letter queue:** detects messages moved there by SQS redrive.
  Caught model/API failures are handled separately: the worker records
  them in the database and deletes their queue messages at the terminal
  limit. The DLQ alarm does not cover this failure path.
- **Database CPU and storage:** the database is overloaded or about to run out of space.

SQS publishes metrics to CloudWatch at one-minute intervals. Our queue
alarms use five-minute evaluation periods, which contributes to the
delay before an alert is raised.

`UnHealthyHostCount` is a count sampled several times a minute, so **Maximum** asks
whether any task was unhealthy during the minute; Sum would add samples together and
Average would dilute a real failure. The 5xx metric counts events, so **Sum** gives the
errors in the minute. Two consecutive minutes are required so that a brief blip does not
raise an alert. Missing data is treated as good so that the alarms read OK when the
service is deliberately paused at zero tasks, or has simply produced no errors.

## Operational test: alert on a real outage

The database was stopped at 14:11 UTC and started at 14:20 UTC while a probe requested
`/health` once a second (Test C in `evidence/test-resilience.md`).

| Time (UTC) | Event |
| --- | --- |
| 14:11 | Database stop requested |
| 14:13 | 44 server errors in the minute |
| 14:14 | 60 server errors in the minute |
| **14:17:08** | **`fraud-review-target-5xx`: OK → ALARM**, email sent. Reason recorded: 2 of the last 2 datapoints (44 and 60) met the threshold of 5 |
| 14:20 | Database start requested |
| 14:21 | 3 server errors in the minute, below the threshold |
| **14:24:08** | **ALARM → OK**, email sent |

**Detection took about four minutes** from the first minute of errors to the alert, and
the recovery notice followed about three minutes after errors fell away. Most of that
delay is structural: load balancer metrics arrive in one-minute periods, and the alarm
waits for two of them. `fraud-review-unhealthy-targets` stayed OK throughout, since every
task kept passing its health check.

## Operational test: alert when the AI agent worker stops (Test D)

**Setup and steps.** The agent worker was scaled to zero tasks, the earlier five-transaction
sample with two High-risk cases was uploaded through the workspace, and the worker was
restarted after the alert:

```text
aws ecs update-service --cluster fraud-review --service fraud-review-agent-service --desired-count 0
(upload data/sample-transactions.json through Upload transactions)
aws ecs update-service --cluster fraud-review --service fraud-review-agent-service --desired-count 1
```

**Expected:** `fraud-review-investigation-backlog` moves OK → ALARM within about 15 minutes
of the upload (10-minute threshold plus the configured five-minute evaluation period),
emails the team, and
returns to OK once the restarted worker clears the queue; no other alarm changes state and
nothing reaches the dead-letter queue.

| Time (UTC) | Event |
| --- | --- |
| 05:58:08 | Agent worker scaled to 0 tasks |
| 05:58:35 | Sample uploaded; 2 High-risk cases sent to the queue (2 available, 0 in flight) |
| **06:11:16** | **`fraud-review-investigation-backlog`: OK → ALARM**, email sent. Reason recorded: the oldest message had waited 659 s, above the 600 s threshold |
| 06:19:42 | Agent worker scaled back to 1 task |
| by 06:23:04 | Both cases show AI reports; main queue and dead-letter queue both at 0 |
| **06:27:16** | **ALARM → OK**, email sent. The datapoint for 06:21 was 0 |

**Detection took about thirteen minutes** from the upload: ten minutes is the threshold
itself; the configured five-minute evaluation period and metric/evaluation timing
contribute to the remaining delay. That suits a review queue, where an
investigation delayed by a quarter of an hour costs little. The other five alarms stayed
OK throughout, nothing reached the dead-letter queue, and the restarted worker completed
both investigations on their first attempt. The sample scored exactly as it had on its
first upload that day (80.4, 77.1, 50.7, 1.2 and 0.8), as expected for the same input.

The alarm's first notification on creation, `INSUFFICIENT_DATA → OK` at 05:54:16, came
before the test and is not part of it.

## Cost control

`fraud-review-budget` is a monthly cost budget of US$70 with email alerts on actual and
forecast spend, the lowest at 10% of the budget. At the recorded test date, free-plan
credits offset the account's usage charges. The budget excludes credits so it monitors
usage before credits; credit coverage is not a guarantee of future cost.

On 10 October the budget recorded US$55.04 of usage before credits for the month, 79% of
the budget, and two of its alert thresholds had been exceeded; the 10% alert emailed the
team (`evidence/screenshots/2026-10-10-12a-budget.png`,
`evidence/screenshots/2026-10-10-12b-budget-alert-email.png`). The budget counts every
resource in the account, including earlier setup work since deleted. In Cost Explorer the
deployed system itself costs about US$4.20–4.80 a day: Fargate tasks about half, then the
database, the load balancer and public IPv4 addresses about 15% each (breakdown in
`src/infra/aws-deployment.md`, step 13). At that rate the month passes the US$70 budget;
credits offset usage at the recorded date, and the system was left running for testing
and marking. Check remaining credits and current billing before continuing to run it.

Other cost controls are listed in the threat map (A7): 14-day log retention, AI
investigations only for High-risk cases with capped attempts, and a documented pause
procedure (runbook step 13). The largest saving available is the worker task, which could
scale to zero between batches; it is kept running to avoid worker startup delay.
The recorded Test D recovery does not establish a one-minute investigation guarantee.

## Finding: an alarm that fired for the wrong reason

During the earlier 9-second database restart (Test B), the 5xx alarm also fired, although
nine errors in a single minute should not meet a two-minute rule. The notification
recorded why. Its state change was `INSUFFICIENT_DATA → ALARM`, and its missing-data
setting was `missing` rather than the intended "treat as good". Because the service had
never produced a server error, the metric had no data, so the alarm sat in
`INSUFFICIENT_DATA`. The recorded notification showed an alarm despite only one
observed breaching minute. CloudWatch's treatment of sparse and missing datapoints must
be considered; the starting alarm state alone does not explain or bypass the configured
datapoint requirement.

The setting was corrected, notifications were added for the return to OK, and Test C was
run to confirm. Its notification records `OK → ALARM` on two consecutive minutes with
missing data `notBreaching`, the intended behaviour.

## Logs used to diagnose deployment failures

The application log in `/ecs/fraud-review` identified each failure during the first
deployment directly:

| Failure | Log message | Cause and fix |
| --- | --- | --- |
| Tasks exited with code 3 at startup | `FileNotFoundError: No usable temporary directory found` | Fargate creates task volumes owned by root, and the application runs as a non-root user with a read-only root filesystem. Fixed by declaring the volumes in the Dockerfile so they inherit the image's ownership, keeping every hardening setting |
| Startup failed connecting to the database | `password authentication failed for user "reviewadmin"` | The connection secret contained the wrong credential. The network path, security groups and TLS were all working, since the database itself answered. Fixed in Secrets Manager |
| Startup failed resolving the database | `failed to resolve host 'reviewadmin'` | A malformed connection URL. Fixed by generating the URL from the password rather than editing it by hand |

## Limitations

- **About four minutes to detect web failures and thirteen for the agent backlog.**
  Suitable for a review tool; a payment-critical service would need faster signals, such
  as shorter periods or log-based metrics.
- **The dead-letter, CPU and storage alarms have not fired in a test.**
  Their configurations are included in `alarms.json`. Breaking the model
  API key would test the worker's caught-failure handling, not establish
  DLQ redrive or notification.
- **Terminal investigation failures have no dedicated alarm.**
  Operators can inspect their latest errors in the database, but these
  failures may not trigger the backlog or DLQ alarm once their queue
  messages have been deleted.
- **A total outage is not directly alarmed.** If no task is registered at all, the load
  balancer answers requests itself, which is counted as `HTTPCode_ELB_5XX_Count`, not the
  target metric. An alarm on `HealthyHostCount` below 1 would cover it, but would also
  fire whenever the service is deliberately paused, so it was left out.
- **One email recipient** and no on-call rota.
- **No custom dashboard.** The CloudWatch alarms overview groups the six alarms by
  service; detailed metrics are read in the CloudWatch and ECS consoles.

## Artefacts

- `evidence/screenshots/2026-09-26-10a-alarm-email-insufficient-data.png`: the first alert, Test B
- `evidence/aws/config/alarm-history-5xx.json`: the 5xx alarm's state history, Test C (OK → ALARM at 14:17:08, ALARM → OK at 14:24:08); the notification emails for Test C were not kept
- `evidence/aws/2026-09-26-resilience-db-outage.csv`: the probe record for the outage
- `evidence/screenshots/2026-10-10-11a-queue-backlog.png`: Test D, two investigations waiting, none in flight
- `evidence/screenshots/2026-10-10-11b-backlog-alarm-email.png`: Test D, OK → ALARM
- `evidence/screenshots/2026-10-10-11c-backlog-ok-email.jpeg`: Test D, ALARM → OK
- `evidence/screenshots/2026-10-10-11d-alarm-history.png`: the backlog alarm's state history
- `evidence/screenshots/2026-10-10-11e-alarms-overview.png`: all alarms in the account: the six notifying alarms and the two auto scaling alarms
- `evidence/screenshots/2026-10-10-11f-alarms-by-service-during.png`: alarms by service during Test D
- `evidence/screenshots/2026-10-10-11g-alarms-by-service-after.png`: alarms by service after Test D
- `evidence/screenshots/2026-10-10-11h-queue-drained.png`: both queues empty after the restart
- `evidence/screenshots/2026-10-10-11i-reports-after-restart.png`: the two cases with AI reports
- `evidence/screenshots/2026-10-10-12a-budget.png`: the budget and its alert thresholds
- `evidence/screenshots/2026-10-10-12b-budget-alert-email.png`: the budget's 10% alert email
- `evidence/aws/config/alarms.json`: the six alarms' configuration

## Deployment verification on 11 October 2026

The application release from source commit `9d9e89edc763` was verified separately
from Tests C and D. The web service completed deployment of `fraud-review:17` with
two running tasks and two healthy current ALB targets. The worker completed
deployment of `fraud-review-agent:11` with one running task; the same worker was
observed unchanged for at least 60 seconds, sampled every 15 seconds. Both services
matched the scanned runnable image digest:

`sha256:4ed17cba0b3f33cc7c96aedc256ad4306d4e67ee086d31e70ff5954ad8b22b3a`

The worker uses `minimumHealthyPercent=0`, `maximumPercent=100`, Availability Zone
Rebalancing `DISABLED`, and a deployment circuit breaker with rollback enabled.
This stop-before-start configuration permits a brief processing pause during worker
replacement. The worker has no ECS container health check, so process stability does
not by itself prove successful investigation processing.

The project owner reported successful authenticated checks of sign-in, queue sorting
and available pagination controls, analyst-note persistence after refresh, and a new
synthetic transaction's completed investigation, report and persistence. These manual
results are recorded in [the release verification note](release-verification-9d9e89edc763-2026-10-11.md).
They do not establish that the earlier alarm fault-injection or full security tests
were rerun on these revisions.

- `evidence/aws/config/ecs-web-release-verification-9d9e89edc763-2026-10-11.json`: web deployment, digest and ALB target verification.
- `evidence/aws/config/ecs-worker-release-verification-9d9e89edc763-2026-10-11.json`: worker deployment, digest, settings, process stability and web rechecks.

## Technical references

- [Monitoring Amazon SQS queues using CloudWatch](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/monitoring-using-cloudwatch.html): one-minute publication interval.
- [Using dead-letter queues in Amazon SQS](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-dead-letter-queues.html): receive threshold and redrive policy.
- [Configuring how CloudWatch alarms treat missing data](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/alarms-and-missing-data.html): sparse/missing datapoint evaluation.
