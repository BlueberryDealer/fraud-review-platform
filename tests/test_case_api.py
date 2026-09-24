"""Automated functional tests for review database, case APIs, and analyst updates."""

import csv
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT / "src"))

import api
import database
import investigation_tools as tools
from test_case_summary import make_store


class DatabaseAndApiTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.test_dir = Path(self.temporary.name)

        # 1. Setup isolated database path
        self.db_path = self.test_dir / "analyst_reviews.sqlite"
        self.enterContext(patch.object(database, "DB_PATH", self.db_path))

        # 2. Setup synthetic evidence store using project fixture
        self.store_path = make_store(self.test_dir / "investigation-context-v1")
        self.enterContext(patch.object(api, "STORE_PATH", self.store_path))

        # 3. Setup synthetic review queue CSV
        self.queue_dir = self.test_dir / "validation-review-v3"
        self.queue_dir.mkdir(parents=True)
        self.queue_csv = self.queue_dir / "review_queue.csv"
        self.enterContext(patch.object(api, "QUEUE_CSV_PATH", self.queue_csv))

        # Seed review queue matching transaction IDs present in make_store fixture
        with self.queue_csv.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(["TransactionID", "rank", "fraud_score", "model_version"])
            writer.writerow(["003", "1", "0.9542", "synthetic-v3"])
            writer.writerow(["004", "2", "0.8911", "synthetic-v3"])

        # Enter the lifespan so startup creates the isolated database schema.
        # unittest cleanups close the client before restoring paths/removing files.
        self.client = self.enterContext(TestClient(api.app))

    def test_startup_initializes_isolated_review_database(self):
        # No explicit init_db: the real application startup must have run.
        self.assertTrue(self.db_path.is_file())
        self.assertIsNone(database.get_case_review("004"))

    def test_database_operations_close_connections_on_success_and_error(self):
        opened = []
        original_connect = database.get_db_connection

        def capture_connection():
            conn = original_connect()
            opened.append(conn)
            # Ensure cleanup even if this regression test discovers a leak.
            self.addCleanup(conn.close)
            return conn

        with patch.object(database, "get_db_connection", side_effect=capture_connection):
            database.init_db()
            database.update_case_review("004", "escalated", "test-analyst", "Original note")
            self.assertEqual(database.get_case_review("004")["status"], "escalated")
            with self.assertRaises(sqlite3.IntegrityError):
                database.update_case_review("004", None, "test-analyst", "Must fail")
            self.assertEqual(database.get_case_review("004")["notes"], "Original note")

        self.assertEqual(len(opened), 5)
        for conn in opened:
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")

    def test_database_init_and_review_upsert(self):
        database.init_db()
        self.assertTrue(self.db_path.is_file())

        # Insert initial review
        database.update_case_review(
            transaction_id="004",
            status="escalated",
            reviewer_id="Derrick",
            notes="Card velocity elevated; escalating to L2.",
        )
        record = database.get_case_review("004")
        self.assertIsNotNone(record)
        self.assertEqual(record["transaction_id"], "004")
        self.assertEqual(record["status"], "escalated")
        self.assertEqual(record["reviewer_id"], "Derrick")
        self.assertIn("escalating", record["notes"])

        # Upsert: update the same case
        database.update_case_review(
            transaction_id="004",
            status="approved",
            reviewer_id="Derrick",
            notes="Customer confirmed transaction.",
        )
        updated = database.get_case_review("004")
        self.assertEqual(updated["status"], "approved")
        self.assertIn("confirmed", updated["notes"])

    def test_api_get_queue_enrichment(self):
        # Pre-seed a review for case 003
        database.update_case_review(
            transaction_id="003",
            status="declined",
            reviewer_id="Derrick",
            notes="Known fraudulent card pattern.",
        )

        response = self.client.get("/api/queue")
        self.assertEqual(response.status_code, 200)
        data = response.json()["queue"]
        self.assertEqual(len(data), 2)

        case_003 = next(item for item in data if item["TransactionID"] == "003")
        case_004 = next(item for item in data if item["TransactionID"] == "004")

        self.assertEqual(case_003["review_status"], "declined")
        self.assertEqual(case_004["review_status"], "pending")

    def test_api_get_case_details(self):
        database.update_case_review(
            transaction_id="004",
            status="escalated",
            reviewer_id="Derrick",
            notes="Prior history flagged.",
        )

        response = self.client.get("/api/cases/004")
        self.assertEqual(response.status_code, 200)
        body = response.json()

        self.assertEqual(body["transaction_id"], "004")
        self.assertIn("evidence", body)
        self.assertEqual(
            body["evidence"]["transaction_facts"]["facts"]["TransactionAmt"],
            "50.00",
        )
        self.assertEqual(body["review"]["status"], "escalated")

    def test_api_get_case_not_found(self):
        response = self.client.get("/api/cases/nonexistent_id")
        self.assertEqual(response.status_code, 404)

    def test_api_post_review_validation(self):
        # Valid review submission
        payload = {
            "status": "needs_more_info",
            "reviewer_id": "Derrick",
            "notes": "Requesting merchant invoice.",
        }
        response = self.client.post("/api/cases/004/review", json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["transaction_id"], "004")

        # Invalid status validation failure
        bad_payload = {
            "status": "auto_blocked",
            "reviewer_id": "Derrick",
            "notes": "Invalid action code.",
        }
        bad_response = self.client.post("/api/cases/004/review", json=bad_payload)
        self.assertEqual(bad_response.status_code, 400)
        self.assertIn("Status must be one of", bad_response.json()["detail"])


if __name__ == "__main__":
    unittest.main()