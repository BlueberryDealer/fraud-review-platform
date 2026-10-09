"""Offline verifier tests. Actual Docker execution remains a separate gate."""
from copy import deepcopy
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("container_check", ROOT / "tests/scripts/verify_workspace_container.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class ContainerVerifierTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.report = Path(self.temporary.name) / "report.json"
        self.expected = {"transaction_id": "synthetic-test", "scoring": {
            "model_executed": True, "source": "verified_v3_model", "fraud_score": .25, "model_version": "test-model"},
            "evidence": {"amount": "350.0"}}

    def test_parity_rejects_changed_score_model_evidence_and_fixture(self):
        actual = {**deepcopy(self.expected), "review": {"revision": 0}}
        check.check_case(actual, self.expected)
        for key, value in (("fraud_score", .26), ("model_version", "wrong"), ("model_executed", False)):
            changed = deepcopy(actual)
            changed["scoring"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                check.check_case(changed, self.expected)
        actual["evidence"]["amount"] = "500.0"
        with self.assertRaises(ValueError):
            check.check_case(actual, self.expected)

    def test_cleanup_only_removes_owned_container_after_stop(self):
        trial = check.DockerTrial("image")
        info = {"Config": {"Labels": {"fraud-review-check": trial.owner}}, "State": {"Running": True}}
        with patch.object(trial, "inspect", side_effect=[info, None]), patch.object(trial, "command") as command:
            trial.remove_container("owned")
            self.assertEqual(command.call_args_list[0].args, ("stop", "--time", "15", "owned"))
            self.assertEqual(command.call_args_list[1].args, ("rm", "owned"))
        info["Config"]["Labels"]["fraud-review-check"] = "someone-else"
        with patch.object(trial, "inspect", return_value=info), patch.object(trial, "command") as command:
            with self.assertRaisesRegex(ValueError, "unowned"):
                trial.remove_container("owned")
            command.assert_not_called()

    def test_unowned_volume_preserved_and_cleanup_failure_propagates(self):
        trial = check.DockerTrial("image")
        trial.volume_attempted = True
        with patch.object(trial, "inspect", return_value={"Labels": {}}), patch.object(trial, "command") as command:
            with self.assertRaisesRegex(RuntimeError, "unowned volume"):
                trial.close()
            command.assert_not_called()

    def test_missing_resource_differs_from_daemon_failure(self):
        trial = check.DockerTrial("image")
        with patch.object(check.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "No such container: test")):
            self.assertIsNone(trial.inspect("container", "test"))
        with patch.object(check.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "daemon unavailable")):
            with self.assertRaises(RuntimeError):
                trial.inspect("container", "test")

    def test_model_failure_replaces_stale_pass_without_creating_container(self):
        check.write_report(self.report, {"kind": check.KIND, "status": "PASS"})
        loader = Mock(side_effect=ValueError("runtime mismatch"))
        factory = Mock()
        with patch.object(check, "fingerprints", return_value={}):
            code = check.run("test", self.report, expected_loader=loader, trial_factory=factory)
        self.assertEqual(code, 1)
        factory.assert_not_called()
        self.assertEqual(json.loads(self.report.read_text())["status"], "FAIL")

    def test_unrelated_report_is_preserved_before_any_work(self):
        original = '{"kind":"another-stage","status":"PASS"}'
        self.report.write_text(original)
        with self.assertRaises(ValueError):
            check.run("image", self.report)
        self.assertEqual(self.report.read_text(), original)

    def test_exercise_failure_still_cleans_up_and_reports_fail(self):
        trial = Mock()
        with patch.object(check, "fingerprints", return_value={}), patch.object(check, "exercise", side_effect=ValueError("bad parity")):
            code = check.run("test", self.report, expected_loader=lambda: {}, trial_factory=lambda _: trial)
        trial.close.assert_called_once()
        self.assertEqual(code, 1)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["status"], "FAIL")
        self.assertEqual(report["cleanup"], "PASS")

    def test_cleanup_failure_overrides_success(self):
        trial = Mock()
        trial.close.side_effect = RuntimeError("test cleanup failure")
        with patch.object(check, "fingerprints", return_value={}), patch.object(check, "exercise"):
            code = check.run("test", self.report, expected_loader=lambda: {}, trial_factory=lambda _: trial)
        self.assertEqual(code, 1)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["status"], "FAIL")
        self.assertEqual(report["cleanup"], "FAIL")

    def test_lost_history_after_replacement_is_detected(self):
        # Protocol double checks the verifier, not Docker or model inference.
        expected = self.expected
        class API:
            def __init__(self):
                self.case = {**expected, "review": {"revision": 0}}
            def ok(self, path, payload=None, token=None):
                if path == "/api/session":
                    return {"write_token": "test-token"}
                if payload is None:
                    return self.case
                replayed = self.case["review"]["revision"] == 1
                self.case = {**expected, "review": {"revision": 1, "note": payload["note"]}}
                return {"case": self.case, "replayed": replayed}
            def request(self, path, payload=None, token=None):
                return (403 if not token else 409), {}
        trial = Mock()
        trial.image_id = "test-image"
        trial.start.side_effect = [("first", "id1", API()), ("second", "id2", API())]
        trial.command.side_effect = ["{}", "test-dependency==1", "{}"]
        with self.assertRaisesRegex(ValueError, "history or case changed"):
            check.exercise(trial, expected, {}, {})
        trial.remove_container.assert_called_once_with("first")

    def test_complete_protocol_records_pass_checks_after_replacement(self):
        expected = self.expected
        state = {"case": {**expected, "review": {"revision": 0}}}
        class API:
            def __init__(self, token):
                self.token = token
            def ok(self, path, payload=None, token=None):
                if path == "/api/session":
                    return {"write_token": self.token}
                if payload is None:
                    return state["case"]
                replayed = state["case"]["review"]["revision"] == 1
                state["case"] = {**expected, "review": {"revision": 1, "note": payload["note"]}}
                return {"case": state["case"], "replayed": replayed}
            def request(self, path, payload=None, token=None):
                return (403 if not token else 409), {}
        trial = Mock()
        trial.image_id = "test-image"
        trial.start.side_effect = [("first", "id1", API("old")), ("second", "id2", API("new"))]
        trial.command.side_effect = ["{}", "test-dependency==1", "{}"]
        report = {}
        check.exercise(trial, expected, {}, report)
        self.assertEqual(report["checks"]["history_survives_container_replacement"], "PASS")
        self.assertEqual(report["containers_replaced"], 1)


if __name__ == "__main__":
    unittest.main()
