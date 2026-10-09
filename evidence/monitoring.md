# Monitoring: logs, metrics and alarms on the deployed service

**Result: PASS.** During a nine-minute database outage the server-error alarm moved from
OK to ALARM and emailed the team about four minutes after errors began, then moved back
to OK and emailed again about three minutes after they stopped. The alarm for unhealthy
tasks correctly stayed OK, because the outage affected the database, not the tasks. Logs
in CloudWatch were used to diagnose two deployment failures, and an earlier alarm that
fired for the wrong reason was traced and corrected from its own notification.

| | |
| --- | --- |
| Date | 2026-09-26 (UTC) |
| Run by | Mowli |
| Environment | AWS `ap-southeast-1`; ECS service on `fraud-review:3`; alarms on load balancer `fraud-review-alb`, target group `fraud-review-tg` |

## What is monitored

| Source | What it records | Where |
| --- | --- | --- |
| Application logs | Startup, errors and one line per request | CloudWatch log group `/ecs/fraud-review`, 14-day retention |
| Container Insights | CPU and memory per task and service | CloudWatch, `fraud-review` cluster |
| Load balancer metrics | Requests, response codes, healthy and unhealthy targets | CloudWatch `AWS/ApplicationELB` |
| Database | PostgreSQL log and performance metrics | RDS log export to CloudWatch; Database Insights standard mode |
| Service events | Task starts, stops, draining and deployments | ECS service events |
| Alerts | State changes of the two alarms | SNS topic `fraud-review-alerts`, email subscription confirmed |

## Alarms

| Alarm | Metric | Statistic | Fires when | Missing data | Notifies on |
| --- | --- | --- | --- | --- | --- |
| `fraud-review-unhealthy-targets` | `UnHealthyHostCount` | Maximum | ≥ 1 in 2 of 2 one-minute periods | Treated as good | ALARM and OK |
| `fraud-review-target-5xx` | `HTTPCode_Target_5XX_Count` | Sum | ≥ 5 in 2 of 2 one-minute periods | Treated as good | ALARM and OK |

The two cover different failures. The first catches a task that has stopped answering the
load balancer's health check. The second catches the service failing requests while its
tasks remain healthy, which is what happens when the database is unavailable.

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

## Finding: an alarm that fired for the wrong reason

During the earlier 9-second database restart (Test B), the 5xx alarm also fired, although
nine errors in a single minute should not meet a two-minute rule. The notification
recorded why. Its state change was `INSUFFICIENT_DATA → ALARM`, and its missing-data
setting was `missing` rather than the intended "treat as good". Because the service had
never produced a server error, the metric had no data, so the alarm sat in
INSUFFICIENT_DATA. From that state CloudWatch does not require two breaching minutes, and
one was enough.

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

- **About four minutes to detect.** Suitable for a review tool; a payment-critical service
  would need faster signals, such as shorter periods or log-based metrics.
- **A total outage is not directly alarmed.** If no task is registered at all, the load
  balancer answers requests itself, which is counted as `HTTPCode_ELB_5XX_Count`, not the
  target metric. An alarm on `HealthyHostCount` below 1 would cover it, but would also
  fire whenever the service is deliberately paused, so it was left out.
- **One email recipient** and no on-call rota.
- **No dashboard.** Metrics are read in the CloudWatch and ECS consoles.

## Artefacts

- `evidence/screenshots/2026-09-26-10a-alarm-email-insufficient-data.png`: the first alert, Test B
- `evidence/screenshots/2026-09-26-10b-alarm-email-alarm.png`: OK → ALARM, Test C
- `evidence/screenshots/2026-09-26-10c-alarm-email-ok.png`: ALARM → OK, Test C
- `evidence/aws/config/alarm-history-5xx.json`: the 5xx alarm's state history, exported
- The `/tmp` start-up failure is recorded in the runbook's troubleshooting table
  (`src/infra/aws-deployment.md`); its log lines were not exported before the 14-day retention ended
- `evidence/aws/2026-09-26-resilience-db-outage.csv`: the probe record for the outage