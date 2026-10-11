# Release deployment and manual workflow verification

Release source commit: `9d9e89edc763`. Deployment date: 11 October 2026.
Evidence note recorded: `2026-10-11T16:36:11+08:00` (Singapore time).

## Automated deployment verification

**Result: PASS for the saved deployment checks.**

- Web: `fraud-review:17`, two running tasks with healthy ALB targets.
- Worker: `fraud-review-agent:11`, one running task observed unchanged for at least 60 seconds, sampled every 15 seconds.
- Both services run the digest-pinned image `sha256:4ed17cba0b3f33cc7c96aedc256ad4306d4e67ee086d31e70ff5954ad8b22b3a`.
- Task configurations match their previous revisions except for the image.
- Service settings are preserved. Worker desired count is 1, minimumHealthyPercent is 0, maximumPercent is 100, and Availability Zone Rebalancing is DISABLED.
- The ECS deployment circuit breaker and automatic rollback remain enabled for the worker.

The worker has no container health check. These checks verify ECS running stability and web target health; they do not by themselves verify investigation correctness.

## Manual authenticated workflow test

**Result: PASS, reported by the project owner on 11 October 2026 after deployment.**

- Signed in to the deployed website.
- Checked queue sorting and available Next/Previous page controls.
- Opened a case, saved a test analyst note, refreshed, and confirmed the note persisted.
- Uploaded a new synthetic transaction using the valid CSV format, confirmed its investigation completed, opened the report, and confirmed the result persisted after refresh.

These results are a manual test declaration. Exact transaction identifiers, execution times and screenshots were not supplied. This live check does not establish exhaustive queue coverage; the earlier database and queue verification records the local pagination tests.

## Container scan and residual risk

The saved ECR scan was captured successfully. Severity counts: `{"HIGH": 1}`.

- HIGH: CVE-2026-85091; package `zlib` version `1.3.dfsg+really1.3.1-1`.

The reported HIGH zlib finding remains unresolved. Deployment PASS does not mean the image is vulnerability-free; exploitability has not been established by these checks.

## Supporting evidence

- [ecr-release-scan-9d9e89edc763-2026-10-11.json](aws/config/ecr-release-scan-9d9e89edc763-2026-10-11.json)
- [ecs-release-task-definitions-9d9e89edc763-2026-10-11-081440-346990.json](aws/config/ecs-release-task-definitions-9d9e89edc763-2026-10-11-081440-346990.json)
- [ecs-web-release-update-9d9e89edc763-2026-10-11.json](aws/config/ecs-web-release-update-9d9e89edc763-2026-10-11.json)
- [ecs-web-release-verification-9d9e89edc763-2026-10-11.json](aws/config/ecs-web-release-verification-9d9e89edc763-2026-10-11.json)
- [ecs-worker-release-update-9d9e89edc763-2026-10-11.json](aws/config/ecs-worker-release-update-9d9e89edc763-2026-10-11.json)
- [ecs-worker-release-verification-9d9e89edc763-2026-10-11.json](aws/config/ecs-worker-release-verification-9d9e89edc763-2026-10-11.json)
- [Database and queue verification](database-and-queue-verification-2026-10-11.md)
