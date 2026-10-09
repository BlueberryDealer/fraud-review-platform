"""The functional check passes against a real server, and fails when it should."""

from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests/scripts"))
import api
import functional_check


class LiveServer:
    """The workspace served over real HTTP on a free local port."""

    def __init__(self, directory):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        app = api.create_workspace_app(scoring="fixture", port=self.port,
                                       database_path=Path(directory) / "reviews.sqlite")
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        deadline = time.monotonic() + 30
        while not self.server.started:
            if time.monotonic() > deadline or not self.thread.is_alive():
                raise RuntimeError("Workspace server did not start.")
            time.sleep(0.05)
        return f"http://127.0.0.1:{self.port}"

    def __exit__(self, *_):
        self.server.should_exit = True
        self.thread.join(timeout=10)


class FunctionalCheckTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def test_every_check_passes_against_a_real_server(self):
        with LiveServer(self.directory.name) as base:
            results = functional_check.run(base, expect_storage="sqlite")
        failed = [f"{r['id']}: expected {r['expected']}, got {r['actual']}" for r in results if not r["passed"]]
        self.assertEqual(failed, [])
        self.assertEqual([r["id"] for r in results], [f"F{n}" for n in range(1, 18)])

    def test_repeated_runs_build_on_the_saved_history(self):
        with LiveServer(self.directory.name) as base:
            first = functional_check.run(base)
            second = functional_check.run(base)
        self.assertTrue(all(r["passed"] for r in first + second))
        self.assertIn("revision 1", next(r for r in first if r["id"] == "F7")["expected"])
        self.assertIn("revision 2", next(r for r in second if r["id"] == "F7")["expected"])

    def test_a_wrong_expectation_is_reported_as_a_failure(self):
        with LiveServer(self.directory.name) as base:
            results = functional_check.run(base, expect_storage="postgresql")
        self.assertFalse(next(r for r in results if r["id"] == "F2")["passed"])

    def test_report_never_contains_the_write_token_or_address(self):
        with LiveServer(self.directory.name) as base:
            client = functional_check.Client(base)
            token = client.call("GET", "/api/session")[1]["write_token"]
            text = functional_check.report(functional_check.run(base), "a local server", "now")
        self.assertNotIn(token, text)
        self.assertNotIn(base, text)
        self.assertIn("17 of 17 checks passed", text)

    def test_a_redirect_to_sign_in_is_reported_not_followed(self):
        import http.server
        class SignIn(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", "https://example.auth.ap-southeast-1.amazoncognito.com/oauth2/authorize")
                self.end_headers()
            def log_message(self, *args):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), SignIn)
        thread = threading.Thread(target=server.handle_request, daemon=True)
        thread.start()
        with self.assertRaises(functional_check.SignInRequired):
            functional_check.run(f"http://127.0.0.1:{server.server_port}")
        server.server_close()

    def test_the_session_cookie_is_sent_but_never_reported(self):
        with LiveServer(self.directory.name) as base:
            results = functional_check.run(base, cookie="AWSELBAuthSessionCookie-0=secret-session")
            text = functional_check.report(results, "a local server", "now")
        self.assertTrue(all(r["passed"] for r in results))
        self.assertNotIn("secret-session", text)

    def test_unreachable_service_fails_cleanly(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with self.assertRaises(OSError):
            functional_check.run(f"http://127.0.0.1:{port}")


if __name__ == "__main__":
    unittest.main()
