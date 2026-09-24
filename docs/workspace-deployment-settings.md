# Workspace deployment settings

The container entry point is `src/run_container_workspace.py`, listening on
`0.0.0.0:8765`. It serves the integrated analyst UI with one synthetic case and
the bundled V3 model. It does not serve the legacy development queue.

## ECS configuration

| Environment variable | Configuration |
| --- | --- |
| `DATABASE_URL` | Inject the RDS PostgreSQL URL from Secrets Manager. Use the same database for all tasks. |
| `WORKSPACE_WRITE_TOKEN` | Inject the same Secrets Manager value into every task. Generate a random token with at least 32 characters; accepted values are 32-256 printable ASCII characters without spaces. |
| `ALLOWED_HOSTS` | Comma-separated allowed browser Host values, such as the ALB hostname. Include a port if the browser uses a non-default port. |
| `ALLOWED_ORIGINS` | Comma-separated application origins, including the actual `http://` or `https://` scheme and any non-default port. |

The launcher reads process environment variables; it does not automatically load
`src/.env.example` or `.env`. Do not commit real tokens or database URLs.
Locally, leave `WORKSPACE_WRITE_TOKEN` unset to generate a fresh token per process.
A configured empty or malformed token fails startup. PostgreSQL mode requires a
configured shared token, so it cannot silently start with different task tokens.
SQLite remains the default when no PostgreSQL URL is configured; verify that
`/health` reports `storage: postgresql` before accepting an AWS deployment.

Token changes take effect when tasks restart. Replace all tasks when rotating the
secret, and expect saves across old/new tasks to fail during mixed-token rollout.
The token is exposed by `/api/session` to permitted clients; it is a request
protection mechanism, not analyst authentication. Retain the team's IP allowlist
for the restricted demonstration. Authenticated multi-user access is separate work.

## Health checks

Use HTTP GET `/livez` for the ALB target group and ECS container health check.
It returns `{"status":"alive"}` without querying the database. The Dockerfile
uses this endpoint too. An application startup failure still prevents serving.

Use GET `/health` for readiness and database monitoring. It checks stored case
access and returns HTTP 503 during a storage outage. Both health endpoints accept
task-IP Host headers; application routes retain their Host and Origin checks.

## Local checks

With the workspace test dependencies installed, run from the repository root:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_deployment_readiness.py -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_analyst_workspace.py -v
```

The deployment tests exercise two app instances sharing a SQLite test database,
cross-instance tokens, restart persistence, invalid configuration, and a simulated
storage outage. They do not establish PostgreSQL failover or container parity.
Run the PostgreSQL suite only against a disposable test database: it drops tables.
Rebuild and verify the Docker image after these changes; previous container
verification reports describe an earlier checkout.
