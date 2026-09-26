"""Review storage: SQLite locally, PostgreSQL when DATABASE_URL is set.

Callers use one interface for both. SQL is written with ? placeholders, rows can
be read by position or by column name, and a connection used as a context
manager commits on success and rolls back on error without closing.
"""

import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

try:
    import psycopg
except ImportError:  # SQLite-only environments, including the offline test suite
    psycopg = None

DB_PATH = Path("data/processed/analyst_reviews.sqlite")

# The database is in the same network and normally connects in milliseconds.
# A short limit means an unreachable database fails a request quickly instead
# of holding it open.
CONNECT_TIMEOUT_SECONDS = 2

# PostgreSQL has no BEGIN IMMEDIATE. A transaction-scoped advisory lock gives the
# same guarantee: one writer at a time, released automatically at commit or
# rollback, held across every task sharing the database.
WRITE_LOCK_KEY = 2006

# Errors that mean the store is unreachable rather than that a request is bad.
STORAGE_UNAVAILABLE = (sqlite3.OperationalError,) + ((psycopg.OperationalError,) if psycopg else ())


def database_url():
    url = os.environ.get("DATABASE_URL", "").strip()
    return url if url.startswith(("postgresql://", "postgres://")) else None


def dialect():
    return "postgresql" if database_url() else "sqlite"


class Row(tuple):
    """Readable by position or by column name, like sqlite3.Row."""

    def __new__(cls, values, names):
        row = super().__new__(cls, values)
        row._names = names
        return row

    def __getitem__(self, key):
        if isinstance(key, str):
            return super().__getitem__(self._names.index(key))
        return super().__getitem__(key)

    def keys(self):
        return list(self._names)


def _row_factory(cursor):
    names = tuple(column.name for column in cursor.description or ())
    return lambda values: Row(values, names)


class PostgresConnection:
    """A psycopg connection with the parts of the sqlite3 interface used here."""

    def __init__(self, url):
        self._conn = psycopg.connect(url, row_factory=_row_factory, connect_timeout=CONNECT_TIMEOUT_SECONDS)

    def execute(self, sql, params=()):
        return self._conn.execute(sql.replace("?", "%s"), params)

    def close(self):
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        if exc_type is None:
            self._conn.commit()
        else:
            self._conn.rollback()
        return False


def get_db_connection(path=None):
    """Open a connection to the review database."""
    url = database_url()
    if url:
        if psycopg is None:
            raise RuntimeError("DATABASE_URL is set but psycopg is not installed.")
        return PostgresConnection(url)
    selected = DB_PATH if path is None else Path(path)
    selected.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(selected, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def begin_write(conn):
    """Take the write lock before reading any state a write depends on."""
    if isinstance(conn, PostgresConnection):
        conn.execute("SELECT pg_advisory_xact_lock(?)", (WRITE_LOCK_KEY,))
    else:
        conn.execute("BEGIN IMMEDIATE")


def begin_read(conn):
    """Read every statement in this transaction from one snapshot.

    On PostgreSQL this must be the first statement on the connection.
    """
    if isinstance(conn, PostgresConnection):
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
    else:
        conn.execute("BEGIN")


def list_tables(conn):
    if isinstance(conn, PostgresConnection):
        rows = conn.execute("SELECT table_name FROM information_schema.tables "
                            "WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'")
    else:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    return {row[0] for row in rows}


def init_db():
    """Create the review schema if it does not exist."""
    with closing(get_db_connection()) as conn, conn:
        create_review_schema(conn)


def create_review_schema(conn):
    """Current-state review table shared by the API and the workspace."""
    conn.execute("""
            CREATE TABLE IF NOT EXISTS case_reviews (
                transaction_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                reviewer_id TEXT,
                notes TEXT,
                updated_at_utc TEXT NOT NULL
            )
        """)


def update_case_review(transaction_id: str, status: str, reviewer_id: str, notes: str):
    """Upsert a review decision and note for a case."""
    with closing(get_db_connection()) as conn, conn:
        write_review(conn, transaction_id, status, reviewer_id, notes,
                     datetime.now(timezone.utc).isoformat())


def write_review(conn, transaction_id, status, reviewer_id, notes, updated_at_utc):
    """Write inside the caller's transaction, alongside any history rows."""
    conn.execute("""
            INSERT INTO case_reviews (transaction_id, status, reviewer_id, notes, updated_at_utc)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(transaction_id) DO UPDATE SET
                status=excluded.status,
                reviewer_id=excluded.reviewer_id,
                notes=excluded.notes,
                updated_at_utc=excluded.updated_at_utc
        """, (transaction_id, status, reviewer_id, notes, updated_at_utc))


def get_case_review(transaction_id: str):
    """Current review status and notes for a case, or None."""
    with closing(get_db_connection()) as conn, conn:
        row = conn.execute(
            "SELECT * FROM case_reviews WHERE transaction_id = ?",
            (transaction_id,)
        ).fetchone()
        return dict(row) if row else None


if __name__ == "__main__":
    init_db()
    print(f"Initialised review database ({dialect()})")
