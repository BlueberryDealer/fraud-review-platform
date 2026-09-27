"""Investigation worker: takes High-risk cases from Amazon SQS and investigates them.

Runs as its own ECS service from the same image as the web service, with no
inbound network access. Configuration comes from the environment:

    DATABASE_URL             the shared review database (Secrets Manager)
    WORKSPACE_DB_PATH        optional SQLite file, for local runs without DATABASE_URL
    INVESTIGATION_QUEUE_URL  the SQS queue the web service sends to
    BEDROCK_MODEL_ID         Claude Sonnet 5 model or inference profile ID
    BEDROCK_REGION           optional; defaults to the queue's region
    BEDROCK_BETA             optional comma-separated Anthropic beta flags

Each attempt is recorded in the database. A message is deleted once its case is
done or out of attempts; otherwise SQS delivers it again after the visibility
timeout. A sweep also picks up investigations whose message was lost.
"""

import json
import os
import signal
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bedrock_client import BedrockClient
import investigation
from workspace_store import MAX_ATTEMPTS, WorkspaceStore

SWEEP_SECONDS = 300


def log(**fields):
    print(json.dumps({"worker": "investigation", **fields}, sort_keys=True), flush=True)


def process(store, client, case_id):
    """Investigate one case if it still needs it; returns the outcome."""
    case = store.claim_investigation(case_id)
    if case is None:
        return "skipped"
    trace = investigation.investigate(case, client)
    store.finish_investigation(case_id, trace)
    log(case_id=case_id, status=trace["status"], seconds=trace["elapsed_seconds"], **trace["usage"],
        error=trace.get("error"))
    return trace["status"]


def handle(store, client, queue, message):
    case_id, receipt, count = message
    if case_id is None:
        log(event="unreadable_message_deleted")
        queue.delete(receipt)
        return "unreadable"
    outcome = process(store, client, case_id)
    if outcome != "FAIL" or count >= MAX_ATTEMPTS:
        queue.delete(receipt)
    return outcome


def main():
    stopping = []
    signal.signal(signal.SIGTERM, lambda *_: stopping.append(True))
    queue = investigation.InvestigationQueue(os.environ.get("INVESTIGATION_QUEUE_URL"))
    region = os.environ.get("BEDROCK_REGION") or queue.region
    beta = [flag.strip() for flag in os.environ.get("BEDROCK_BETA", "").split(",") if flag.strip()]
    client = BedrockClient(os.environ.get("BEDROCK_MODEL_ID", ""), region, beta=beta)
    store = None
    while store is None and not stopping:
        try:
            store = WorkspaceStore.existing(os.environ.get("WORKSPACE_DB_PATH"))
        except Exception as failure:  # the web service may not have created the schema yet
            log(event="waiting_for_database", reason=str(failure)[:200])
            time.sleep(15)
    log(event="started", model=client.model_id, region=region)
    last_sweep = 0.0
    while not stopping:
        try:
            for message in queue.receive():
                handle(store, client, queue, message)
            if time.monotonic() - last_sweep >= SWEEP_SECONDS:
                for case_id in store.pending_investigations():
                    log(event="sweep", case_id=case_id)
                    process(store, client, case_id)
                last_sweep = time.monotonic()
        except Exception as failure:  # AWS or database trouble: log, pause, carry on
            log(event="error", reason=f"{type(failure).__name__}: {failure}"[:300])
            time.sleep(10)
    log(event="stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
