# Review database schema

The service stores all state in one relational database: Amazon RDS PostgreSQL in AWS,
SQLite locally and in most tests. The same code serves both (`src/database.py`,
`src/workspace_store.py`). The schema is at **version 3**.

## Tables

| Table | One row per | Main columns | Notes |
| --- | --- | --- | --- |
| `workspace_meta` | Database | `version` | Drives in-place upgrades |
| `workspace_cases` | Case | `id`, `snapshot` (JSON: transaction facts, score, evidence, summary), `fingerprint`, `status`, `revision` | The snapshot is immutable; its fingerprint is checked at start-up |
| `workspace_reviews` | Decision | `case_id`, `revision`, `status`, `note`, `actor`, `created_utc`, `request_id`, `request_json` | Append-only; primary key (`case_id`, `revision`); `request_id` unique per case, so a retried save is recognised |
| `case_reviews` | Case | `transaction_id`, `status`, `reviewer_id`, `notes`, `updated_at_utc` | Current decision, written in the same transaction as the history |
| `workspace_events` | Received transaction | `tid`, `dt`, `amount`, `card1`, `facts_json`, `request_sha256`, `received_utc` | Source of later cases' "earlier activity"; the fingerprint detects a changed resend |
| `workspace_queue` | Case | `case_id`, `fraud_score`, `risk_band`, `amount`, `identity_present`, `source`, `received_utc` | Queue ordering, highest score first |
| `workspace_investigations` | High-risk case | `case_id`, `status` (`queued`, `running`, `done`, `failed`), `attempts`, `requested_utc`, `started_utc`, `finished_utc`, `report_json`, `trace_json`, `error` | Kept apart from the snapshot, so a report never alters the case |

## Rules the code enforces

- **Saves are versioned.** A save names the revision it was based on; an out-of-date one is
  refused with 409.
- **Retries are idempotent.** The same request ID returns the stored result; reusing it for a
  different decision is refused.
- **Ingestion is all or nothing**, in transaction-time order, under one write lock.
- **Reports are shown only after every citation passes**; a failed attempt stores its trace
  and reason instead. At most three attempts per case, unless an operator resets them.

## Versions and upgrades

| Version | Added |
| --- | --- |
| 1 | Cases, reviews and the current-decision table |
| 2 | Received transactions and the queue |
| 3 | Investigations |

At start-up the web service upgrades an older database in place, under the same lock as
saves, keeping every case and review. The worker never upgrades: it waits until the database
is at the expected version. Upgrades are one-way, so a database snapshot is taken before
deploying a version that changes the schema. Upgrade paths 1→3 and 2→3 are tested on SQLite
(`tests/test_ingestion.py`), and 1→3 also on PostgreSQL (`tests/test_review_storage_postgres.py`).
