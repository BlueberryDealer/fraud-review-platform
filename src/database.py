"""Database and schema for analyst review notes and status updates."""

import sqlite3
from contextlib import closing
from pathlib import Path
from datetime import datetime, timezone

DB_PATH = Path("data/processed/analyst_reviews.sqlite")

def get_db_connection(path=None):
    """Establish a connection to the read-write reviews database."""
    selected = DB_PATH if path is None else Path(path)
    selected.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(selected, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    """Initialize the schema for storing notes and status updates."""
    # The connection context commits/rolls back; closing releases the file handle.
    with closing(get_db_connection()) as conn, conn:
        create_review_schema(conn)

def create_review_schema(conn):
    """Shared schema used by the original API and integrated workspace."""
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
    """Upsert a review decision and note for a specific case."""
    with closing(get_db_connection()) as conn, conn:
        write_review(conn, transaction_id, status, reviewer_id, notes,
                     datetime.now(timezone.utc).isoformat())

def write_review(conn, transaction_id, status, reviewer_id, notes, updated_at_utc):
    """Write inside the caller's transaction, including workspace history writes."""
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
    """Retrieve the current review status and notes for a case."""
    with closing(get_db_connection()) as conn, conn:
        row = conn.execute(
            "SELECT * FROM case_reviews WHERE transaction_id = ?", 
            (transaction_id,)
        ).fetchone()
        return dict(row) if row else None

if __name__ == "__main__":
    init_db()
    print(f"Initialized review database at {DB_PATH}")