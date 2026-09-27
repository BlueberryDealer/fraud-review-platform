"""Run the evidence-only investigation agent on a stored case.

The agent's three case-scoped tools answer from the evidence stored with the case
when it was received, so the agent sees exactly what the analyst sees and never
the model's score. Every protocol and citation check in anthropic_agent.run
applies unchanged; a report is shown only when all of them pass.
"""

import copy
import hashlib
import platform
import re
import time

import anthropic_agent as agent
from case_summary import canonical, evidence_hash, validate_evidence
from investigation_tools import require

QUEUE_URL = re.compile(r"^https://sqs\.([a-z0-9-]+)\.amazonaws\.com/\d{12}/[A-Za-z0-9_-]{1,80}$")


class SnapshotCase:
    """The agent's case-scoped tools, bound to one stored case."""

    def __init__(self, transaction_id, evidence):
        self.id = transaction_id
        self._evidence = evidence

    def transaction_facts(self):
        return copy.deepcopy(self._evidence["transaction_facts"])

    def prior_card1_history(self):
        return copy.deepcopy(self._evidence["prior_card1_history"])

    def recent_card1_transactions(self):
        return copy.deepcopy(self._evidence["recent_card1_transactions"])


class InvestigationQueue:
    """Amazon SQS messages naming a case to investigate; nothing else is sent."""

    def __init__(self, url, sqs=None):
        match = QUEUE_URL.match(url or "")
        require(match is not None, "INVESTIGATION_QUEUE_URL must be an Amazon SQS queue URL.")
        self.url, self.region = url, match.group(1)
        if sqs is None:
            import boto3
            sqs = boto3.client("sqs", region_name=self.region)
        self.sqs = sqs

    def send(self, case_id):
        self.sqs.send_message(QueueUrl=self.url, MessageBody=canonical({"case_id": case_id}))

    def receive(self, wait_seconds=20, visibility_seconds=600):
        reply = self.sqs.receive_message(QueueUrl=self.url, MaxNumberOfMessages=1, WaitTimeSeconds=wait_seconds,
                                         VisibilityTimeout=visibility_seconds,
                                         MessageSystemAttributeNames=["ApproximateReceiveCount"])
        messages = []
        for message in reply.get("Messages", []):
            try:
                body = agent.loads(message["Body"])
                require(isinstance(body, dict) and set(body) == {"case_id"} and isinstance(body["case_id"], str),
                        "Unexpected message.")
                case_id = body["case_id"]
            except ValueError:
                case_id = None
            count = int(message.get("Attributes", {}).get("ApproximateReceiveCount", "1"))
            messages.append((case_id, message["ReceiptHandle"], count))
        return messages

    def delete(self, receipt):
        self.sqs.delete_message(QueueUrl=self.url, ReceiptHandle=receipt)


def total_usage(trace):
    usage = {"input_tokens": 0, "output_tokens": 0}
    for record in trace.get("requests", []):
        for key in usage:
            usage[key] += int(record.get("response", {}).get("usage", {}).get(key, 0))
    return usage


def investigate(case, client, max_tokens=4096):
    """Run the agent on one case and return its trace; failures are recorded, not raised."""
    evidence = case["evidence"]
    settings = agent.configuration(agent.MODEL, max_tokens)
    trace = {"schema_version": 1, "kind": "cloud_investigation", "status": "RUNNING", "started_utc": agent.utc_now(),
             "prompt_version": "anthropic_evidence_v4", "validation_version": "citation_contract_v5",
             "condition": "evidence_only", "transaction_id": case["transaction_id"],
             "environment": {"python": platform.python_version()}, "requested_settings": settings,
             "billing_route": getattr(client, "route", "anthropic_api"),
             "model_id": getattr(client, "model_id", agent.MODEL),
             "max_requests": agent.MAX_REQUESTS, "automatic_retries": 0, "requests": [], "tool_calls": [],
             "llm_called": True, "score_shown_to_agent": False,
             "prompt_sha256": hashlib.sha256(agent.SYSTEM.encode()).hexdigest(),
             "limitations": ["PASS means protocol, output structure and citation-value checks passed, "
                             "not that the reasoning is correct.",
                             "The agent sees the case evidence only, never the model score or a label.",
                             "Human review is required; the analyst makes every decision."]}
    started = time.perf_counter()
    try:
        validate_evidence(evidence)
        trace["evidence_sha256"] = evidence_hash(evidence)
        agent.run(SnapshotCase(case["transaction_id"], evidence), evidence, client, settings, trace, lambda: None)
        trace["status"] = "PASS"
    except Exception as failure:  # recorded in the trace; the worker decides whether to retry
        trace["status"] = "FAIL"
        trace["error"] = f"{type(failure).__name__}: {failure}"[:500]
    trace["elapsed_seconds"] = round(time.perf_counter() - started, 2)
    trace["usage"] = total_usage(trace)
    trace["finished_utc"] = agent.utc_now()
    return trace
