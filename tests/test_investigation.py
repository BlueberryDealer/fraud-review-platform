"""High-risk cases are investigated by the agent via Bedrock; every outcome is recorded."""

import copy
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from botocore.exceptions import ClientError
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
import anthropic_agent as agent
import api
from bedrock_client import BedrockClient
import case_builder
import investigation
import run_agent_worker as worker
from test_anthropic_agent import calls, response
from workspace_store import WorkspaceStore

BASE = "http://127.0.0.1:8765"
KEY = "k" * 40
QUEUE = "https://sqs.ap-southeast-1.amazonaws.com/123456789012/fraud-review-investigations"
TEMPLATE = json.loads((ROOT / "src/models/scoring-model-v3/synthetic-request.json").read_text(encoding="utf-8"))[0]


def record(tid, dt):
    transaction = copy.deepcopy(TEMPLATE["transaction"])
    transaction.update(card1="1234", TransactionAmt="25.00")
    return {"TransactionID": tid, "TransactionDT": dt, "transaction": transaction, "identity": None}


def valid_summary(evidence):
    def reference(path):
        return {"path": path, "value_json": agent.canonical(agent.resolve(evidence, path))}
    count = reference("/prior_card1_history/facts/card1_prior_24h_count")
    return {"transaction_id": evidence["transaction_id"], "observations": [
        {"text": "The recorded amount is shown.", "references": [reference("/transaction_facts/facts/TransactionAmt")]},
        {"text": "Earlier activity on the same card is counted.", "references": [count]}],
        "assessment": {"text": "The evidence alone does not establish fraud.", "references": [count]},
        "uncertainties": ["Card ownership is unverified."], "recommended_action": "request_more_information",
        "next_steps": ["Request authorisation context."]}


class ScriptedModel:
    """Replies like Claude would, for whichever case the agent is investigating."""

    model_id = "apac.anthropic.claude-sonnet-5"

    def __init__(self, fail=None):
        self.fail, self.bodies = fail, []

    def complete(self, body):
        self.bodies.append(copy.deepcopy(body))
        if self.fail:
            raise self.fail
        if body["tool_choice"]["type"] == "any":
            return calls(list(agent.TOOL_METHODS))
        evidence = {"transaction_id": json.loads(body["messages"][0]["content"].split(": ", 1)[1])["transaction_id"]}
        for block in body["messages"][2]["content"]:
            payload = json.loads(block["content"])
            evidence[payload["evidence_root"].strip("/")] = payload["payload"]
        return response([{"type": "text", "text": json.dumps(valid_summary(evidence))}])


class FakeQueue:
    def __init__(self, fail=False):
        self.sent, self.deleted, self.fail = [], [], fail

    def send(self, case_id):
        if self.fail:
            raise RuntimeError("SQS unavailable")
        self.sent.append(case_id)

    def delete(self, receipt):
        self.deleted.append(receipt)


class FakeRuntime:
    def __init__(self, reply=None, error=None):
        self.reply, self.error, self.calls = reply, error, []

    def invoke_model(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return {"body": io.BytesIO(json.dumps(self.reply).encode())}


class BedrockClientTests(unittest.TestCase):
    def test_body_is_adapted_for_bedrock_and_the_model_is_checked(self):
        runtime = FakeRuntime({**response([{"type": "text", "text": "{}"}]), "model": "claude-sonnet-5-20260601"})
        client = BedrockClient("apac.anthropic.claude-sonnet-5", "ap-southeast-1", runtime=runtime)
        result = client.complete({"model": "claude-sonnet-5", "stream": False, "max_tokens": 10, "messages": []})
        sent = json.loads(runtime.calls[0]["body"])
        self.assertEqual(runtime.calls[0]["modelId"], "apac.anthropic.claude-sonnet-5")
        self.assertEqual(sent["anthropic_version"], "bedrock-2023-05-31")
        self.assertNotIn("model", sent)
        self.assertNotIn("stream", sent)
        self.assertEqual((result["model"], result["bedrock_reported_model"]), ("claude-sonnet-5", "claude-sonnet-5-20260601"))

    def test_a_different_reported_model_is_refused(self):
        runtime = FakeRuntime({**response([]), "model": "claude-haiku-4-5"})
        with self.assertRaises(ValueError):
            BedrockClient("anthropic.claude-sonnet-5", "ap-southeast-1", runtime=runtime).complete({"model": "claude-sonnet-5"})

    def test_beta_flags_are_passed_only_when_configured(self):
        runtime = FakeRuntime(response([]))
        BedrockClient("anthropic.claude-sonnet-5", "ap-southeast-1", beta=["flag-a"], runtime=runtime).complete({})
        self.assertEqual(json.loads(runtime.calls[0]["body"])["anthropic_beta"], ["flag-a"])

    def test_aws_errors_are_reported_briefly_and_not_retried(self):
        denied = ClientError({"Error": {"Code": "AccessDeniedException", "Message": "not authorised"}}, "InvokeModel")
        runtime = FakeRuntime(error=denied)
        with self.assertRaises(RuntimeError) as raised:
            BedrockClient("anthropic.claude-sonnet-5", "ap-southeast-1", runtime=runtime).complete({})
        self.assertIn("AccessDeniedException", str(raised.exception))
        self.assertEqual(len(runtime.calls), 1)

    def test_the_worker_uses_anthropics_api_when_a_key_is_configured(self):
        direct = worker.make_client({"ANTHROPIC_API_KEY": "sk-test-" + "x" * 30}, "ap-southeast-1")
        self.assertIsInstance(direct, agent.AnthropicClient)
        self.assertEqual((direct.route, direct.model_id), ("anthropic_api", "claude-sonnet-5"))
        bedrock = worker.make_client({"BEDROCK_MODEL_ID": "anthropic.claude-sonnet-5"}, "ap-southeast-1")
        self.assertEqual(bedrock.route, "amazon_bedrock")
        with self.assertRaises(ValueError):
            worker.make_client({}, "ap-southeast-1")

    def test_real_client_is_configured_for_a_single_attempt(self):
        client = BedrockClient("anthropic.claude-sonnet-5", "ap-southeast-1")
        self.assertEqual(client.runtime.meta.config.retries["total_max_attempts"], 1)
        with self.assertRaises(ValueError):
            BedrockClient("anthropic.claude-haiku-4-5", "ap-southeast-1")


class QueueTests(unittest.TestCase):
    def test_only_real_sqs_urls_are_accepted(self):
        for url in ("", "http://sqs.ap-southeast-1.amazonaws.com/123456789012/q",
                    "https://evil.example/123456789012/q"):
            with self.assertRaises(ValueError):
                investigation.InvestigationQueue(url, sqs=object())
        self.assertEqual(investigation.InvestigationQueue(QUEUE, sqs=object()).region, "ap-southeast-1")

    def test_messages_carry_only_the_case_id_and_bad_ones_are_flagged(self):
        class Sqs:
            sent = []
            def send_message(self, **kwargs):
                self.sent.append(kwargs)
            def receive_message(self, **kwargs):
                return {"Messages": [{"Body": '{"case_id":"3000001"}', "ReceiptHandle": "r1",
                                      "Attributes": {"ApproximateReceiveCount": "2"}},
                                     {"Body": "not json", "ReceiptHandle": "r2"}]}
        queue = investigation.InvestigationQueue(QUEUE, sqs=Sqs())
        queue.send("3000001")
        self.assertEqual(json.loads(Sqs.sent[0]["MessageBody"]), {"case_id": "3000001"})
        self.assertEqual(queue.receive(), [("3000001", "r1", 2), (None, "r2", 1)])


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "reviews.sqlite"
        self.enterContext(patch.dict(os.environ, {"INGEST_KEY": KEY}))

    def ingest(self, queue, *records):
        app = api.create_workspace_app(scoring="fixture", database_path=self.path, investigation_queue=queue)
        with TestClient(app, base_url=BASE) as c:
            reply = c.post("/api/transactions", headers={"X-Ingest-Key": KEY}, json={"transactions": list(records)})
        self.assertEqual(reply.status_code, 200)
        return reply.json()["results"]

    def view(self, case_id):
        app = api.create_workspace_app(scoring="fixture", database_path=self.path)
        with TestClient(app, base_url=BASE) as c:
            return c.get(f"/api/cases/{case_id}").json(), c.get("/api/cases").json()

    def test_high_risk_cases_are_queued_and_the_report_reaches_the_analyst(self):
        queue = FakeQueue()
        results = self.ingest(queue, record("3000001", 1000.0))
        self.assertEqual((results[0]["risk_band"], results[0]["investigation"]), ("High", "queued"))
        self.assertEqual(queue.sent, ["3000001"])
        model = ScriptedModel()
        store = WorkspaceStore.existing(self.path)
        outcome = worker.handle(store, model, queue, ("3000001", "receipt-1", 1))
        self.assertEqual((outcome, queue.deleted), ("PASS", ["receipt-1"]))
        detail, listing = self.view("3000001")
        report = detail["investigation"]
        self.assertEqual(report["status"], "done")
        self.assertEqual(report["report"]["recommended_action"], "request_more_information")
        self.assertEqual(report["checks"]["citation_paths_and_values"], "PASS")
        self.assertEqual((report["model"], report["route"]), ("apac.anthropic.claude-sonnet-5", "anthropic_api"))
        self.assertEqual(next(q for q in listing if q["transaction_id"] == "3000001")["investigation_status"], "done")
        self.assertFalse(any("fraud_score" in agent.canonical(body) for body in model.bodies),
                         "the agent must never see the model score")

    def test_nothing_is_queued_without_a_queue_or_below_the_high_band(self):
        self.ingest(None, record("3000001", 1000.0))
        self.assertEqual(self.view("3000001")[0]["investigation"], {"status": "not_requested"})
        store = WorkspaceStore.existing(self.path)
        item = (record("3000002", 2000.0), {**case_builder.fixture_result("3000002"), "fraud_score": 0.3})
        self.assertEqual(store.ingest([item], investigate=True)[0]["investigation"], None)

    def test_a_failed_send_is_recovered_by_the_sweep(self):
        self.ingest(FakeQueue(fail=True), record("3000001", 1000.0))
        store = WorkspaceStore.existing(self.path)
        self.assertEqual(store.pending_investigations(older_than_seconds=0), ["3000001"])

    def test_failures_are_recorded_retried_and_eventually_given_up(self):
        queue = FakeQueue()
        self.ingest(queue, record("3000001", 1000.0))
        store = WorkspaceStore.existing(self.path)
        broken = ScriptedModel(fail=RuntimeError("Bedrock ThrottlingException: slow down"))
        self.assertEqual(worker.handle(store, broken, queue, ("3000001", "r1", 1)), "FAIL")
        self.assertEqual(queue.deleted, [], "a failed attempt is left for SQS to deliver again")
        failed = self.view("3000001")[0]["investigation"]
        self.assertEqual((failed["status"], failed["attempts"]), ("failed", 1))
        self.assertIn("ThrottlingException", failed["error"])
        self.assertNotIn("report", failed)
        worker.handle(store, broken, queue, ("3000001", "r2", 2))
        worker.handle(store, broken, queue, ("3000001", "r3", 3))
        self.assertEqual(queue.deleted, ["r3"], "the last attempt's message is deleted")
        self.assertEqual(worker.process(store, ScriptedModel(), "3000001"), "skipped")
        self.assertEqual(store.pending_investigations(older_than_seconds=0), [])

    def test_an_operator_can_retry_cases_that_ran_out_of_attempts(self):
        queue = FakeQueue()
        self.ingest(queue, record("3000001", 1000.0))
        store = WorkspaceStore.existing(self.path)
        denied = ScriptedModel(fail=RuntimeError("Bedrock AccessDeniedException: not available for this account"))
        for attempt in (1, 2, 3):
            worker.handle(store, denied, queue, ("3000001", f"r{attempt}", attempt))
        self.assertEqual(worker.process(store, ScriptedModel(), "3000001"), "skipped")
        self.assertEqual(store.retry_failed_investigations(), ["3000001"])
        self.assertEqual(self.view("3000001")[0]["investigation"]["attempts"], 0)
        self.assertEqual(worker.process(store, ScriptedModel(), "3000001"), "PASS")
        self.assertEqual(self.view("3000001")[0]["investigation"]["status"], "done")
        self.assertEqual(store.retry_failed_investigations(), [], "a finished case is never reset")

    def test_duplicate_and_unreadable_messages_are_harmless(self):
        queue = FakeQueue()
        self.ingest(queue, record("3000001", 1000.0))
        store = WorkspaceStore.existing(self.path)
        model = ScriptedModel()
        worker.handle(store, model, queue, ("3000001", "r1", 1))
        requests = len(model.bodies)
        self.assertEqual(worker.handle(store, model, queue, ("3000001", "r2", 1)), "skipped")
        self.assertEqual(len(model.bodies), requests, "a finished case is never investigated twice")
        self.assertEqual(worker.handle(store, model, queue, (None, "r3", 1)), "unreadable")
        self.assertEqual(queue.deleted, ["r1", "r2", "r3"])

    def test_a_report_with_a_wrong_citation_is_stored_as_failed(self):
        queue = FakeQueue()
        self.ingest(queue, record("3000001", 1000.0))
        store = WorkspaceStore.existing(self.path)

        class Misquoting(ScriptedModel):
            def complete(self, body):
                reply = super().complete(body)
                if body["tool_choice"]["type"] == "none":
                    summary = json.loads(reply["content"][0]["text"])
                    summary["observations"][0]["references"][0]["value_json"] = '"999.99"'
                    reply["content"][0]["text"] = json.dumps(summary)
                return reply
        self.assertEqual(worker.process(store, Misquoting(), "3000001"), "FAIL")
        self.assertNotIn("report", self.view("3000001")[0]["investigation"])

    def test_cases_received_before_investigations_are_queued_once_at_startup(self):
        self.ingest(None, record("3000001", 1000.0))
        queue = FakeQueue()
        for _ in range(2):  # two tasks starting, or a restart
            with TestClient(api.create_workspace_app(scoring="fixture", database_path=self.path,
                                                     investigation_queue=queue), base_url=BASE):
                pass
        self.assertEqual(queue.sent, ["3000001"])
        self.assertEqual(self.view("3000001")[0]["investigation"]["status"], "queued")
        self.assertEqual(self.view("demo-transaction-001")[0]["investigation"], {"status": "not_requested"})

    def test_the_worker_waits_for_the_web_service_to_create_the_schema(self):
        with self.assertRaises(ValueError):
            WorkspaceStore.existing(Path(self.directory.name) / "empty.sqlite")


if __name__ == "__main__":
    unittest.main()
