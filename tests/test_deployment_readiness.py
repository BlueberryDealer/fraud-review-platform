"""Behaviour the service needs when several tasks run behind a load balancer."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import api

BASE = "http://127.0.0.1:8765"


class DeploymentReadinessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())

    def app(self, name="reviews.sqlite"):
        return api.create_workspace_app(scoring="fixture", database_path=Path(self.tmp) / name)

    def test_livez_does_not_depend_on_the_database(self):
        with TestClient(self.app(), base_url=BASE) as client:
            store = client.app.state.store
            with patch.object(store, "get_case", side_effect=RuntimeError("database unavailable")):
                self.assertEqual(client.get("/livez").status_code, 200)
                self.assertNotEqual(client.get("/health").status_code, 200)

    def test_health_endpoints_accept_a_task_ip_host(self):
        with TestClient(self.app(), base_url=BASE) as client:
            for path in ("/livez", "/health"):
                self.assertEqual(client.get(path, headers={"Host": "10.0.1.23:8765"}).status_code, 200)
            self.assertEqual(client.get("/api/session", headers={"Host": "10.0.1.23:8765"}).status_code, 400)

    def test_shared_write_token_is_accepted_by_every_task(self):
        token = "t" * 40
        with patch.dict(os.environ, {"WORKSPACE_WRITE_TOKEN": token}):
            with TestClient(self.app(), base_url=BASE) as task_a, TestClient(self.app(), base_url=BASE) as task_b:
                issued = task_a.get("/api/session").json()["write_token"]
                self.assertEqual(issued, task_b.get("/api/session").json()["write_token"])
                case = task_b.get("/api/cases").json()[0]["transaction_id"]
                body = {"status": "in_review", "note": "Saved through the other task.",
                        "expected_revision": 0, "request_id": str(uuid.uuid4())}
                saved = task_b.post(f"/api/cases/{case}/reviews", json=body,
                                    headers={"X-Review-Token": issued, "Origin": BASE})
                self.assertEqual(saved.status_code, 200)

    def test_short_shared_write_token_is_refused(self):
        with patch.dict(os.environ, {"WORKSPACE_WRITE_TOKEN": "too-short"}):
            with self.assertRaises(ValueError):
                with TestClient(self.app(), base_url=BASE):
                    pass

    def test_without_shared_token_each_process_issues_its_own(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WORKSPACE_WRITE_TOKEN", None)
            with TestClient(self.app("a.sqlite"), base_url=BASE) as a, TestClient(self.app("b.sqlite"), base_url=BASE) as b:
                self.assertNotEqual(a.get("/api/session").json()["write_token"],
                                    b.get("/api/session").json()["write_token"])


if __name__ == "__main__":
    unittest.main()
