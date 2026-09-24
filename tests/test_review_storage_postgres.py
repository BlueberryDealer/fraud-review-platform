"""Review storage against PostgreSQL, including two stores sharing one database.

Skipped unless TEST_DATABASE_URL points at a disposable PostgreSQL database.
Every test drops and recreates the review tables, so never point it at data
you want to keep.

    TEST_DATABASE_URL=postgresql://postgres@localhost:5432/reviews_test \
        python -m unittest discover -s tests -p test_review_storage_postgres.py -v
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

TEST_URL = os.environ.get("TEST_DATABASE_URL", "").strip()


def payload(revision=0, **changes):
    return {"status": "in_review", "note": "Review the available evidence.",
            "expected_revision": revision, "request_id": str(uuid.uuid4()), **changes}


@unittest.skipUnless(TEST_URL, "Set TEST_DATABASE_URL to run PostgreSQL storage tests.")
class PostgresStorageTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "DATABASE_URL": TEST_URL,
            "WORKSPACE_WRITE_TOKEN": "postgres-storage-test-token-not-a-real-secret",
        }))
        import database
        from local_review_demo import prepare_case, Conflict
        from workspace_store import WorkspaceStore
        self.database, self.Conflict, self.Store = database, Conflict, WorkspaceStore
        self.case = prepare_case(ROOT / "data/synthetic/local-review-case.json", None, "fixture")
        self.case_id = self.case["transaction_id"]
        with closing(database.get_db_connection()) as conn, conn:
            conn.execute("DROP TABLE IF EXISTS workspace_reviews, workspace_cases, "
                         "workspace_meta, case_reviews CASCADE")

    def store(self):
        # The path argument is ignored in PostgreSQL mode.
        return self.Store("unused.sqlite", self.case)

    def test_dialect_is_postgresql(self):
        self.assertEqual(self.database.dialect(), "postgresql")

    def test_legacy_review_functions(self):
        self.database.init_db()
        self.assertIsNone(self.database.get_case_review("004"))
        self.database.update_case_review("004", "escalated", "analyst-a", "First note")
        self.database.update_case_review("004", "closed_no_action", "analyst-b", "Second note")
        row = self.database.get_case_review("004")
        self.assertEqual((row["status"], row["reviewer_id"], row["notes"]),
                         ("closed_no_action", "analyst-b", "Second note"))

    def test_save_records_history_and_projection_together(self):
        store = self.store()
        result = store.save_review(self.case_id, payload(0, status="escalated", note="First"))
        self.assertFalse(result["replayed"])
        result = store.save_review(self.case_id, payload(1, status="closed_no_action", note="Second"))
        review = result["case"]["review"]
        self.assertEqual((review["status"], review["revision"]), ("closed_no_action", 2))
        self.assertEqual([h["revision"] for h in review["history"]], [2, 1])
        self.assertEqual(self.database.get_case_review(self.case_id)["notes"], "Second")

    def test_replayed_request_is_idempotent(self):
        store = self.store()
        first = payload(0)
        store.save_review(self.case_id, first)
        again = store.save_review(self.case_id, first)
        self.assertTrue(again["replayed"])
        self.assertEqual(again["case"]["review"]["revision"], 1)

    def test_reused_request_id_with_different_decision_is_rejected(self):
        store = self.store()
        first = payload(0)
        store.save_review(self.case_id, first)
        with self.assertRaises(self.Conflict):
            store.save_review(self.case_id, {**first, "note": "Different decision"})

    def test_stale_revision_is_rejected(self):
        store = self.store()
        store.save_review(self.case_id, payload(0))
        with self.assertRaises(self.Conflict):
            store.save_review(self.case_id, payload(0))

    def test_failed_write_leaves_no_partial_state(self):
        store = self.store()
        with patch.object(self.database, "write_review", side_effect=RuntimeError("forced failure")):
            with self.assertRaises(RuntimeError):
                store.save_review(self.case_id, payload(0))
        review = store.get_case(self.case_id)["review"]
        self.assertEqual((review["revision"], review["history"]), (0, []))
        self.assertIsNone(self.database.get_case_review(self.case_id))

    def test_two_stores_share_one_database(self):
        # Two service tasks behind a load balancer: a write through one is
        # immediately visible through the other.
        task_a, task_b = self.store(), self.store()
        task_a.save_review(self.case_id, payload(0, note="Written by task A"))
        seen = task_b.get_case(self.case_id)["review"]
        self.assertEqual((seen["revision"], seen["history"][0]["note"]), (1, "Written by task A"))
        task_b.save_review(self.case_id, payload(1, note="Written by task B"))
        self.assertEqual(task_a.get_case(self.case_id)["review"]["revision"], 2)

    def test_concurrent_writers_never_lose_or_duplicate_a_revision(self):
        stores = [self.store() for _ in range(4)]

        def attempt(index):
            store = stores[index % len(stores)]
            try:
                store.save_review(self.case_id, payload(0, note=f"Attempt {index}"))
                return "saved"
            except self.Conflict:
                return "conflict"

        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(attempt, range(16)))
        # Every attempt expected revision 0, so exactly one may succeed.
        self.assertEqual(outcomes.count("saved"), 1)
        self.assertEqual(outcomes.count("conflict"), 15)
        review = stores[0].get_case(self.case_id)["review"]
        self.assertEqual((review["revision"], len(review["history"])), (1, 1))

    def test_restarted_store_rejects_a_changed_case(self):
        self.store().save_review(self.case_id, payload(0))
        changed = {**self.case, "tampered": True}
        with self.assertRaises(ValueError):
            self.Store("unused.sqlite", changed)

    def test_workspace_health_reports_postgresql(self):
        from fastapi.testclient import TestClient
        import api
        app = api.create_workspace_app(scoring="fixture", database_path=Path("unused.sqlite"))
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            body = client.get("/health").json()
        self.assertEqual((body["status"], body["storage"]), ("ready", "postgresql"))


if __name__ == "__main__":
    unittest.main()
