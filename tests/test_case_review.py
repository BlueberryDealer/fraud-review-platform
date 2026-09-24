"""Offline review publication and source-preservation checks; no API calls."""

import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import build_case_review as review
from investigation_tools import EvidenceStore, read_json
from test_case_summary import make_store


class CaseReviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store_path = make_store(self.root / "store")
        with EvidenceStore(self.store_path) as store:
            self.evidence = store.case("004").evidence()
            version = store.manifest["store_version"]
        self.draft = {"transaction_id": "004", "observations": [{"text": "An unreviewed claim.",
                      "references": [{"path": "/transaction_facts/facts/TransactionAmt", "value_json": '"50.00"'}]}],
                      "assessment": {"text": "Tentative interpretation", "references": []},
                      "next_steps": ["Request more information."], "uncertainties": ["Ownership is unknown."],
                      "recommended_action": "manual_review"}
        # This is a deliberately minimal historical trace. The builder reports
        # its recorded result, and does not claim to re-run the agent's validator.
        self.trace = {"schema_version": 1, "kind": "anthropic_investigation_trial", "status": "PASS",
                      "transaction_id": "004", "case_evidence": self.evidence,
                      "evidence_sha256": review.template.evidence_hash(self.evidence), "store_version": version,
                      "draft": self.draft, "summary": copy.deepcopy(self.draft)}
        self.trace_path = self.root / "input.json"
        self.write_trace()

    def write_trace(self):
        if "draft" in self.trace:
            self.trace["requests"] = [{"response": {"content": [{"type": "text", "text": json.dumps(self.trace["draft"])}]}}]
        review.write_json(self.trace_path, self.trace)

    def test_full_cli_replays_database_and_preserves_input_and_draft(self):
        original = self.trace_path.read_bytes()
        output = self.root / "review"
        result = subprocess.run([sys.executable, str(ROOT / "src/build_case_review.py"), "--trace", str(self.trace_path),
                                 "--store", str(self.store_path), "--output", str(output)],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = read_json(output / "review-build.json")
        self.assertEqual(report["database_replay"], "PASS")
        self.assertFalse(report["llm_called"])
        self.assertEqual(report["human_review_status"], "NOT_RECORDED")
        self.assertEqual((output / "trace.json").read_bytes(), original)
        self.assertEqual(self.trace_path.read_bytes(), original)
        self.assertEqual(read_json(output / "agent-draft.json"), self.draft)
        self.assertEqual(read_json(output / "deterministic-summary.json"), review.template.make_summary(self.evidence))
        for name, record in report["files"].items():
            self.assertEqual(review.sha((output / name).read_bytes()), record["sha256"])

    def test_snapshot_mode_is_explicit_and_repeated_build_bytes_match(self):
        a, b = self.root / "a", self.root / "b"
        review.build(self.trace_path, a)
        review.build(self.trace_path, b)
        self.assertEqual(read_json(a / "review-build.json")["database_replay"], "NOT_RUN")
        self.assertIn("local database was not checked", (a / "index.html").read_text())
        for path in a.iterdir():
            self.assertEqual(path.read_bytes(), (b / path.name).read_bytes())

    def test_failed_wrong_case_draft_remains_visible_and_is_not_accepted(self):
        self.trace["status"] = "FAIL"
        self.trace.pop("summary")
        self.trace["draft"]["transaction_id"] = "placeholder"
        self.trace["error"] = "ValueError: Summary case mismatch."
        self.write_trace()
        output = self.root / "failed-review"
        report = review.build(self.trace_path, output)
        self.assertEqual(report["recorded_agent_status"], "FAIL")
        self.assertEqual(read_json(output / "agent-draft.json")["transaction_id"], "placeholder")
        page = (output / "index.html").read_text()
        self.assertIn("Model-written case ID: <code>placeholder</code>", page)
        self.assertIn("ValueError: Summary case mismatch.", page)
        self.assertIn("Case 004", page)

    def test_transport_failure_without_draft_builds_a_labelled_review(self):
        self.trace.update(status="FAIL", error="Synthetic transport failure", requests=[])
        self.trace.pop("summary")
        self.trace.pop("draft")
        self.write_trace()
        output = self.root / "transport"
        review.build(self.trace_path, output)
        self.assertFalse((output / "agent-draft.json").exists())
        self.assertIn("No structured draft", (output / "index.html").read_text())

    def test_changed_draft_or_evidence_fails_without_publishing(self):
        for variant in ("draft", "evidence", "accepted"):
            trace = copy.deepcopy(self.trace)
            if variant == "draft":
                trace["draft"]["observations"][0]["text"] = "Rewritten prose"
            elif variant == "evidence":
                trace["case_evidence"]["transaction_facts"]["facts"]["TransactionAmt"] = "999"
            else:
                trace["summary"]["recommended_action"] = "changed"
            review.write_json(self.trace_path, trace)
            output = self.root / variant
            with self.assertRaises(ValueError):
                review.build(self.trace_path, output)
            self.assertFalse(output.exists())

    def test_rehashed_wrong_snapshot_fails_database_replay(self):
        self.evidence["transaction_facts"]["facts"]["TransactionAmt"] = "999"
        self.trace["evidence_sha256"] = review.template.evidence_hash(self.evidence)
        self.write_trace()
        output = self.root / "forged"
        with self.assertRaisesRegex(ValueError, "database replay"):
            review.build(self.trace_path, output, self.store_path)
        self.assertFalse(output.exists())

    def test_existing_outputs_and_store_paths_are_protected(self):
        output = self.root / "existing"
        review.build(self.trace_path, output)
        original = (output / "index.html").read_bytes()
        with self.assertRaisesRegex(ValueError, "already exists"):
            review.build(self.trace_path, output)
        self.assertEqual((output / "index.html").read_bytes(), original)
        with self.assertRaisesRegex(ValueError, "outside the evidence store"):
            review.build(self.trace_path, self.store_path / "new-review", self.store_path)

    def test_source_html_and_template_markers_are_literal(self):
        attack = '</script><script>alert("unsafe")</script><img src=x onerror=alert(1)> __FACTS__'
        self.trace["draft"]["observations"][0]["text"] = attack
        self.trace["summary"] = copy.deepcopy(self.trace["draft"])
        self.evidence["transaction_facts"]["facts"]["identity_record_present"] = True
        self.evidence["transaction_facts"]["facts"]["DeviceInfo"] = attack
        self.trace["evidence_sha256"] = review.template.evidence_hash(self.evidence)
        self.write_trace()
        output = self.root / "literal"
        review.build(self.trace_path, output)
        page = (output / "index.html").read_text()
        self.assertNotIn(attack, page)
        self.assertIn("&lt;script&gt;alert", page)
        self.assertIn("__FACTS__", page)
        self.assertIn("connect-src 'none'", page)
        self.assertNotIn("fetch(", page)
        self.assertNotIn("localStorage", page)
        self.assertEqual(read_json(output / "agent-draft.json")["observations"][0]["text"], attack)


if __name__ == "__main__":
    unittest.main()
