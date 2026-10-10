# Team contributions

## 8.1 Contribution and evidence ownership

#### *Table 16: Recorded team responsibilities and source mapping*

| **Member** | **Recorded responsibility** | **Relevant artefacts** |
| --- | --- | --- |
| Anandan Madhu Mowli | Model, agent and evaluation | `analytics/`; `evidence/test-data-ai.md`; `evidence/test-anthropic-agent.md` |
| Derrick Ho Zong Xian | Ingestion, storage, API and reproducibility | `src/`; `evidence/test-functional.md`; `evidence/test-review-storage-postgres.txt` |
| Daryl Lai Weng Hong | Analyst interface, monitoring and report | `src/analyst_workspace.py`; `evidence/monitoring.md`; report |
| Chan Qing Yang Russell | AWS network, IAM, secrets and resilience | AWS configuration exports; `evidence/test-security.md`; `evidence/test-resilience.md` |

## 8.2 Individual reflections

**Anandan Madhu Mowli:** Model evaluation highlighted the precision-recall trade-off under a fixed review budget. I would extend chronological evaluation and mocked agent checks with live usefulness testing.

**Derrick Ho Zong Xian:** Ingestion and storage require recovery checks alongside successful requests. I would strengthen reproducibility and rerun the full workflow after authentication changes.

**Daryl Lai Weng Hong:** Monitoring records show why alarm configuration and measured behaviour need separate evidence. I would improve dashboard clarity and traceability across screenshots, logs and tests.

**Chan Qing Yang Russell:** Liveness checks preserved tasks during database outages, while single-AZ storage remained a limitation. I would strengthen resilience validation with scale-out and recovery tests.
