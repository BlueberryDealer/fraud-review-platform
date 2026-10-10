"""Integrated UI/API/storage tests with synthetic evidence and no paid calls."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from unittest.mock import Mock
from urllib.request import Request, urlopen
import uuid
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import api
import database
import analyst_workspace
from local_review_demo import prepare_case
from workspace_store import WorkspaceStore
BASE = "http://127.0.0.1:8765"
CASE = "demo-transaction-001"


def payload(revision=0, **changes):
    return {"status": "in_review", "note": "Review the available evidence.",
            "expected_revision": revision, "request_id": str(uuid.uuid4()), **changes}


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(self.tmp) / "reviews.sqlite"

    def client(self):
        return TestClient(api.create_workspace_app(scoring="fixture", database_path=self.db), base_url=BASE)

    def headers(self, client):
        return {"X-Review-Token": client.get("/api/session").json()["write_token"], "Origin": BASE}

    def test_ui_score_evidence_decision_and_reopen_after_app_restart(self):
        p = payload(note='<script>alert("test")</script> — literal note')
        with self.client() as c:
            self.assertEqual(c.get("/health").json()["backend"], "fastapi")
            page = c.get("/")
            self.assertEqual(page.status_code, 200)
            for text in ("Risk insights", "AI Agent report", "Local SQLite", "AI report not generated"):
                self.assertIn(text, page.text)
            self.assertNotIn("Model evaluation", page.text)
            for path in ("/app.js", "/app.css"):
                self.assertEqual(c.get(path).status_code, 200)
            before = c.get(f"/api/cases/{CASE}").json()
            self.assertFalse(before["scoring"]["model_executed"])
            self.assertFalse(before["llm_called"])
            self.assertEqual(before["risk_band"], "High")
            h = self.headers(c)
            saved = c.post(f"/api/cases/{CASE}/reviews", json=p, headers=h)
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(saved.json()["case"]["review"]["revision"], 1)
            with patch.object(database, "DB_PATH", self.db):
                projection = database.get_case_review(CASE)
                self.assertEqual(projection["notes"], p["note"])
                self.assertEqual(projection["reviewer_id"], "local-demo-analyst")
        with self.client() as c:
            after = c.get(f"/api/cases/{CASE}").json()
            self.assertEqual(after["review"]["history"][0]["note"], p["note"])
            self.assertEqual(after["review"]["revision"], 1)
            for key in ("scoring", "evidence", "summary"):
                self.assertEqual(before[key], after[key])
            self.assertEqual(c.post(f"/api/cases/{CASE}/reviews", json=payload(1), headers=h).status_code, 403)
            self.assertEqual(c.get("/api/cases").json()[0]["review_status"], "in_review")

    def test_duplicate_retry_stale_revision_and_changed_retry(self):
        with self.client() as c:
            h = self.headers(c)
            post = lambda p: c.post(f"/api/cases/{CASE}/reviews", json=p, headers=h)
            p = payload()
            self.assertEqual(post(p).status_code, 200)
            self.assertTrue(post(p).json()["replayed"])
            self.assertEqual(post({**p, "note": "Changed"}).status_code, 409)
            self.assertEqual(post(payload()).status_code, 409)
            self.assertEqual(post(payload(1, status="escalated")).status_code, 200)
            history = c.get(f"/api/cases/{CASE}").json()["review"]["history"]
            self.assertEqual([h["revision"] for h in history], [2, 1])

    def test_closed_case_only_accepts_a_reopen(self):
        with self.client() as c:
            h = self.headers(c)
            post = lambda p: c.post(f"/api/cases/{CASE}/reviews", json=p, headers=h)
            self.assertEqual(post(payload(status="closed_no_action", note="No fraud found.")).status_code, 200)
            for status in ("closed_no_action", "escalated", "needs_information"):
                refused = post(payload(1, status=status, note="Another note."))
                self.assertEqual(refused.status_code, 409)
                self.assertIn("closed", refused.json()["error"])
            self.assertEqual(c.get(f"/api/cases/{CASE}").json()["review"]["revision"], 1)
            reopened = post(payload(1, status="in_review", note="New evidence arrived."))
            self.assertEqual(reopened.status_code, 200, reopened.text)
            self.assertEqual(post(payload(2, status="escalated")).status_code, 200)
            history = c.get(f"/api/cases/{CASE}").json()["review"]["history"]
            self.assertEqual([r["status"] for r in history], ["escalated", "in_review", "closed_no_action"])

    def test_concurrent_reviews_cannot_overwrite_same_revision(self):
        with self.client() as c:
            h = self.headers(c)
            def send(_):
                return c.post(f"/api/cases/{CASE}/reviews", json=payload(), headers=h).status_code
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(sorted(pool.map(send, range(2))), [200, 409])
            self.assertEqual(len(c.get(f"/api/cases/{CASE}").json()["review"]["history"]), 1)

    def test_projection_failure_rolls_back_history_and_revision(self):
        with self.client() as c:
            with patch.object(database, "write_review", side_effect=sqlite3.OperationalError("forced failure")):
                response = c.post(f"/api/cases/{CASE}/reviews", json=payload(), headers=self.headers(c))
            self.assertEqual(response.status_code, 503)
            state = c.get(f"/api/cases/{CASE}").json()["review"]
            self.assertEqual(state["revision"], 0)
            self.assertEqual(state["history"], [])
            with patch.object(database, "DB_PATH", self.db):
                self.assertIsNone(database.get_case_review(CASE))

    def test_write_boundary_and_unmounted_legacy_write(self):
        with self.client() as c:
            h = self.headers(c)
            url = f"/api/cases/{CASE}/reviews"
            self.assertEqual(c.post(url, json=payload()).status_code, 403)
            self.assertEqual(c.post(url, json=payload(), headers={**h, "Origin": "https://other.example"}).status_code, 403)
            self.assertEqual(c.get("/api/session", headers={"Host": "other.example"}).status_code, 400)
            self.assertEqual(c.post(f"/api/cases/{CASE}/review", json={"status": "approved"}, headers=h).status_code, 404)
            self.assertEqual(c.post("/api/cases/unknown/reviews", json=payload(), headers=h).status_code, 404)
            self.assertEqual(c.get("/api/cases/unknown").status_code, 404)
            self.assertEqual(c.get(f"/api/cases/{CASE}").json()["review"]["revision"], 0)

    def test_invalid_payloads_and_bounded_bodies(self):
        with self.client() as c:
            h = self.headers(c)
            url = f"/api/cases/{CASE}/reviews"
            for bad in [[], {}, payload(expected_revision=True), payload(note=" "), payload(note="x" * 2001),
                        payload(status=[]), payload(status="approved"), payload(request_id="invalid"),
                        {**payload(), "reviewer_id": "spoofed"}]:
                self.assertEqual(c.post(url, json=bad, headers=h).status_code, 400)
            for body in ['{"note":"a","note":"b"}', '{"note":NaN}', '{', b'\xff']:
                self.assertEqual(c.post(url, content=body, headers={**h, "Content-Type": "application/json"}).status_code, 400)
            self.assertEqual(c.post(url, content="x" * 9000, headers={**h, "Content-Type": "application/json"}).status_code, 413)
            self.assertEqual(c.post(url, content=iter([b"x" * 4096] * 3), headers={**h, "Content-Type": "application/json"}).status_code, 413)
            self.assertEqual(c.post(url, content="{}", headers=h).status_code, 415)

    def test_changed_snapshot_and_unrelated_database_are_preserved(self):
        with self.client():
            pass
        case = prepare_case(ROOT / "data/synthetic/local-review-case.json", None, "fixture")
        case["scoring"]["fraud_score"] = 0.1
        original = self.db.read_bytes()
        with self.assertRaisesRegex(ValueError, "changed"):
            WorkspaceStore(self.db, case)
        self.assertEqual(original, self.db.read_bytes())
        other = Path(self.tmp) / "other.sqlite"
        with closing(sqlite3.connect(other)) as conn, conn:
            conn.execute("CREATE TABLE user_data (value TEXT)")
            conn.execute("INSERT INTO user_data VALUES ('keep')")
        original = other.read_bytes()
        with self.assertRaisesRegex(ValueError, "not an analyst workspace"):
            WorkspaceStore(other, case)
        self.assertEqual(original, other.read_bytes())

    def test_model_failure_never_substitutes_fixture_or_creates_state(self):
        app = api.create_workspace_app(scoring="model", database_path=self.db)
        with patch.object(analyst_workspace, "prepare_case", side_effect=ValueError("Model verification failed")) as prepare:
            with self.assertRaisesRegex(ValueError, "Model verification failed"):
                with TestClient(app, base_url=BASE):
                    pass
            self.assertEqual(prepare.call_args.args[2], "model")
        self.assertFalse(self.db.exists())

    def test_safe_headers_and_no_arbitrary_file_serving(self):
        with self.client() as c:
            response = c.get("/")
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(response.headers["x-content-type-options"], "nosniff")
            self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
            for path in ("/src/database.py", "/reviews.sqlite", "/manifest.json", "/docs", "/openapi.json"):
                self.assertEqual(c.get(path).status_code, 404)
            self.assertNotIn("innerHTML", c.get("/app.js").text)


def stop_server_process(process, *, windows=None):
    """Stop only this test's process tree, including Windows venv redirectors."""
    windows = sys.platform == "win32" if windows is None else windows
    if process.poll() is None:
        if windows:
            # terminate() can stop the venv launcher while its Python child keeps
            # serving and holding stdout/stderr open. Target this PID's tree only.
            stopped = subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True, timeout=10, check=False,
            )
            if stopped.returncode != 0 and process.poll() is None:
                raise RuntimeError("Could not stop the test server process tree.")
        else:
            process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        if windows:
            raise RuntimeError("Test server process tree did not stop.")
        process.kill()
        process.wait(timeout=5)


def assert_listener_stopped(test, port):
    """Do not mistake a surviving first server for the restarted second one."""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with socket.socket() as probe:
            probe.settimeout(0.2)
            if probe.connect_ex(("127.0.0.1", port)) != 0:
                return
        time.sleep(0.05)
    test.fail("Test server still accepts connections after shutdown.")


class ProcessCleanupTests(unittest.TestCase):
    def test_windows_cleanup_targets_only_the_owned_pid_tree(self):
        process = Mock(pid=43210)
        process.poll.return_value = None
        with patch.object(subprocess, "run", return_value=Mock(returncode=0)) as run:
            stop_server_process(process, windows=True)
        self.assertEqual(run.call_args.args[0], ["taskkill", "/PID", "43210", "/T", "/F"])
        process.terminate.assert_not_called()
        process.wait.assert_called_once_with(timeout=5)

    def test_failed_windows_tree_cleanup_is_not_reported_as_success(self):
        process = Mock(pid=43210)
        process.poll.return_value = None
        with patch.object(subprocess, "run", return_value=Mock(returncode=1)):
            with self.assertRaisesRegex(RuntimeError, "process tree"):
                stop_server_process(process, windows=True)


class ProcessRestartTests(unittest.TestCase):
    def test_real_http_server_reopens_decision_after_process_restart(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            base = f"http://127.0.0.1:{port}"
            command = [sys.executable, str(ROOT / "src/run_analyst_workspace.py"), "--scoring", "fixture",
                       "--database", str(root / "reviews.sqlite"), "--port", str(port)]
            def http(path, data=None, headers=None):
                body = None if data is None else json.dumps(data).encode()
                h = {"Content-Type": "application/json", **(headers or {})}
                with urlopen(Request(base + path, data=body, headers=h), timeout=3) as reply:
                    return json.load(reply)
            previous_token = None
            for iteration in range(2):
                with (root / f"server-{iteration}.log").open("w+") as log:
                    process = subprocess.Popen(command, cwd=ROOT, stdout=log, stderr=log)
                    try:
                        deadline = time.monotonic() + 20
                        while time.monotonic() < deadline:
                            if process.poll() is not None:
                                log.seek(0)
                                self.fail("Server exited: " + log.read())
                            try:
                                if http("/health")["status"] == "ready":
                                    break
                            except OSError:
                                time.sleep(0.1)
                        else:
                            self.fail("Server startup timed out")
                        session = http("/api/session")
                        self.assertNotEqual(session["write_token"], previous_token,
                                            "Restart must create a fresh application session.")
                        previous_token = session["write_token"]
                        if iteration == 0:
                            result = http(f"/api/cases/{CASE}/reviews", payload(note="Persisted after process restart"),
                                          {"X-Review-Token": session["write_token"], "Origin": base})
                            self.assertEqual(result["case"]["review"]["revision"], 1)
                        else:
                            case = http(f"/api/cases/{CASE}")
                            self.assertEqual(case["review"]["history"][0]["note"], "Persisted after process restart")
                            self.assertEqual(case["review"]["revision"], 1)
                    finally:
                        stop_server_process(process)
                        assert_listener_stopped(self, port)


if __name__ == "__main__":
    unittest.main()