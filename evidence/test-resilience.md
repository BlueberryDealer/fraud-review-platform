# Resilience test: task loss and database outages on the deployed service

**Result: PASS.** Three failures were injected into the running service while every
response was recorded once a second. Stopping one of the two tasks caused no failed
request, and ECS replaced it within a minute. A 9-second database restart and a
9-minute database outage each made only database-backed requests fail. The load
balancer's health check stayed at 100% across the long outage, so no task was replaced,
and service recovered by itself each time. A saved review survived all three.

| | |
| --- | --- |
| Date | 2026-09-26, 13:43–14:25 UTC (21:43–22:25 Singapore time) |
| Run by | Mowli |
| Environment | AWS `ap-southeast-1`; ECS service on task definition `fraud-review:3`, image `1e119c1d9002`; two tasks in `ap-southeast-1a` and `ap-southeast-1b`; RDS PostgreSQL, single-AZ |
| Probe | `tests/scripts/probe_availability.py` from an allowlisted laptop: `/livez` and `/health` once a second, 3-second timeout |

`/livez` is the load balancer's health check. It confirms the process is serving and
never queries the database. `/health` reads from the database, so it shows whether a
review could be saved at that moment.

## Objective

Show that losing a task does not interrupt the service, and that a database outage
degrades only database-backed requests rather than removing every task from service.

## Summary

| Test | Failure injected | `/livez` | `/health` | Tasks replaced | Recovery |
| --- | --- | --- | --- | --- | --- |
| A | One of two tasks stopped | 300 of 300 (100%) | 300 of 300 (100%) | 1, the stopped task | Replacement serving within about a minute |
| B | Database restarted | 419 of 420 (99.76%) | 411 of 420 (97.86%) | None | Automatic after 9 s |
| C | Database stopped, then started | 631 of 631 (100%) | 355 of 631 (56.26%) | None | Automatic once the database returned |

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
- **Keep-alive mismatch.** The single 502 points to the server's 5-second keep-alive being
  shorter than the load balancer's 60-second idle timeout. Setting the server's keep-alive
  above 60 seconds removes the race.
- **Scaling under load was not tested.** Auto scaling is configured for two to four tasks
  on requests per target, but these tests used light load.

## Artefacts

- `evidence/aws/2026-09-26-resilience-task-stop.csv` and `.summary.txt`: Test A
- `evidence/aws/2026-09-26-resilience-db-restart.csv` and `.summary.txt`: Test B
- `evidence/aws/2026-09-26-resilience-db-outage.csv` and `.summary.txt`: Test C
- `evidence/screenshots/2026-09-26-08-ecs-tasks-after-stop.png`: Test A, the stopped task beside its healthy replacement
- `evidence/screenshots/2026-09-26-09-rds-reboot-events.png`: Test B, the database's own record of the shutdown and restart (Singapore time)
- `tests/scripts/probe_availability.py`: the probe