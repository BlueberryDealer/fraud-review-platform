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
Compose YAML was parsed. No Docker was available in that environment.

## Real container run

The full check then ran on Windows with Docker Desktop 4.91.0 on 2026-09-23, 15:26 UTC
(`tests/scripts/verify_workspace_container.py`, report `evidence/workspace-container.json`):
**PASS**. The image's files matched the checkout; the real v3 model scored the synthetic
case identically inside and outside the container (score 0.0883, model `028dc629…`); the
container ran non-root with a read-only root filesystem on loopback only; a saved review
and its history survived replacing the container; a duplicate retry was idempotent; a new
container issued a new session token; missing-token and stale-revision writes were
rejected; and cleanup passed.

## Limits

One synthetic case; no Kaggle raw data copied into the image, no new fitting,
no held-out evaluation and no live LLM. Cloud deployment, sign-in, availability and
monitoring are tested separately on AWS (`evidence/README.md`). Exact score
parity here does not establish cross-platform equality over the full population.
