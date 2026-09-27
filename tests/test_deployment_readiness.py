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


    def test_badge_names_the_storage_in_use(self):
        with TestClient(self.app(), base_url=BASE) as client:
            self.assertIn("Local SQLite", client.get("/").text)
            # Fake PostgreSQL only for the page request, after SQLite startup.
            with patch("database.dialect", return_value="postgresql"):
                page = client.get("/").text
        self.assertIn("Shared PostgreSQL", page)
        self.assertNotIn("Local", page.split("fr-tag")[1][:40])

    def test_session_describes_a_shared_account_not_a_local_user(self):
        with TestClient(self.app(), base_url=BASE) as client:
            session = client.get("/api/session").json()
        self.assertEqual(session["authentication"], "shared_demo_account")
        self.assertEqual(session["account_note"], "shared demo account")

    def test_request_ids_do_not_need_a_secure_context(self):
        # crypto.randomUUID exists only on HTTPS or localhost pages; over plain
        # HTTP the save handler must fall back to crypto.getRandomValues.
        script = (ROOT / "src/local_review_assets/app.js").read_text(encoding="utf-8")
        self.assertIn("request_id:newRequestId()", script)
        self.assertIn("crypto.getRandomValues", script)
        self.assertEqual(script.count("crypto.randomUUID()"), 1)
        self.assertIn("if(typeof crypto.randomUUID==='function')return crypto.randomUUID();", script)


    def test_server_keeps_idle_connections_longer_than_the_load_balancer(self):
        import run_container_workspace as launcher
        captured = {}

        class FakeServer:
            started = True

            def __init__(self, config):
                captured["config"] = config

            def run(self):
                pass

        with patch.object(launcher, "create_workspace_app", return_value=object()), \
                patch.object(launcher.uvicorn, "Server", FakeServer):
            self.assertEqual(launcher.main(), 0)
        load_balancer_idle_timeout = 60
        self.assertGreater(captured["config"].timeout_keep_alive, load_balancer_idle_timeout)

    def test_database_connection_attempts_are_short(self):
        import database
        calls = {}

        def fake_connect(url, **kwargs):
            calls.update(kwargs)
            return object()

        fake_psycopg = type("FakePsycopg", (), {"connect": staticmethod(fake_connect)})
        with patch.object(database, "psycopg", fake_psycopg):
            database.PostgresConnection("postgresql://reviewer@db.invalid/reviews")
        self.assertEqual(calls["connect_timeout"], 2)


    def test_image_contains_every_module_either_service_imports(self):
        # Source files reach the image only if the default-deny .dockerignore allows
        # them into the build and the Dockerfile copies them; a new module needs both.
        import ast
        import re
        copied = set(re.findall(r"src/([A-Za-z_]+\.py)", (ROOT / "Dockerfile.workspace").read_text(encoding="utf-8")))
        allowed = set(re.findall(r"^!src/([A-Za-z_]+\.py)$",
                                 (ROOT / "Dockerfile.workspace.dockerignore").read_text(encoding="utf-8"), re.M))
        local = {path.stem for path in (ROOT / "src").glob("*.py")}
        needed, pending = set(), ["run_container_workspace", "run_agent_worker"]
        while pending:
            module = pending.pop()
            if module in needed:
                continue
            needed.add(module)
            tree = ast.parse((ROOT / "src" / f"{module}.py").read_text(encoding="utf-8"))
            for item in ast.walk(tree):
                if isinstance(item, ast.Import):
                    names = [alias.name for alias in item.names]
                elif isinstance(item, ast.ImportFrom) and item.module:
                    names = [item.module]
                else:
                    continue
                pending.extend(name.split(".")[0] for name in names if name.split(".")[0] in local)
        self.assertEqual(sorted(f"{module}.py" for module in needed if f"{module}.py" not in copied), [],
                         "missing from the Dockerfile COPY list")
        self.assertEqual(sorted(f"{module}.py" for module in needed if f"{module}.py" not in allowed), [],
                         "not allowed into the build by Dockerfile.workspace.dockerignore")


if __name__ == "__main__":
    unittest.main()
