# Functional test: the analyst review workflow on the deployed service

**Result: PASS, 17 of 17.** The complete review workflow was driven through the load
balancer exactly as the browser drives it. The case was scored by the model running in
AWS, a review was saved as the next revision, a retried save was not duplicated, both kinds
of conflicting save were refused, six kinds of invalid input were rejected, and the saved
review came back on every one of six reloads served by the two tasks.

| | |
| --- | --- |
| Date (UTC) | 2026-09-27, 02:36 |
| Run by | Mowli |
| Environment | AWS `ap-southeast-1`; ECS service on task definition `fraud-review:4`, image `a7535bde89df`; RDS PostgreSQL |
| Tested from | A team laptop, through the Application Load Balancer, before sign-in was added |
| Command | `python tests/scripts/functional_check.py --base http://<load-balancer> --expect-storage postgresql` |
| Automated tests of the check itself | `tests/test_functional_check.py`, 7 tests |

## Objective

Verify that an analyst can open a case, see its model score and history, and record a
decision on the deployed service; that the service rejects invalid or conflicting input
rather than storing it; and that a saved decision persists across the service's tasks.

## Setup

The service ran two tasks behind the load balancer, both connected to one PostgreSQL
database. The check sends the same requests as the workspace page: it reads a session
write token, then sends each save with that token, the page's own origin and a JSON body.
The token is used but never recorded, and the output names the target by a label rather
than its address.

## Expected and actual results

| ID | Step | Expected | Actual |
| --- | --- | --- | --- |
| F1 | Liveness | 200 alive | 200 alive |
| F2 | Readiness and storage in use | 200 ready, PostgreSQL | 200, PostgreSQL |
| F3 | Workspace page | 200 | 200 |
| F4 | Session write token | Issued, 32+ characters | Issued |
| F5 | Review queue | At least one case | 1 case |
| F6 | Case detail | Model score between 0 and 1, and review history | Score 0.0883, revision 3, 3 history entries |
| F7 | Save a valid review | Revision 4, not a replay | Revision 4, not a replay |
| F8 | Retry the identical request | Accepted as a replay; still revision 4 | Replay; revision 4 |
| F9 | Reuse the request ID for a different decision | 409 | 409 |
| F10 | Save against a revision that is no longer current | 409 | 409 |
| F11 | Unknown review status | 400 | 400 |
| F12 | Blank note | 400 | 400 |
| F13 | Note over 2,000 characters | 400 | 400 |
| F14 | Unexpected field in the request | 400 | 400 |
| F15 | Review for an unknown case | 404 | 404 |
| F16 | Body that is not JSON | 415 | 415 |
| F17 | Reload the case six times | Revision 4 and the new note each time | 6 of 6 |

## Interpretation

**The workflow works end to end in the cloud.** F6's score of 0.0883, shown in the
workspace as 8.8 out of 100, was computed by the model inside the running task; F2 confirms
the reviews are in PostgreSQL rather than a local file.

**Saves are safe to retry.** A network failure or a double click can resend a save. F8
shows a retried request is recognised by its request ID and returns the stored result
without creating a second revision, and F9 shows the same ID cannot be reused to slip in
a different decision.

**Concurrent edits cannot overwrite each other.** Every save names the revision it was
based on, and F10 shows a save based on an out-of-date revision is refused, so one
analyst's decision cannot silently replace another's.

**Invalid input is rejected before anything is stored.** F11 to F16 cover the status,
the note, the set of fields, the case and the format of the request; none of them changed
the case, which was still at revision 4 in F17.

**Decisions persist across tasks.** The six reloads in F17 were spread by the load
balancer across both tasks, and each returned the same revision and note, because both
tasks read one shared database.

The run added two revisions to the case history, each noted "Functional check", so the
history itself records when the test ran.

## Supporting local verification

Before deployment, Derrick verified the data pipeline and the earlier development API
locally on 2026-09-15: the chronological split, native model scoring, evidence generation
and the review database schema, using `tests/test_build_native_validation_queue.py` and the
development API's own tests. That development API was never deployed, and has since been
removed with its tests; the analyst workspace tested above replaced it.

## Limitations

- This run used the single synthetic case. A second run on 27 September, on task
  definition `fraud-review:7`, passed 17 of 17 against a queue of 201 received cases
  (`evidence/aws/2026-09-27-functional-rev7.txt`), opening the highest-risk one.
- Every decision is recorded under the shared demo identity, so the test cannot show
  decisions attributed to different analysts.
- Both runs were over plain HTTP, before HTTPS and Cognito sign-in were added on 9 October.
  The check now supports both (`--insecure` for the self-signed certificate, and a
  signed-in browser's session cookie in `FUNCTIONAL_CHECK_COOKIE`).

## Artefacts

- `evidence/aws/2026-09-27-functional.txt`: the full output of this run
- `evidence/aws/2026-09-27-functional-rev7.txt`: the second run, on a queue of 201 received cases
- `evidence/screenshots/2026-09-27-12-queue-received-transactions.png`: that queue, highest risk first
- `tests/scripts/functional_check.py`: the check
- `tests/test_functional_check.py`: runs the check against a real local server, including
  a deliberately wrong expectation to confirm it can fail
