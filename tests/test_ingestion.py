"""Received transactions are scored, queued and reviewable; old databases upgrade in place."""

from contextlib import closing
import copy
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import api
import case_builder
import local_review_demo
import workspace_store

BASE = "http://127.0.0.1:8765"
KEY = "k" * 40
TEMPLATE = json.loads((ROOT / "src/models/scoring-model-v3/synthetic-request.json").read_text(encoding="utf-8"))[0]


def record(tid, dt, card1="1234", amount="25.00", identity=None):
    transaction = copy.deepcopy(TEMPLATE["transaction"])
    transaction.update(card1=card1, TransactionAmt=amount)
    return {"TransactionID": tid, "TransactionDT": dt, "transaction": transaction, "identity": identity}


class IngestionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.enterContext(patch.dict(os.environ, {"INGEST_KEY": KEY}))

    def client(self, scoring="fixture"):
        app = api.create_workspace_app(scoring=scoring, database_path=Path(self.directory.name) / "reviews.sqlite")
        return self.enterContext(TestClient(app, base_url=BASE))

    def send(self, client, records, key=KEY):
        headers = {"Content-Type": "application/json"}
        if key is not None:
            headers["X-Ingest-Key"] = key
        return client.post("/api/transactions", headers=headers, json={"transactions": records})

    def test_received_transactions_join_the_queue_beside_the_demo_case(self):
        c = self.client()
        response = self.send(c, [record("3000001", 1000.0), record("3000002", 5000.0)])
        self.assertEqual(response.status_code, 200)
        self.assertEqual([r["status"] for r in response.json()["results"]], ["created", "created"])
        queue = c.get("/api/cases").json()
        self.assertEqual({q["transaction_id"] for q in queue}, {"3000001", "3000002", "demo-transaction-001"})
        received = next(q for q in queue if q["transaction_id"] == "3000002")
        self.assertEqual((received["source"], received["amount"], received["review_status"]),
                         ("received", "25.00", "awaiting_review"))

    def test_evidence_counts_only_earlier_transactions_on_the_same_card_within_a_day(self):
        c = self.client()
        self.send(c, [record("3000001", 1_000.0, card1="1234", amount="25.00"),
                      record("3000002", 2_000.0, card1="9999", amount="80.00"),
                      record("3000004", 200_000.0, card1="1234", amount="10.00")])
        self.send(c, [record("3000003", 5_000.0, card1="1234", amount="99.50")])
        history = c.get("/api/cases/3000003").json()["evidence"]["prior_card1_history"]["facts"]
        self.assertEqual(history["card1_prior_24h_count"], 1)
        self.assertEqual(history["card1_prior_24h_amount_sum"], 25.0)
        later = c.get("/api/cases/3000004").json()["evidence"]["prior_card1_history"]["facts"]
        self.assertEqual(later["card1_prior_24h_count"], 0)

    def test_batch_is_processed_in_transaction_time_order(self):
        c = self.client()
        self.send(c, [record("3000009", 9_000.0), record("3000008", 8_000.0)])
        history = c.get("/api/cases/3000009").json()["evidence"]["prior_card1_history"]["facts"]
        self.assertEqual(history["card1_prior_24h_count"], 1)

    def test_identical_resend_is_a_duplicate_and_a_changed_one_is_refused(self):
        c = self.client()
        self.send(c, [record("3000001", 1000.0)])
        again = self.send(c, [record("3000001", 1000.0)])
        self.assertEqual(again.json()["results"][0]["status"], "duplicate")
        changed = self.send(c, [record("3000005", 1500.0), record("3000001", 1000.0, amount="30.00")])
        self.assertEqual(changed.status_code, 409)
        self.assertNotIn("3000005", {q["transaction_id"] for q in c.get("/api/cases").json()},
                         "a refused request must store nothing")

    def test_received_case_can_be_reviewed(self):
        c = self.client()
        self.send(c, [record("3000001", 1000.0)])
        token = c.get("/api/session").json()["write_token"]
        saved = c.post("/api/cases/3000001/reviews", headers={"X-Review-Token": token, "Origin": BASE},
                       json={"status": "escalated", "note": "Unusual amount for this card.",
                             "expected_revision": 0, "request_id": str(uuid.uuid4())})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["case"]["review"]["revision"], 1)
        self.assertEqual(next(q for q in c.get("/api/cases").json() if q["transaction_id"] == "3000001")["review_status"],
                         "escalated")

    def test_requests_are_checked_before_anything_is_stored(self):
        c = self.client()
        cases = [
            (self.send(c, [record("3000001", 1000.0)], key=None), 403),
            (self.send(c, [record("3000001", 1000.0)], key="w" * 40), 403),
            (self.send(c, []), 400),
            (self.send(c, [record(str(3_000_000 + n), float(n)) for n in range(51)]), 400),
            (self.send(c, [record("demo-transaction-001", 1000.0)]), 400),
            (self.send(c, [record("3000001", -5.0)]), 400),
            (self.send(c, [{**record("3000001", 1000.0), "isFraud": 1}]), 400),
            (self.send(c, [record("3000001", 1000.0), record("3000001", 1000.0)]), 400),
            (c.post("/api/transactions", headers={"X-Ingest-Key": KEY, "Content-Type": "text/plain"}, content=b"x"), 415),
        ]
        self.assertEqual([r.status_code for r, _ in cases], [expected for _, expected in cases])
        self.assertEqual(len(c.get("/api/cases").json()), 1)

    def test_ingestion_is_off_without_a_key(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("INGEST_KEY")
            c = self.client()
            self.assertEqual(self.send(c, [record("3000001", 1000.0)]).status_code, 404)

    def test_a_short_ingest_key_is_refused_at_startup(self):
        with patch.dict(os.environ, {"INGEST_KEY": "short"}):
            with self.assertRaises(ValueError):
                self.client()

    def test_the_real_model_scores_received_transactions(self):
        c = self.client(scoring="model")
        result = self.send(c, [record("3000001", 1000.0)]).json()["results"][0]
        case = c.get("/api/cases/3000001").json()
        self.assertTrue(case["scoring"]["model_executed"])
        self.assertEqual(case["scoring"]["source"], "verified_v3_model")
        self.assertEqual(result["fraud_score"], case["scoring"]["fraud_score"])
        self.assertNotEqual(result["fraud_score"], case_builder.FIXTURE_SCORE)

    def test_identity_records_reach_the_evidence(self):
        c = self.client()
        rules = json.loads((ROOT / "src/models/scoring-model-v3/preprocessing.json").read_text(encoding="utf-8"))
        identity = dict.fromkeys(rules["source_columns"]["identity"])
        identity.update(DeviceType="mobile", DeviceInfo="Example OS")
        self.send(c, [record("3000001", 1000.0, identity=identity)])
        facts = c.get("/api/cases/3000001").json()["evidence"]["transaction_facts"]["facts"]
        self.assertEqual((facts["identity_record_present"], facts["DeviceType"]), (True, "mobile"))


class UpgradeTests(unittest.TestCase):
    def test_version_1_database_upgrades_and_keeps_its_reviews(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "reviews.sqlite"
            case = local_review_demo.prepare_case(ROOT / "data/synthetic/local-review-case.json",
                                                  ROOT / "src/models/scoring-model-v3", "fixture")
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute("CREATE TABLE workspace_meta (version INTEGER PRIMARY KEY)")
                conn.execute("INSERT INTO workspace_meta VALUES (1)")
                conn.execute("CREATE TABLE case_reviews (transaction_id TEXT PRIMARY KEY, status TEXT NOT NULL, "
                             "reviewer_id TEXT, notes TEXT, updated_at_utc TEXT NOT NULL)")
                conn.execute("CREATE TABLE workspace_cases (id TEXT PRIMARY KEY, snapshot TEXT NOT NULL, "
                             "fingerprint TEXT NOT NULL, status TEXT NOT NULL, revision INTEGER NOT NULL)")
                conn.execute("CREATE TABLE workspace_reviews (case_id TEXT NOT NULL REFERENCES workspace_cases(id), "
                             "revision INTEGER NOT NULL, status TEXT NOT NULL, note TEXT NOT NULL, actor TEXT NOT NULL, "
                             "created_utc TEXT NOT NULL, request_id TEXT NOT NULL, request_json TEXT NOT NULL, "
                             "PRIMARY KEY(case_id, revision), UNIQUE(case_id, request_id))")
                conn.execute("INSERT INTO workspace_cases VALUES (?,?,?,?,?)",
                             (case["transaction_id"], local_review_demo.canonical(case),
                              local_review_demo.hash_value(case), "closed_no_action", 1))
                conn.execute("INSERT INTO workspace_reviews VALUES (?,?,?,?,?,?,?,?)",
                             (case["transaction_id"], 1, "closed_no_action", "Reviewed before the upgrade.",
                              "local-demo-analyst", "2026-09-26T13:00:00+00:00", str(uuid.uuid4()), "{}"))
            app = api.create_workspace_app(scoring="fixture", database_path=path)
            with TestClient(app, base_url=BASE) as c:
                queue = c.get("/api/cases").json()
                detail = c.get(f"/api/cases/{case['transaction_id']}").json()
            with closing(sqlite3.connect(path)) as conn:
                version = conn.execute("SELECT version FROM workspace_meta").fetchone()[0]
        self.assertEqual(version, workspace_store.SCHEMA_VERSION)
        self.assertEqual([(q["transaction_id"], q["source"], q["review_status"]) for q in queue],
                         [(case["transaction_id"], "synthetic", "closed_no_action")])
        self.assertEqual(detail["review"]["history"][0]["note"], "Reviewed before the upgrade.")

    def test_version_2_database_gains_investigations_and_keeps_everything(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "reviews.sqlite"
            with patch.dict(os.environ, {"INGEST_KEY": KEY}):
                app = api.create_workspace_app(scoring="fixture", database_path=path)
                with TestClient(app, base_url=BASE) as c:
                    c.post("/api/transactions", headers={"X-Ingest-Key": KEY},
                           json={"transactions": [record("3000001", 1000.0)]})
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute("DROP TABLE workspace_investigations")
                conn.execute("UPDATE workspace_meta SET version=2")
            with TestClient(api.create_workspace_app(scoring="fixture", database_path=path), base_url=BASE) as c:
                queue = c.get("/api/cases").json()
                detail = c.get("/api/cases/3000001").json()
            with closing(sqlite3.connect(path)) as conn:
                version = conn.execute("SELECT version FROM workspace_meta").fetchone()[0]
        self.assertEqual(version, 3)
        self.assertEqual({q["transaction_id"] for q in queue}, {"3000001", "demo-transaction-001"})
        self.assertEqual(detail["investigation"], {"status": "not_requested"})


if __name__ == "__main__":
    unittest.main()
