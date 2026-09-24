"""Cross-instance write tokens and database-independent liveness, without AWS."""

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
import analyst_workspace

BASE = "http://127.0.0.1:8765"
CASE = "demo-transaction-001"
TOKEN = "deployment-test-token-not-a-real-secret"


class DeploymentReadinessTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ))
        for name in ("DATABASE_URL", "WORKSPACE_WRITE_TOKEN", "ALLOWED_HOSTS", "ALLOWED_ORIGINS"):
            os.environ.pop(name, None)
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(self.tmp) / "reviews.sqlite"

    def client(self):
        app = analyst_workspace.create_workspace_app(scoring="fixture", database_path=self.path)
        return TestClient(app, base_url=BASE)

    def test_token_from_first_instance_can_save_on_second_and_survives_restart(self):
        os.environ["WORKSPACE_WRITE_TOKEN"] = TOKEN
        with self.client() as first, self.client() as second:
            token = first.get("/api/session").json()["write_token"]
            payload = {"status": "in_review", "note": "Saved on the other instance",
                       "expected_revision": 0, "request_id": str(uuid.uuid4())}
            route = f"/api/cases/{CASE}/reviews"
            for headers in ({}, {"X-Review-Token": "wrong-token"}):
                self.assertEqual(second.post(route, json=payload, headers=headers).status_code, 403)
            response = second.post(route, json=payload, headers={"X-Review-Token": token})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(first.get(f"/api/cases/{CASE}").json()["review"]["revision"], 1)
        with self.client() as restarted:
            self.assertEqual(restarted.get("/api/session").json()["write_token"], token)
            self.assertEqual(restarted.get(f"/api/cases/{CASE}").json()["review"]["revision"], 1)

    def test_local_token_rotates_when_shared_token_is_absent(self):
        with self.client() as first:
            token = first.get("/api/session").json()["write_token"]
        with self.client() as restarted:
            self.assertNotEqual(restarted.get("/api/session").json()["write_token"], token)

    def test_configured_load_balancer_host_and_origin_allow_review_writes(self):
        os.environ["ALLOWED_HOSTS"] = "workspace.example"
        os.environ["ALLOWED_ORIGINS"] = "https://workspace.example"
        os.environ["WORKSPACE_WRITE_TOKEN"] = TOKEN
        with self.client() as client:
            headers = {"Host": "workspace.example", "Origin": "https://workspace.example",
                       "X-Review-Token": TOKEN}
            payload = {"status": "in_review", "note": "Through configured origin",
                       "expected_revision": 0, "request_id": str(uuid.uuid4())}
            route = f"/api/cases/{CASE}/reviews"
            self.assertEqual(client.get("/", headers=headers).status_code, 200)
            self.assertEqual(client.post(route, json=payload, headers={
                **headers, "Origin": "https://untrusted.example"}).status_code, 403)
            self.assertEqual(client.post(route, json=payload, headers=headers).status_code, 200)

    def test_postgres_requires_shared_token_before_creating_store(self):
        os.environ["DATABASE_URL"] = "postgresql://unused.invalid/reviews"
        with patch.object(analyst_workspace, "WorkspaceStore") as store:
            with self.assertRaisesRegex(ValueError, "WORKSPACE_WRITE_TOKEN is required"):
                with self.client():
                    pass
            store.assert_not_called()

    def test_invalid_configured_tokens_fail_without_creating_state(self):
        for token in ("", "short", "x" * 257, " " + "x" * 32, "x" * 32 + "\n", "é" * 32):
            with self.subTest(length=len(token)):
                os.environ["WORKSPACE_WRITE_TOKEN"] = token
                with self.assertRaisesRegex(ValueError, "WORKSPACE_WRITE_TOKEN must"):
                    with self.client():
                        pass
                self.assertFalse(self.path.exists())

    def test_liveness_stays_healthy_during_storage_failure_and_readiness_recovers(self):
        with self.client() as client:
            headers = {"Host": "10.0.1.42:8765"}
            with patch.object(client.app.state.store, "get_case",
                              side_effect=sqlite3.OperationalError("Simulated outage")) as query:
                live = client.get("/livez", headers=headers)
                self.assertEqual((live.status_code, live.json()), (200, {"status": "alive"}))
                query.assert_not_called()
                self.assertEqual(client.get("/health", headers=headers).status_code, 503)
            self.assertEqual(client.get("/health", headers=headers).status_code, 200)
            self.assertEqual(client.get("/api/session", headers=headers).status_code, 400)
            self.assertEqual(client.post("/livez").status_code, 405)


if __name__ == "__main__":
    unittest.main()
