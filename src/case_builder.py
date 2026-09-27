"""Turn a received transaction into a reviewable case.

Evidence is built by the same case-scoped tools the offline pipeline and the
investigation agent use. "Earlier activity" is the transactions this service has
already received, so a case's evidence never includes anything it had not seen
when the transaction arrived. The synthetic demo case is still prepared by
local_review_demo.prepare_case, unchanged, so its stored fingerprint stays valid.
"""

from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import tempfile

import case_summary
import investigation_tools as evidence_tools
from local_review_demo import BANDS, canonical, hash_value, require, risk_band

MAX_ID_LENGTH = 64
FIXTURE_SCORE = 0.72


def validate_record(record):
    """Check the envelope of one received transaction; the scorer checks its fields."""
    require(isinstance(record, dict) and set(record) == {"TransactionID", "TransactionDT", "transaction", "identity"},
            "Each transaction needs exactly TransactionID, TransactionDT, transaction and identity.")
    identifier = record["TransactionID"]
    require(isinstance(identifier, str) and 0 < len(identifier) <= MAX_ID_LENGTH
            and all(c.isalnum() or c in "-_" for c in identifier)
            and not identifier.startswith("demo-"),
            "TransactionID must be 1-64 letters, digits, hyphens or underscores, not starting with demo-.")
    moment = record["TransactionDT"]
    require(type(moment) in (int, float) and math.isfinite(moment) and moment >= 0,
            "TransactionDT must be a non-negative number of seconds.")
    require(isinstance(record["transaction"], dict), "transaction must be an object.")
    require(all(key in record["transaction"] for key in evidence_tools.TX_FIELDS),
            "transaction is missing evidence fields.")
    require(record["identity"] is None or isinstance(record["identity"], dict), "identity must be an object or null.")
    return record


def scoring_request(record):
    return {key: record[key] for key in ("TransactionID", "transaction", "identity")}


def record_fingerprint(record):
    return hash_value(record)


def event_facts(transaction):
    facts = {key: transaction[key] for key in evidence_tools.TX_FIELDS}
    amount = facts["TransactionAmt"]
    if type(amount) in (int, float):
        amount = repr(float(amount)) if isinstance(amount, float) else str(amount)
    facts["TransactionAmt"] = evidence_tools.amount_text(amount)
    for key in ("card1", "ProductCD"):
        if facts[key] is not None:
            facts[key] = str(facts[key]).strip() or None
    return facts


def build_evidence(identifier, moment, facts, identity, history, observed_start):
    """Evidence for one received transaction.

    history holds (TransactionID, TransactionDT, facts) for earlier received
    transactions; observed_start is when this service began receiving them.
    """
    events = [*history, (identifier, moment, facts)]
    require(len({event[0] for event in events}) == len(events), "Duplicate transaction in evidence.")
    require(all(event[1] < moment for event in history), "Evidence history must be strictly earlier.")
    device = None
    if identity:
        device = (identity.get("DeviceType"), identity.get("DeviceInfo"))
    with tempfile.TemporaryDirectory(prefix="received-evidence-") as temporary:
        directory = Path(temporary)
        database = directory / "context.sqlite"
        with closing(sqlite3.connect(database)) as connection:
            with connection:
                connection.execute("CREATE TABLE transactions(tid TEXT PRIMARY KEY, dt REAL NOT NULL, "
                                   "amount TEXT NOT NULL, card1 TEXT, facts_json TEXT NOT NULL)")
                connection.execute("CREATE TABLE identities(tid TEXT PRIMARY KEY, device_type TEXT, device_info TEXT)")
                for tid, dt, row in sorted(events, key=lambda event: (event[1], event[0])):
                    connection.execute("INSERT INTO transactions VALUES (?,?,?,?,?)",
                                       (tid, dt, row["TransactionAmt"], row["card1"], canonical(row)))
                if device is not None:
                    connection.execute("INSERT INTO identities VALUES (?,?,?)", (identifier, *device))
        record = {"size_bytes": database.stat().st_size, "sha256": evidence_tools.digest(database)}
        runtime_hash = evidence_tools.digest(evidence_tools.__file__)
        manifest = {
            "schema_version": 1, "kind": evidence_tools.KIND, "status": "PASS",
            "window_seconds": evidence_tools.WINDOW, "database": record, "runtime_sha256": runtime_hash,
            "store_version": hashlib.sha256((record["sha256"] + ":" + runtime_hash).encode()).hexdigest(),
            "observed_start_DT": min(observed_start, moment), "provenance": {"received_by_service": True},
        }
        (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with evidence_tools.EvidenceStore(directory) as store:
            result = store.case(identifier).evidence()
    case_summary.validate_evidence(result)
    return result


def fixture_result(identifier):
    return {"TransactionID": identifier, "fraud_score": FIXTURE_SCORE, "model_version": None,
            "feature_set": None, "score_kind": "illustrative_fixture_score",
            "source": "synthetic_fixture", "model_executed": False}


def model_result(output):
    return {**output, "source": "verified_v3_model", "model_executed": True}


def make_case(record, result, history, observed_start):
    """A case in the same shape as the demo case, marked as received rather than synthetic."""
    identifier = record["TransactionID"]
    require(result["TransactionID"] == identifier, "Scoring case mismatch.")
    evidence = build_evidence(identifier, record["TransactionDT"], event_facts(record["transaction"]),
                              record["identity"], history, observed_start)
    summary = case_summary.make_summary(evidence)
    references = case_summary.verify_summary(summary, evidence)
    return {"schema_version": 1, "transaction_id": identifier, "synthetic": False, "source": "received",
            "request_sha256": record_fingerprint(record), "evidence_sha256": case_summary.evidence_hash(evidence),
            "scoring": result, "risk_band": risk_band(result["fraud_score"]), "band_policy": BANDS,
            "evidence": evidence, "summary": summary,
            "summary_checks": {"status": "PASS", "references_checked": references},
            "investigation_mode": "deterministic_template", "llm_called": False}
