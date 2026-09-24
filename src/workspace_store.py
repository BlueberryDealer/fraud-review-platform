"""Transactional analyst workspace storage on the shared review database."""

from contextlib import closing
from pathlib import Path
import uuid

import database
from local_review_demo import canonical, hash_value, loads, require, utc, STATUSES, Conflict

ACTOR = "local-demo-analyst"


class WorkspaceStore:
    """One immutable synthetic case and append-only review records.

    The existing case_reviews table remains a current-state projection in the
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
            require(versions in ([], [1]), "Unsupported workspace database version.")
            if not versions:
                conn.execute("INSERT INTO workspace_meta VALUES (1)")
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
        return {**case, "review": {"status": row["status"], "revision": row["revision"], "history": history}}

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
            row = conn.execute("SELECT revision FROM workspace_cases WHERE id=?", (identifier,)).fetchone()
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
                revision = row[0] + 1
                now = utc()
                conn.execute("INSERT INTO workspace_reviews VALUES (?,?,?,?,?,?,?,?)",
                             (identifier, revision, payload["status"], note.strip(), ACTOR, now, rid, encoded))
                conn.execute("UPDATE workspace_cases SET status=?, revision=? WHERE id=?",
                             (payload["status"], revision, identifier))
                database.write_review(conn, identifier, payload["status"], ACTOR, note.strip(), now)
                replayed = False
        return {"case": self.get_case(identifier), "replayed": replayed}
