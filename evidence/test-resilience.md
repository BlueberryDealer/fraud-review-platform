# Resilience and scaling test: task loss, database outages and load on the deployed service

**Result: PASS.** Three failures were injected into the running service while every
response was recorded once a second. Stopping one of the two tasks caused no failed
request, and ECS replaced it within a minute. A 9-second database restart and a
9-minute database outage each made only database-backed requests fail. The load
balancer's health check stayed at 100% across the long outage, so no task was replaced,
and service recovered by itself each time. A saved review survived all three. Under a
sustained load of 600 requests a minute (Test E, 10 October) the service scaled from two
tasks to four in about six minutes with no failed request, and back to two after the load
ended.

| | |
| --- | --- |
| Date | Tests A–C: 2026-09-26, 13:43–14:25 UTC (21:43–22:25 Singapore time). Test E: 2026-10-10, 13:23–14:00 UTC |
| Run by | Mowli |
| Environment | AWS `ap-southeast-1`; ECS service on task definition `fraud-review:3`, image `1e119c1d9002` (Tests A–C) and `fraud-review:15`, image `7b0e40c4a215` (Test E); two tasks in `ap-southeast-1a` and `ap-southeast-1b`; RDS PostgreSQL, single-AZ |
| Probe | `tests/scripts/probe_availability.py` from a team laptop: `/livez` and `/health` once a second, 3-second timeout |

`/livez` is the load balancer's health check. It confirms the process is serving and
never queries the database. `/health` reads from the database, so it shows whether a
review could be saved at that moment.

## Objective

Show that losing a task does not interrupt the service, that a database outage
degrades only database-backed requests rather than removing every task from service, and
that the service adds tasks under load and removes them afterwards.

## Summary

| Test | Failure injected | `/livez` | `/health` | Tasks replaced | Recovery |
| --- | --- | --- | --- | --- | --- |
| A | One of two tasks stopped | 300 of 300 (100%) | 300 of 300 (100%) | 1, the stopped task | Replacement serving within about a minute |
| B | Database restarted | 419 of 420 (99.76%) | 411 of 420 (97.86%) | None | Automatic after 9 s |
| C | Database stopped, then started | 631 of 631 (100%) | 355 of 631 (56.26%) | None | Automatic once the database returned |
| E | 600 requests a minute for 12 minutes | 7,193 of 7,193 (100%) | — | None; 2 tasks added, then removed | Scaled 2 → 4 in about 6 minutes; back to 2 about 25 minutes after the load ended |

Test D is the worker-stop alarm test in `evidence/monitoring.md`.

## Test A: stop a running task

**Setup:** 5-minute probe. At 13:45 UTC, one of the two tasks was stopped from the ECS
console.

**Expected:** no failed requests; ECS starts a replacement without intervention.

**Actual:** all 600 requests returned 200. The service events record the sequence at
13:45: the load balancer deregistered the stopped task and **drained its connections**,
so in-flight requests finished while new ones went to the remaining task. ECS started a
replacement, registered it with the load balancer, and reported a steady state at 13:46.

The probe sends two requests a second. This shows the failover mechanism works; it does
not show how one task would cope under heavy load for that minute.

## Test B: restart the database

**Setup:** 7-minute probe. At 13:52 UTC, the database was rebooted from the RDS console.

**Expected:** `/livez` stays available and no task is replaced; `/health` fails while the
database restarts, then recovers without intervention.

**Actual:** `/health` returned 503 for nine consecutive seconds, 13:52:48 to 13:52:56, in
13–48 ms each, then recovered by itself. No task was replaced. The restarting database
refused connections, so the service answered at once rather than letting requests queue.

`/livez` recorded one 502, at 13:53:39. It came 43 seconds after the database had
recovered, on a path that never touches the database, so it is unrelated to the restart.
A 502 is produced by the load balancer when a connection to a task closes mid-request.
The likely cause is a timeout mismatch: the load balancer keeps idle connections open for
60 seconds, but the web server closes them after 5, so occasionally the load balancer
reuses a connection just as the server closes it. The standard remedy is a server
keep-alive longer than the load balancer's idle timeout.

## Test C: stop the database

**Setup:** 15-minute probe. At 14:11 UTC the database was stopped; at 14:20 UTC it was
started again.

**Expected:** `/livez` stays available throughout and no task is replaced; `/health` fails
for the duration and recovers once the database is back; the 5xx alarm fires, then clears.

**Actual:** `/livez` returned 200 for all 631 requests. `/health` failed for at most 546
seconds and then recovered without intervention. No task was replaced. The saved review,
revision 1, was still present afterwards. The alarm sequence is recorded in
`evidence/monitoring.md`.

The failures fell into two kinds:

| Result | Requests | Mean time | Meaning |
| --- | ---: | ---: | --- |
| 503 | 145 | 30 ms | The database refused connections, so the service answered at once |
| No response within 3 s | 131 | 3,025 ms | The database did not answer at all; the service was still waiting on its 5-second connection timeout when the probe gave up |

Fewer requests were sent than in the other tests because each unanswered one held the
probe for its full 3-second timeout.

## Interpretation

**Losing a task costs nothing.** Two tasks in two zones, with connection draining, turned
the loss of one into zero failed requests.

**A database outage degrades the service; it does not take it down.** Because the load
balancer checks `/livez` rather than the database, both tasks stayed in service through a
nine-minute outage. A check that queried the database would have marked every task
unhealthy at once, ECS would have replaced them all, and a database problem would have
become a complete outage lasting beyond the database's own recovery. No request here
needed a task to restart, and nothing had to be done by hand.

**Reviews are durable.** The review saved before the tests was intact after a restart and
a full stop and start, because it lives in RDS rather than in either task.

## Test E: scale out under load

**Setup.** On 2026-10-10 the web service (`fraud-review:15`) ran at its minimum of two
tasks. Its target-tracking policy (`evidence/aws/config/autoscaling-policies.json`) aims
for 50 requests per task per minute, between 2 and 4 tasks, with a 60-second scale-out
cooldown and a 300-second scale-in cooldown. Every path except ingestion requires sign-in,
so the load carried a signed-in browser's session cookie; without it the load balancer
would answer every request itself and no load would reach the tasks.

**Steps.** From AWS CloudShell, `tests/scripts/load_signed_in.py` sent 10 requests a second
to `/livez` through the load balancer for 12 minutes, while a second shell recorded the
service's desired and running task counts every 30 seconds:

```text
python tests/scripts/load_signed_in.py https://<alb>/livez 10 12
aws ecs describe-services --cluster fraud-review --services fraud-review-service-s70gg4vi \
    --query 'services[0].[desiredCount,runningCount]'        (every 30 s)
```

**Expected:** about 300 requests per task per minute, six times the target, raises the
scaling alarm after three minutes and takes the service to its maximum of four tasks;
every request succeeds while tasks join; after the load ends the service returns to two
tasks without intervention.

**Actual (UTC):**

| Time | Event |
| --- | --- |
| 13:23:28 | Load starts: 600 requests a minute, about 300 per task |
| **13:28:47** | Scaling alarm `AlarmHigh` → In alarm (`RequestCountPerTarget` above 50 for 3 minutes) |
| 13:29:00 | Desired tasks 2 → 4 |
| **13:30:02** | Four tasks running; all four targets healthy, two in each zone. Requests per task fall from about 300 to 150 |
| 13:35:31 | Load ends: **7,193 requests, every one HTTP 200** |
| 13:39:47 | `AlarmHigh` → OK |
| 13:53:53 | Scale in: 4 → 3 tasks |
| **14:00:04** | Scale in: 3 → 2 tasks, back to the minimum |

**Result: PASS.** The service doubled its capacity about six minutes after the load began,
75 seconds after the alarm, and no request failed while the new tasks registered or once
they took traffic. The fall from 300 to 150 requests
per task shows the new tasks took an equal share. Scaling in was deliberately slower:
`AlarmLow` waits for 15 minutes of low traffic, then removes one task at a time, five
minutes apart. That suits a review service, where adding capacity late costs more than
keeping it a little longer. The six notifying alarms stayed OK, since nothing failed.

## Limitations and improvements

- **The database is a single point of failure.** It runs in one availability zone because
  Multi-AZ is not available on the account's free plan. The tests show the service
  degrades safely without it, but while it is down no review can be saved. Multi-AZ was
  designed and costed, and would replace a stop or crash with an automatic failover to a
  standby in the other zone.
- **Unreachable database slows each request.** When the database refused connections, the
  service failed in about 30 ms; when it did not answer, each request waited up to the
  5-second connection timeout. The database is in the same network and normally connects
  in milliseconds, so a timeout of about 2 seconds would shorten the wait.
- **Keep-alive mismatch, since fixed.** The single 502 pointed to the server's 5-second
  keep-alive being shorter than the load balancer's 60-second idle timeout. The server's
  keep-alive is now 65 seconds (`tests/test_deployment_readiness.py`), and Test E's 7,193
  requests saw no 502.
- **Scaling was tested with light, cheap requests.** `/livez` does no database work, so
  Test E shows the scaling mechanism and the request path, not the service's capacity for
  database-heavy work. Four tasks is the configured ceiling; load beyond it was not tried.
  Scaling uses request count, not CPU, which suits this request-bound service.

## Artefacts

- `evidence/aws/2026-09-26-resilience-task-stop.csv` and `.summary.txt`: Test A
- `evidence/aws/2026-09-26-resilience-db-restart.csv` and `.summary.txt`: Test B
- `evidence/aws/2026-09-26-resilience-db-outage.csv` and `.summary.txt`: Test C
- `evidence/screenshots/2026-09-26-08-ecs-tasks-after-stop.png`: Test A, the stopped task beside its healthy replacement
- `evidence/screenshots/2026-09-26-09-rds-reboot-events.png`: Test B, the database's own record of the shutdown and restart (Singapore time)
- `tests/scripts/probe_availability.py`: the probe
- `evidence/aws/2026-10-10-scaling-load.txt`: Test E, the load script's output, one line a minute
- `evidence/aws/2026-10-10-scaling-watch.txt`: Test E, desired and running tasks every 30 seconds
- `evidence/aws/2026-10-10-scaling-activities.json`: Test E, Application Auto Scaling's own record of each change
- `evidence/screenshots/2026-10-10-13a-load-and-watcher.png`: Test E, the load and the scale-out
- `evidence/screenshots/2026-10-10-13b-target-group-four-healthy.png`: Test E, four healthy targets in two zones
- `evidence/screenshots/2026-10-10-13c-load-total-and-scale-in.png`: Test E, the load's total and the scale-in
- `evidence/screenshots/2026-10-10-13d-target-group-back-to-two.png`: Test E, two targets after scale-in
- `evidence/screenshots/2026-10-10-13e-scaling-alarm-high.png`: Test E, the scaling alarm's graph across the test
- `tests/scripts/load_signed_in.py`: the load script
