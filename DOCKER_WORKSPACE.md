# Local Docker analyst workspace

This additive step packages the working FastAPI analyst workspace and the existing
V3 XGBoost bundle. It performs real model inference on one explicitly synthetic
case, displays the approved white analyst UI, and persists analyst reviews in a
named Docker volume. The AI Agent report remains the labelled deterministic
evidence template. No Anthropic key, API call, model training or raw Kaggle files
are required. No existing source modules or model artifacts are replaced by this patch.

## Install and build on Windows

Copy the files from this package into the repository root, preserving folders.
Start Docker Desktop in Linux-container mode. Stop the old local server with
Ctrl+C before starting the Compose browser service; both use port 8765.

```powershell
Set-Location "C:\Users\Admin\OneDrive\Desktop\mowli_uni\INF2006\fraud-review-platform"
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_workspace_container.py -v
```

Continue only if the tests pass. Build from the repository root:

```powershell
docker compose -f compose.workspace.yaml build
$LASTEXITCODE
```

The first build downloads a Python image and Linux packages, which can be large.
The build installs separate runtime requirements; it does not modify your Windows
virtual environment. It also loads and scores with the frozen bundle, failing if
artifact hashes, dependency versions, native libraries or inference are incompatible.
Never bypass those checks to make a build pass. If dependency installation or model
loading fails, retain the error output for diagnosis.

## Verify model parity and persistence automatically

After a successful build (exit code 0), run this from the same working environment
that already passed your local real-model check:

```powershell
.\.venv\Scripts\python.exe scripts/verify_workspace_container.py
$LASTEXITCODE
```

Expect `Container verification: PASS` and exit code 0. The verifier:

1. Scores the synthetic case locally with the existing verified V3 scorer.
2. Resolves the Docker image tag to one immutable local image ID.
3. Starts its own non-root, read-only container on an ephemeral loopback port.
4. Checks copied application/model/UI bytes against this checkout and compares
   the complete immutable case, including the exact score and evidence, with local output.
5. Saves a review, checks duplicate retry behaviour, stops and removes the container,
   then creates a different container using the same temporary volume and image ID.
6. Checks that the entire case and review history survive, the session token rotates,
   and missing-token or stale-revision writes cannot change the review.
7. Deletes only its own labelled test containers and temporary volume. It never
   targets the Compose service, its volume, or your existing Windows review database.

The result is written to `evidence/workspace-container.json`, including image ID,
actual image package versions, input hashes, checks and failure information.
A failed attempt replaces a prior report from this same verification stage with
FAIL. An unrelated existing report is preserved and rejected. Cleanup failure also
means FAIL. Abruptly closing the terminal can leave RUNNING evidence and labelled
verification resources; it is not a successful run. Do not use a global Docker prune.

This is exact parity for **one synthetic case**, not a replay of all 88,581 validation
transactions and not a new model evaluation. A small platform-dependent score
difference must be investigated, not silently rounded away.

## Open the persistent browser workspace

Only after verification passes:

```powershell
docker compose -f compose.workspace.yaml up -d --wait --wait-timeout 120
docker compose -f compose.workspace.yaml ps
```

Open **http://127.0.0.1:8765** (use this exact address, not `localhost`).
You should see the familiar risk gauge, evidence template and review form.
The score is genuinely calculated by V3; the case remains synthetic and a high
score is not forced for appearance. The illustrative risk bands are unchanged.

This workspace starts with a separate review history. It does not automatically
import reviews from your Windows SQLite file. Save a new review, then replace the
container and reopen the page:

```powershell
docker compose -f compose.workspace.yaml up -d --force-recreate --wait --wait-timeout 120
```

The saved review should remain. Refresh the browser after replacement to get a new
session token. Capture screenshots before/after and retain the PASS report for
project evidence. These checks support container functionality and persistence;
they do not demonstrate availability during failover.

To stop the browser service while retaining its reviews:

```powershell
docker compose -f compose.workspace.yaml down
```

Do not add `-v`: that requests deletion of the named volume containing reviews.
If startup reports that a stored case/model/evidence snapshot changed, preserve the
old volume and investigate. For a deliberate new demo version, choose a new Compose
project name rather than deleting the previous history.

To diagnose startup without changing data:

```powershell
docker compose -f compose.workspace.yaml logs --tail 100 workspace
```

## Packaging and limits

- The original loopback-only launcher remains unchanged. The separate container
  launcher listens inside the container on 0.0.0.0; Docker publishes only to host
  127.0.0.1. Existing Host/Origin checks and write-token checks remain active.
- One Uvicorn process uses SQLite on `/state`. The image runs as UID/GID 10001,
  with a read-only root filesystem, temporary `/tmp`, dropped capabilities and no
  privilege escalation. CPU/memory limits are initial local settings, not measured
  production sizing. Model mode has no fixture fallback.
- `Dockerfile.workspace.dockerignore` permits only named runtime files, approved UI,
  one synthetic fixture and the V3 bundle. Raw data, development databases, secrets,
  research artifacts, old bundles and your Windows environment are excluded.
- Python package pins preserve the model contract and tested API framework versions.
  Platform-specific transitive dependencies can still be resolved at build time.
  The base-image tag and Debian packages are not immutable; the verification report
  records the resulting image ID and installed Python versions. Freeze a reviewed
  base digest and dependency lock before the final reproducible cloud release.
- Docker Desktop volume persistence is not an off-machine backup. This is a local
  single-user demo, not a public authenticated service or an HA database deployment.
- Next cloud work: authentication and deployment configuration, shared PostgreSQL
  review storage, then ECR/ECS/ALB and a measured resilience/load test. Agent jobs,
  SQS, cloud secrets, S3 evidence and monitoring remain separate integration work.
  No AWS resources are provisioned by this package.

## Test evidence

`tests/test_workspace_container.py` checks the verifier offline using protocol
and Docker-command doubles. Its passing result is not a Docker PASS. The actual
image build and container replacement gate must run on your Docker Desktop.
See `evidence/test-workspace-container.md` for the mapping and development execution.

References: [Docker build context and ignore files](https://docs.docker.com/build/concepts/context/),
[Docker volumes](https://docs.docker.com/engine/storage/volumes/),
[Compose service settings](https://docs.docker.com/reference/compose-file/services/).
