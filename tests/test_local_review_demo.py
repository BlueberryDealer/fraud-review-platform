"""Offline HTTP + SQLite workflow checks; no Kaggle, AWS or paid API required."""
import copy
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import local_review_demo as demo

SAMPLE = ROOT / "data/synthetic/local-review-case.json"
BUNDLE = ROOT / "src/models/scoring-model-v3"


class LocalReviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.case = demo.prepare_case(SAMPLE, BUNDLE, "fixture")
        self.store = demo.ReviewStore(self.root / "state", self.case)
        self.server = demo.DemoServer(self.store)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        self.path = "/api/cases/" + self.case["transaction_id"]

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def payload(self, revision=0):
        return {"status": "needs_information", "note": "Inspect additional context.",
                "expected_revision": revision, "request_id": str(uuid.uuid4())}

    def raw_request(self, method, path, body=None, extra=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        headers = {"Origin": self.server.origin, "X-Review-Token": self.server.token, "Content-Type": "application/json"}
        headers.update(extra or {})
        try:
            connection.request(method, path, body, headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def test_fixture_is_labelled_and_real_tools_produce_score_free_evidence(self):
        self.assertFalse(self.case["scoring"]["model_executed"])
        self.assertIsNone(self.case["scoring"]["model_version"])
        self.assertEqual(self.case["scoring"]["source"], "synthetic_fixture")
        self.assertEqual(self.case["evidence"]["prior_card1_history"]["facts"]["card1_prior_24h_count"], 2)
        self.assertEqual(self.case["evidence"]["prior_card1_history"]["facts"]["card1_prior_24h_amount_sum"], 130)
        self.assertNotIn('"fraud_score"', demo.canonical(self.case["evidence"]))
        self.assertFalse(self.case["llm_called"])
        self.assertEqual(self.case["summary"]["summary_type"], "deterministic_evidence_template")

    def test_http_workflow_reopens_after_server_restart(self):
        checks = demo.verify_workflow(self.root / "restart-state", self.case)
        self.assertEqual(checks["review_survives_server_restart"], "PASS")
        self.assertEqual(checks["scoring_and_evidence_unchanged"], "PASS")

    def test_duplicate_save_is_idempotent_but_reused_key_with_other_content_conflicts(self):
        payload = self.payload()
        for replayed in (False, True):
            status, result = demo.request(self.server, "POST", self.path + "/reviews", payload)
            self.assertEqual(status, 200)
            self.assertEqual(result["replayed"], replayed)
            self.assertEqual(result["case"]["review"]["revision"], 1)
        payload["note"] = "Different decision."
        self.assertEqual(demo.request(self.server, "POST", self.path + "/reviews", payload)[0], 409)
        self.assertEqual(len(self.store.get_case(self.case["transaction_id"])["review"]["history"]), 1)

    def test_simultaneous_stale_edits_cannot_silently_overwrite_each_other(self):
        payloads = [self.payload(), self.payload()]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda p: demo.request(self.server, "POST", self.path + "/reviews", p)[0], payloads))
        self.assertEqual(sorted(results), [200, 409])
        self.assertEqual(self.store.get_case(self.case["transaction_id"])["review"]["revision"], 1)

    def test_cross_origin_missing_token_and_wrong_host_are_rejected(self):
        body = demo.canonical(self.payload())
        for headers in ({"Origin": "https://untrusted.example"}, {"X-Review-Token": ""}, {"Host": "untrusted.example"}):
            self.assertEqual(self.raw_request("POST", self.path + "/reviews", body, headers)[0], 403)
        self.assertEqual(self.raw_request("GET", "/api/session", extra={"Host": "untrusted.example"})[0], 403)
        self.assertEqual(self.store.get_case(self.case["transaction_id"])["review"]["revision"], 0)

    def test_invalid_fields_duplicate_keys_nonfinite_and_body_limit_are_rejected(self):
        cases = []
        for key, value in [("status", "confirmed_fraud"), ("note", " "), ("expected_revision", True), ("request_id", "bad")]:
            item = self.payload();item[key] = value;cases.append(demo.canonical(item))
        item = self.payload();item["fraud_score"] = 1;cases.append(demo.canonical(item))
        cases += ['{"status":"in_review","status":"escalated"}', '{"note":NaN}', '[]', 'x' * (demo.MAX_BODY + 1)]
        for raw in cases:
            with self.subTest(raw=raw[:80]):
                self.assertEqual(self.raw_request("POST", self.path + "/reviews", raw)[0], 400)
        self.assertEqual(self.store.get_case(self.case["transaction_id"])["review"]["revision"], 0)

    def test_notes_are_plain_data_and_cannot_change_scoring_or_evidence(self):
        original = demo.hash_value(self.case)
        payload = self.payload();payload["note"] = '<script>alert("x")</script>\nDROP TABLE cases;'
        status, result = demo.request(self.server, "POST", self.path + "/reviews", payload)
        self.assertEqual(status, 200)
        self.assertEqual(result["case"]["review"]["history"][0]["note"], payload["note"])
        self.assertEqual(demo.hash_value({k: v for k, v in result["case"].items() if k != "review"}), original)

    def test_unknown_case_traversal_and_unexpected_content_type_fail(self):
        self.assertEqual(demo.request(self.server, "GET", "/api/cases/unknown")[0], 404)
        self.assertEqual(self.raw_request("GET", "/../src/local_review_demo.py")[0], 404)
        self.assertEqual(self.raw_request("POST", self.path + "/reviews", "note=bad", {"Content-Type": "text/plain"})[0], 415)

    def test_static_page_assets_and_session_are_served_with_security_headers(self):
        for path, content in (("/", b"Risk insights"), ("/app.js", b"textContent"), ("/app.css", b"color-scheme:light")):
            status, headers, body = self.raw_request("GET", path)
            self.assertEqual(status, 200);self.assertIn(content, body)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        status, session = demo.request(self.server, "GET", "/api/session")
        self.assertEqual(status, 200)
        self.assertEqual(session["authentication"], "local_single_user_demo")

    def test_changed_case_and_unrelated_state_are_preserved_and_rejected(self):
        old = self.store.database.read_bytes()
        changed = copy.deepcopy(self.case);changed["scoring"]["fraud_score"] = 0.5
        with self.assertRaisesRegex(ValueError, "differs"):
            demo.ReviewStore(self.root / "state", changed)
        self.assertEqual(self.store.database.read_bytes(), old)
        unrelated = self.root / "unrelated";unrelated.mkdir();(unrelated / "keep.txt").write_text("keep")
        with self.assertRaises(ValueError):demo.ReviewStore(unrelated, self.case)
        self.assertEqual((unrelated / "keep.txt").read_text(), "keep")

    def test_model_adapter_calls_verified_scorer_without_substituting_fixture(self):
        calls = []
        class Scorer:
            def __init__(self, bundle):calls.append(bundle)
            def score(self, records):
                calls.append(records)
                return [{"TransactionID": records[0]["TransactionID"], "fraud_score": 0.17,
                         "model_version": "synthetic-adapter-test", "feature_set": "audited_expansion_v1",
                         "score_kind": "uncalibrated_model_probability"}]
        with patch.dict(sys.modules, {"fraud_scoring_native": SimpleNamespace(Scorer=Scorer)}):
            case = demo.prepare_case(SAMPLE, BUNDLE, "model")
        self.assertEqual(calls[0], BUNDLE)
        self.assertEqual(calls[1][0], demo.evidence_tools.read_json(SAMPLE)["request"])
        self.assertEqual(case["scoring"]["fraud_score"], 0.17)
        self.assertTrue(case["scoring"]["model_executed"])
        self.assertEqual(case["risk_band"], "Low")

    def test_cli_stdlib_verification_and_failed_rerun_replaces_pass(self):
        report = self.root / "report.json"
        command = [sys.executable, "-S", str(ROOT / "src/local_review_demo.py"), "--scoring", "fixture", "--verify",
                   "--state-dir", str(self.root / "cli-state"), "--report", str(report)]
        result = subprocess.run(command, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(demo.evidence_tools.read_json(report)["status"], "PASS")
        result = subprocess.run(command + ["--sample", str(self.root / "missing.json")], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(demo.evidence_tools.read_json(report)["status"], "FAIL")
        persisted = demo.ReviewStore(self.root / "cli-state", self.case).get_case(self.case["transaction_id"])
        self.assertEqual(persisted["review"]["revision"], 1)

    def test_report_cannot_overwrite_sample_and_existing_verification_state_is_protected(self):
        original = SAMPLE.read_bytes()
        result = subprocess.run([sys.executable, str(ROOT / "src/local_review_demo.py"), "--scoring", "fixture", "--verify", "--report", str(SAMPLE)], capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 2);self.assertEqual(SAMPLE.read_bytes(), original)
        with self.assertRaisesRegex(ValueError, "fresh"):
            demo.verify_workflow(self.root / "state", self.case)


if __name__ == "__main__":
    unittest.main()
