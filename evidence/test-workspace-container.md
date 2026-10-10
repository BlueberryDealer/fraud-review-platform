# Local container verification

## Objective

Package the existing analyst workflow without changing the frozen model, then
verify real-model parity and durable review history across container replacement.

| Area | Evidence required |
| --- | --- |
| Build compatibility | Image builds; bundled scorer verifies bytes, exact runtime versions and synthetic inference |
| Artifact parity | Actual image application/UI/model hashes match the current checkout |
| Inference parity | Complete immutable synthetic case exactly matches local real-model scoring/evidence |
| Persistence | Review and history survive removing one container and creating another on the same volume |
| Write safety | Duplicate retry is idempotent; missing-token and stale-revision writes are rejected |
| Session lifecycle | New container issues a different local write token |
| Failure reporting | Model/parity errors replace stale PASS; cleanup errors prevent PASS |
| Isolation | Loopback publication, non-root UID and read-only root; cleanup refuses unrelated resources |

## Offline developer checks

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_workspace_container.py -v
```

The ten tests cover changed score/model/evidence and fixture rejection, owned
container cleanup ordering, unrelated volume protection, missing resource versus
failed daemon inspection, stale PASS replacement on model failure, unrelated
report protection, cleanup after failed verification, cleanup failure after
successful checks, detection of lost history, and the complete verification
protocol with test doubles.

Development execution: Linux, Python 3.12.14, 2026-09-23 UTC. See
`workspace-container-helper-tests.txt` and `workspace-container-development.json`.
Frozen runtime and bundle bytes were checked against the existing V3 manifest;
Compose YAML was parsed. No Docker executable/daemon was available in the developer
environment, so no image build or real container execution is claimed here.

## Windows Docker gate

Follow the Docker steps in README.md (docker compose -f compose.workspace.yaml up --build). A real run writes `evidence/workspace-container.json`.
Only that run may claim Docker parity and persistence PASS. Record the manual
browser save/replacement/reopen check separately. The user's earlier Windows
workspace tests and persistence check cover the non-container application only.

## Limits

One synthetic case; no Kaggle raw data copied into the image, no new fitting,
no held-out evaluation, no live LLM, cloud deployment, public authentication,
backup recovery, availability, scaling or production sizing test. Exact score
parity here does not establish cross-platform equality over the full population.
