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
        self.enterContext(patch.dict(os.environ, {"DATABASE_URL": TEST_URL}))
        import database
        from local_review_demo import prepare_case, Conflict
        from workspace_store import WorkspaceStore
        self.database, self.Conflict, self.Store = database, Conflict, WorkspaceStore
        self.case = prepare_case(ROOT / "data/synthetic/local-review-case.json", None, "fixture")
        self.case_id = self.case["transaction_id"]
        with closing(database.get_db_connection()) as conn, conn:
            conn.execute("DROP TABLE IF EXISTS workspace_investigations, workspace_queue, workspace_events, workspace_reviews, "
                         "workspace_cases, workspace_meta, case_reviews CASCADE")

    def store(self):
        # The path argument is ignored in PostgreSQL mode.
        return self.Store("unused.sqlite", self.case)

    def test_dialect_is_postgresql(self):
        self.assertEqual(self.database.dialect(), "postgresql")

    def test_current_state_projection_upserts(self):
        self.database.init_db()
        self.assertIsNone(self.database.get_case_review("004"))
        for status, reviewer, note in (("escalated", "analyst-a", "First note"),
                                       ("closed_no_action", "analyst-b", "Second note")):
            with closing(self.database.get_db_connection()) as conn, conn:
                self.database.write_review(conn, "004", status, reviewer, note, "2026-01-01T00:00:00+00:00")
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

    def received(self, tid, dt, score, card1="1234", amount="25.00"):
        import copy, json
        import case_builder
        template = json.loads((ROOT / "src/models/scoring-model-v3/synthetic-request.json").read_text(encoding="utf-8"))[0]
        transaction = copy.deepcopy(template["transaction"])
        transaction.update(card1=card1, TransactionAmt=amount)
        record = {"TransactionID": tid, "TransactionDT": dt, "transaction": transaction, "identity": None}
        return record, {**case_builder.fixture_result(tid), "fraud_score": score}

    def test_received_transactions_are_queued_by_score(self):
        store = self.store()
        results = store.ingest([self.received("3000001", 1000.0, 0.15), self.received("3000002", 5000.0, 0.91)])
        self.assertEqual([r["status"] for r in results], ["created", "created"])
        queue = store.list_cases()
        self.assertEqual([q["transaction_id"] for q in queue], ["3000002", self.case_id, "3000001"])
        history = store.get_case("3000002")["evidence"]["prior_card1_history"]["facts"]
        self.assertEqual((history["card1_prior_24h_count"], history["card1_prior_24h_amount_sum"]), (1, 25.0))

    def test_concurrent_ingestion_of_the_same_transaction_stores_it_once(self):
        stores = [self.store() for _ in range(4)]
        item = self.received("3000001", 1000.0, 0.5)
        with ThreadPoolExecutor(8) as pool:
            outcomes = list(pool.map(lambda n: stores[n % 4].ingest([item])[0]["status"], range(8)))
        self.assertEqual(outcomes.count("created"), 1)
        self.assertEqual(outcomes.count("duplicate"), 7)
        self.assertEqual(sum(q["transaction_id"] == "3000001" for q in stores[0].list_cases()), 1)

    def test_version_1_database_upgrades_in_place(self):
        from local_review_demo import canonical, hash_value
        with closing(self.database.get_db_connection()) as conn, conn:
            conn.execute("CREATE TABLE workspace_meta (version INTEGER PRIMARY KEY)")
            conn.execute("INSERT INTO workspace_meta VALUES (1)")
            self.database.create_review_schema(conn)
            conn.execute("CREATE TABLE workspace_cases (id TEXT PRIMARY KEY, snapshot TEXT NOT NULL, "
                         "fingerprint TEXT NOT NULL, status TEXT NOT NULL, revision INTEGER NOT NULL)")
            conn.execute("CREATE TABLE workspace_reviews (case_id TEXT NOT NULL REFERENCES workspace_cases(id), "
                         "revision INTEGER NOT NULL, status TEXT NOT NULL, note TEXT NOT NULL, actor TEXT NOT NULL, "
                         "created_utc TEXT NOT NULL, request_id TEXT NOT NULL, request_json TEXT NOT NULL, "
                         "PRIMARY KEY(case_id, revision), UNIQUE(case_id, request_id))")
            conn.execute("INSERT INTO workspace_cases VALUES (?,?,?,?,?)",
                         (self.case_id, canonical(self.case), hash_value(self.case), "escalated", 1))
            conn.execute("INSERT INTO workspace_reviews VALUES (?,?,?,?,?,?,?,?)",
                         (self.case_id, 1, "escalated", "Before the upgrade.", "local-demo-analyst",
                          "2026-09-26T13:00:00+00:00", str(uuid.uuid4()), "{}"))
        store = self.store()
        with closing(self.database.get_db_connection()) as conn:
            self.assertEqual(conn.execute("SELECT version FROM workspace_meta").fetchone()[0], 3)
        self.assertEqual([(q["transaction_id"], q["review_status"]) for q in store.list_cases()],
                         [(self.case_id, "escalated")])
        self.assertEqual(store.get_case(self.case_id)["review"]["history"][0]["note"], "Before the upgrade.")

    def test_workspace_health_reports_postgresql(self):
        from fastapi.testclient import TestClient
        import api
        app = api.create_workspace_app(scoring="fixture", database_path=Path("unused.sqlite"))
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            body = client.get("/health").json()
        self.assertEqual((body["status"], body["storage"]), ("ready", "postgresql"))


if __name__ == "__main__":
    unittest.main()
