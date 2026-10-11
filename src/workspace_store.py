"""Transactional analyst workspace storage on the shared review database."""

from contextlib import closing
from pathlib import Path
import uuid

import case_builder
import database
from investigation_tools import WINDOW
from local_review_demo import canonical, hash_value, loads, require, utc, STATUSES, CLOSED, Conflict

ACTOR = "local-demo-analyst"


SCHEMA_VERSION = 3
INVESTIGATE_BANDS = ("High",)
MAX_ATTEMPTS = 3
STALE_SECONDS = 600
MAX_QUEUE = 500


def queue_values(case, source, received_utc):
    facts = case["evidence"]["transaction_facts"]["facts"]
    return (case["transaction_id"], case["scoring"]["fraud_score"], case["risk_band"],
            facts["TransactionAmt"], 1 if facts["identity_record_present"] else 0, source, received_utc)


class WorkspaceStore:
    """Immutable cases with append-only review records.

    The synthetic demo case is seeded at startup; received transactions are added
    by ingest(). The case_reviews table remains a current-state projection in the
    same database. Writes to that projection and the history commit together.
    """

    def __init__(self, path, case):
        self.path = Path(path)
        if database.dialect() == "sqlite":
            require(not self.path.is_symlink(), "Database cannot be a symlink.")
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.case_id = case["transaction_id"]
        encoded = canonical(case)
        fingerprint = hash_value(case)
        with closing(self.connect()) as conn, conn:
            database.begin_write(conn)
            tables = database.list_tables(conn)
            require(not tables or "workspace_meta" in tables,
                    "Existing database is not an analyst workspace. Choose a new database path.")
            conn.execute("CREATE TABLE IF NOT EXISTS workspace_meta (version INTEGER PRIMARY KEY)")
            versions = [r[0] for r in conn.execute("SELECT version FROM workspace_meta")]
            require(versions in ([], [1], [2], [SCHEMA_VERSION]), "Unsupported workspace database version.")
            if not versions:
                conn.execute("INSERT INTO workspace_meta VALUES (?)", (SCHEMA_VERSION,))
            elif versions[0] < SCHEMA_VERSION:
                # Version 2 added received transactions and the queue; version 3 adds
                # investigations. Existing cases and reviews are kept.
                conn.execute("UPDATE workspace_meta SET version=?", (SCHEMA_VERSION,))
            database.create_review_schema(conn)
            conn.execute("""CREATE TABLE IF NOT EXISTS workspace_cases (
                id TEXT PRIMARY KEY, snapshot TEXT NOT NULL, fingerprint TEXT NOT NULL,
                status TEXT NOT NULL, revision INTEGER NOT NULL)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS workspace_reviews (
                case_id TEXT NOT NULL REFERENCES workspace_cases(id), revision INTEGER NOT NULL,
                status TEXT NOT NULL, note TEXT NOT NULL, actor TEXT NOT NULL,
                created_utc TEXT NOT NULL, request_id TEXT NOT NULL, request_json TEXT NOT NULL,
                PRIMARY KEY(case_id, revision), UNIQUE(case_id, request_id))""")
            old = conn.execute("SELECT snapshot,fingerprint FROM workspace_cases WHERE id=?", (self.case_id,)).fetchone()
            if old:
                require(old["snapshot"] == encoded and old["fingerprint"] == fingerprint,
                        "Case/model/evidence changed. Choose a new database path; previous reviews are preserved.")
            else:
                require(conn.execute("SELECT COUNT(*) FROM workspace_cases").fetchone()[0] == 0,
                        "Database belongs to another synthetic case.")
                conn.execute("INSERT INTO workspace_cases VALUES (?,?,?,?,?)",
                             (self.case_id, encoded, fingerprint, "awaiting_review", 0))
            conn.execute("""CREATE TABLE IF NOT EXISTS workspace_events (
                tid TEXT PRIMARY KEY, dt DOUBLE PRECISION NOT NULL, amount TEXT NOT NULL, card1 TEXT,
                facts_json TEXT NOT NULL, request_sha256 TEXT NOT NULL, received_utc TEXT NOT NULL)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS workspace_queue (
                case_id TEXT PRIMARY KEY REFERENCES workspace_cases(id),
                fraud_score DOUBLE PRECISION NOT NULL, risk_band TEXT NOT NULL, amount TEXT,
                identity_present INTEGER NOT NULL, source TEXT NOT NULL, received_utc TEXT NOT NULL)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS workspace_investigations (
                case_id TEXT PRIMARY KEY REFERENCES workspace_cases(id), status TEXT NOT NULL,
                attempts INTEGER NOT NULL, requested_utc TEXT NOT NULL, started_utc TEXT, finished_utc TEXT,
                report_json TEXT, trace_json TEXT, error TEXT)""")
            missing = conn.execute("SELECT c.id, c.snapshot FROM workspace_cases c LEFT JOIN workspace_queue q "
                                   "ON q.case_id = c.id WHERE q.case_id IS NULL").fetchall()
            for row in missing:
                case = loads(row["snapshot"])
                conn.execute("INSERT INTO workspace_queue VALUES (?,?,?,?,?,?,?)",
                             queue_values(case, "synthetic" if case.get("synthetic") else "received", utc()))

    def connect(self):
        conn = database.get_db_connection(self.path)
        if database.dialect() == "sqlite":
            # PostgreSQL always enforces foreign keys and has no untrusted schema code.
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA trusted_schema=OFF")
        return conn

    def get_case(self, identifier):
        with closing(self.connect()) as conn, conn:
            # One read snapshot prevents mixing a new history with an old revision.
            database.begin_read(conn)
            row = conn.execute("SELECT * FROM workspace_cases WHERE id=?", (identifier,)).fetchone()
            if row is None:
                raise KeyError("Unknown case.")
            case = loads(row["snapshot"])
            require(hash_value(case) == row["fingerprint"], "Stored case integrity mismatch.")
            history = [dict(r) for r in conn.execute(
                "SELECT revision,status,note,actor,created_utc FROM workspace_reviews WHERE case_id=? ORDER BY revision DESC",
                (identifier,))]
            job = conn.execute("SELECT * FROM workspace_investigations WHERE case_id=?", (identifier,)).fetchone()
        return {**case, "review": {"status": row["status"], "revision": row["revision"], "history": history},
                "investigation": investigation_view(job)}

    def save_review(self, identifier, payload):
        require(isinstance(payload, dict) and set(payload) == {"status", "note", "expected_revision", "request_id"},
                "Unexpected review fields.")
        require(isinstance(payload["status"], str) and payload["status"] in STATUSES, "Unsupported review status.")
        note = payload["note"]
        require(isinstance(note, str) and 1 <= len(note.strip()) and len(note) <= 2000 and "\x00" not in note,
                "Supply a note of 1–2000 characters.")
        require(type(payload["expected_revision"]) is int and payload["expected_revision"] >= 0,
                "Invalid expected revision.")
        rid = payload["request_id"]
        require(isinstance(rid, str) and len(rid) == 36, "Invalid request ID.")
        require(str(uuid.UUID(rid)) == rid, "Invalid request ID.")
        encoded = canonical(payload)
        with closing(self.connect()) as conn, conn:
            database.begin_write(conn)
            row = conn.execute("SELECT revision, status FROM workspace_cases WHERE id=?", (identifier,)).fetchone()
            if row is None:
                raise KeyError("Unknown case.")
            previous = conn.execute("SELECT request_json FROM workspace_reviews WHERE case_id=? AND request_id=?",
                                    (identifier, rid)).fetchone()
            if previous:
                if previous[0] != encoded:
                    raise Conflict("Request ID already belongs to another decision.")
                replayed = True
            else:
                if row[0] != payload["expected_revision"]:
                    raise Conflict("Another review was saved. Reload the case before submitting again.")
                if row[1] == CLOSED and payload["status"] != "in_review":
                    raise Conflict("This case is closed. Reopen it as In review, with a note, before changing it.")
                revision = row[0] + 1
                now = utc()
                conn.execute("INSERT INTO workspace_reviews VALUES (?,?,?,?,?,?,?,?)",
                             (identifier, revision, payload["status"], note.strip(), ACTOR, now, rid, encoded))
                conn.execute("UPDATE workspace_cases SET status=?, revision=? WHERE id=?",
                             (payload["status"], revision, identifier))
                database.write_review(conn, identifier, payload["status"], ACTOR, note.strip(), now)
                replayed = False
        return {"case": self.get_case(identifier), "replayed": replayed}

    @classmethod
    def existing(cls, path):
        """Attach to a database the web service has already created, without seeding or upgrading it."""
        store = cls.__new__(cls)
        store.path = None if path is None else Path(path)
        store.case_id = None
        with closing(store.connect()) as conn, conn:
            database.begin_read(conn)
            require("workspace_meta" in database.list_tables(conn), "The workspace database has not been created yet.")
            versions = [r[0] for r in conn.execute("SELECT version FROM workspace_meta")]
            require(versions == [SCHEMA_VERSION], "The workspace database is not at the expected version yet.")
        return store

    def list_cases(self, limit=MAX_QUEUE, offset=0, sort="score", direction="desc"):
        """A bounded review queue page; the default keeps the original list shape."""
        return self.list_case_page(limit, offset, sort, direction)["items"]

    def list_case_page(self, limit=100, offset=0, sort="score", direction="desc"):
        """Page and sort the complete queue, including closed cases for reopening."""
        require(type(limit) is int and 1 <= limit <= MAX_QUEUE, "Invalid queue page size.")
        require(type(offset) is int and offset >= 0, "Invalid queue offset.")
        columns = {"score": "q.fraud_score", "received": "q.received_utc", "id": "q.case_id"}
        require(isinstance(sort, str) and sort in columns, "Invalid queue sort.")
        require(direction in ("asc", "desc"), "Invalid queue direction.")
        # Only fixed column names and validated directions enter the SQL text.
        order = columns[sort] + " " + direction.upper()
        with closing(self.connect()) as conn, conn:
            database.begin_read(conn)
            total = conn.execute("SELECT COUNT(*) FROM workspace_queue").fetchone()[0]
            rows = conn.execute(
                "SELECT q.case_id, q.fraud_score, q.risk_band, q.amount, q.identity_present, q.source, "
                "q.received_utc, c.status, c.revision, i.status AS investigation FROM workspace_queue q "
                "JOIN workspace_cases c ON c.id = q.case_id LEFT JOIN workspace_investigations i ON i.case_id = q.case_id "
                "ORDER BY " + order + ", q.fraud_score DESC, q.received_utc DESC, q.case_id ASC LIMIT ? OFFSET ?",
                (limit, offset)).fetchall()
        items = [{"transaction_id": r["case_id"], "fraud_score": r["fraud_score"], "risk_band": r["risk_band"],
                 "review_status": r["status"], "revision": r["revision"], "amount": r["amount"],
                 "identity_present": bool(r["identity_present"]), "source": r["source"],
                 "received_utc": r["received_utc"], "investigation_status": r["investigation"]} for r in rows]
        return {"items": items, "total": total, "offset": offset, "limit": limit}

    def ingest(self, items, investigate=False):
        """Store received transactions as cases, in transaction-time order.

        items holds (record, scoring result) pairs, already validated and scored.
        Resending an identical transaction is reported as a duplicate; resending
        a different one under a known ID fails the whole request, storing nothing.
        """
        order = [record["TransactionID"] for record, _ in items]
        require(len(set(order)) == len(order), "Each TransactionID may appear once per request.")
        outcomes = {}
        with closing(self.connect()) as conn, conn:
            database.begin_write(conn)
            for record, result in sorted(items, key=lambda item: (item[0]["TransactionDT"], item[0]["TransactionID"])):
                tid, moment = record["TransactionID"], record["TransactionDT"]
                fingerprint = case_builder.record_fingerprint(record)
                known = conn.execute("SELECT request_sha256 FROM workspace_events WHERE tid=?", (tid,)).fetchone()
                if known:
                    if known[0] != fingerprint:
                        raise Conflict(f"Transaction {tid} was already received with different contents.")
                    queued = conn.execute("SELECT fraud_score, risk_band FROM workspace_queue WHERE case_id=?",
                                          (tid,)).fetchone()
                    outcomes[tid] = {"transaction_id": tid, "status": "duplicate",
                                     "fraud_score": queued[0], "risk_band": queued[1], "investigation": None}
                    continue
                require(conn.execute("SELECT 1 FROM workspace_cases WHERE id=?", (tid,)).fetchone() is None,
                        "TransactionID is already used by another case.")
                facts = case_builder.event_facts(record["transaction"])
                first = conn.execute("SELECT MIN(dt) FROM workspace_events").fetchone()[0]
                history = []
                if facts["card1"] is not None:
                    history = [(r["tid"], r["dt"], loads(r["facts_json"])) for r in conn.execute(
                        "SELECT tid, dt, facts_json FROM workspace_events WHERE card1=? AND dt>=? AND dt<? "
                        "ORDER BY dt, tid", (facts["card1"], moment - WINDOW, moment))]
                case = case_builder.make_case(record, result, history, moment if first is None else first)
                received = utc()
                conn.execute("INSERT INTO workspace_events VALUES (?,?,?,?,?,?,?)",
                             (tid, moment, facts["TransactionAmt"], facts["card1"], canonical(facts),
                              fingerprint, received))
                conn.execute("INSERT INTO workspace_cases VALUES (?,?,?,?,?)",
                             (tid, canonical(case), hash_value(case), "awaiting_review", 0))
                conn.execute("INSERT INTO workspace_queue VALUES (?,?,?,?,?,?,?)",
                             queue_values(case, "received", received))
                queued = investigate and case["risk_band"] in INVESTIGATE_BANDS
                if queued:
                    conn.execute("INSERT INTO workspace_investigations (case_id, status, attempts, requested_utc) "
                                 "VALUES (?,?,?,?)", (tid, "queued", 0, received))
                outcomes[tid] = {"transaction_id": tid, "status": "created",
                                 "fraud_score": case["scoring"]["fraud_score"], "risk_band": case["risk_band"],
                                 "investigation": "queued" if queued else None}
        return [outcomes[tid] for tid in order]

    def request_missing_investigations(self):
        """Queue investigations for High-risk received cases that have none; returns their IDs."""
        with closing(self.connect()) as conn, conn:
            database.begin_write(conn)
            rows = conn.execute("SELECT q.case_id FROM workspace_queue q LEFT JOIN workspace_investigations i "
                                "ON i.case_id = q.case_id WHERE q.source='received' AND i.case_id IS NULL "
                                f"AND q.risk_band IN ({','.join('?' * len(INVESTIGATE_BANDS))}) ORDER BY q.case_id",
                                INVESTIGATE_BANDS).fetchall()
            requested = utc()
            for row in rows:
                conn.execute("INSERT INTO workspace_investigations (case_id, status, attempts, requested_utc) "
                             "VALUES (?,?,?,?)", (row["case_id"], "queued", 0, requested))
        return [row["case_id"] for row in rows]

    def claim_investigation(self, identifier, max_attempts=MAX_ATTEMPTS, stale_seconds=STALE_SECONDS):
        """Mark a queued investigation as running and return its case, or None to skip it.

        Skips cases never queued, already done, out of attempts, or running on
        another worker less than stale_seconds ago.
        """
        with closing(self.connect()) as conn, conn:
            database.begin_write(conn)
            job = conn.execute("SELECT status, attempts, started_utc FROM workspace_investigations WHERE case_id=?",
                               (identifier,)).fetchone()
            if job is None or job["status"] == "done":
                return None
            if job["status"] == "running" and job["started_utc"] and seconds_since(job["started_utc"]) < stale_seconds:
                return None
            if job["attempts"] >= max_attempts:
                conn.execute("UPDATE workspace_investigations SET status='failed' WHERE case_id=?", (identifier,))
                return None
            conn.execute("UPDATE workspace_investigations SET status='running', attempts=attempts+1, started_utc=?, "
                         "error=NULL WHERE case_id=?", (utc(), identifier))
        return self.get_case(identifier)

    def finish_investigation(self, identifier, trace):
        """Store the trace; the report is shown only when every check passed."""
        passed = trace.get("status") == "PASS"
        with closing(self.connect()) as conn, conn:
            database.begin_write(conn)
            conn.execute("UPDATE workspace_investigations SET status=?, finished_utc=?, report_json=?, trace_json=?, "
                         "error=? WHERE case_id=?",
                         ("done" if passed else "failed", utc(), canonical(trace["summary"]) if passed else None,
                          canonical(trace), None if passed else str(trace.get("error", "Investigation failed."))[:500],
                          identifier))

    def retry_failed_investigations(self):
        """Give every failed investigation a fresh set of attempts; returns their IDs.

        For an operator who has fixed what made them fail, such as model access.
        """
        with closing(self.connect()) as conn, conn:
            database.begin_write(conn)
            rows = conn.execute("SELECT case_id FROM workspace_investigations WHERE status='failed' "
                                "ORDER BY case_id").fetchall()
            conn.execute("UPDATE workspace_investigations SET status='queued', attempts=0, requested_utc=?, "
                         "started_utc=NULL, error=NULL WHERE status='failed'", (utc(),))
        return [row["case_id"] for row in rows]

    def pending_investigations(self, older_than_seconds=STALE_SECONDS):
        """Queued or stuck investigations, for a worker's sweep in case a queue message was lost."""
        with closing(self.connect()) as conn, conn:
            database.begin_read(conn)
            rows = conn.execute("SELECT case_id, status, requested_utc, started_utc, attempts "
                                "FROM workspace_investigations WHERE status IN ('queued', 'running', 'failed')").fetchall()
        return [r["case_id"] for r in rows if r["attempts"] < MAX_ATTEMPTS
                and seconds_since(r["started_utc"] or r["requested_utc"]) >= older_than_seconds]


def seconds_since(stamp):
    from datetime import datetime, timezone
    return (datetime.now(timezone.utc) - datetime.fromisoformat(stamp)).total_seconds()


def investigation_view(job):
    """What the analyst page needs; the full trace stays in the database."""
    if job is None:
        return {"status": "not_requested"}
    view = {"status": job["status"], "attempts": job["attempts"], "requested_utc": job["requested_utc"],
            "finished_utc": job["finished_utc"], "error": job["error"]}
    if job["trace_json"]:
        trace = loads(job["trace_json"])
        view.update(model=trace.get("model_id"), route=trace.get("billing_route"), checks=trace.get("checks"),
                    usage=trace.get("usage"),
                    elapsed_seconds=trace.get("elapsed_seconds"))
    if job["status"] == "done" and job["report_json"]:
        view["report"] = loads(job["report_json"])
    return view
