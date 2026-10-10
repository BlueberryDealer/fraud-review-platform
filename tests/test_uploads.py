"""Signed-in analysts upload a file of transactions from the workspace."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
import api
from test_investigation import FakeQueue

BASE = "http://127.0.0.1:8765"
SAMPLE = ROOT / "data/sample-transactions.json"


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.enterContext(patch.dict(os.environ, {}, clear=False))
        os.environ.pop("INGEST_KEY", None)

    def client(self, scoring="fixture", queue=None):
        app = api.create_workspace_app(scoring=scoring, database_path=Path(self.directory.name) / "r.sqlite",
                                       investigation_queue=queue)
        c = self.enterContext(TestClient(app, base_url=BASE))
        return c, c.get("/api/session").json()["write_token"]

    def upload(self, c, token, body, origin=BASE):
        headers = {"Content-Type": "application/json", "X-Review-Token": token}
        if origin:
            headers["Origin"] = origin
        return c.post("/api/uploads", headers=headers, content=body)

    def test_the_sample_file_scores_two_high_one_medium_two_low_with_the_real_model(self):
        queue = FakeQueue()
        c, token = self.client("model", queue)
        reply = self.upload(c, token, SAMPLE.read_bytes())
        self.assertEqual(reply.status_code, 200, reply.text)
        bands = sorted(r["risk_band"] for r in reply.json()["results"])
        self.assertEqual(bands, ["High", "High", "Low", "Low", "Medium"])
        self.assertEqual(len(queue.sent), 2, "both High cases go to the AI agent")

    def test_the_same_file_can_be_uploaded_again_as_new_cases(self):
        c, token = self.client()
        first = self.upload(c, token, SAMPLE.read_bytes()).json()["results"]
        second = self.upload(c, token, SAMPLE.read_bytes()).json()["results"]
        ids = [r["transaction_id"] for r in first + second]
        self.assertEqual(len(set(ids)), 10)
        self.assertTrue(all(i.startswith("upload-") for i in ids))
        self.assertEqual({r["status"] for r in first + second}, {"created"})
        self.assertEqual(len(c.get("/api/cases").json()), 11)

    def test_uploads_need_the_session_token_and_the_pages_own_origin(self):
        c, token = self.client()
        body = SAMPLE.read_bytes()
        self.assertEqual(self.upload(c, "w" * 40, body).status_code, 403)
        self.assertEqual(self.upload(c, token, body, origin="https://evil.example").status_code, 403)
        self.assertEqual(len(c.get("/api/cases").json()), 1, "nothing stored")

    def test_invalid_files_are_rejected_and_store_nothing(self):
        c, token = self.client()
        sample = json.loads(SAMPLE.read_text())
        broken = json.loads(SAMPLE.read_text()); broken["transactions"][2]["TransactionDT"] = -1
        for body, expected in ((b"not json", 400), (json.dumps({"transactions": []}).encode(), 400),
                               (json.dumps({"rows": sample["transactions"]}).encode(), 400),
                               (json.dumps(broken).encode(), 400)):
            self.assertEqual(self.upload(c, token, body).status_code, expected)
        self.assertEqual(len(c.get("/api/cases").json()), 1)

    def test_uploads_work_even_when_machine_ingestion_is_off(self):
        c, token = self.client()
        self.assertEqual(c.post("/api/transactions", headers={"Content-Type": "application/json"},
                                content=SAMPLE.read_bytes()).status_code, 404)
        self.assertEqual(self.upload(c, token, SAMPLE.read_bytes()).status_code, 200)


if __name__ == "__main__":
    unittest.main()
