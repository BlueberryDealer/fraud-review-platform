"""Deterministic evidence summaries; no model, network call or fraud classification."""

import argparse
import hashlib
import json
import math
from pathlib import Path
import sys

from investigation_tools import DEFINITIONS, EvidenceStore, WINDOW, amount_text, require

TEMPLATE_VERSION = "evidence_template_v1"
ACTION = {"code": "manual_review", "text": "Review additional context before making a fraud decision.",
          "basis": "Fixed template policy for every case; not a case-specific risk assessment."}
LIMITATIONS = [
    "card1 is a shared code, not a verified unique card or customer; coded product and address meanings are not inferred.",
    "Currency is unspecified. Relative transaction times are not calendar timestamps.",
    "The supplied history window does not establish complete customer history. An empty window does not establish legitimacy or a first-ever purchase.",
    "Recorded card, device and email-domain values alone do not establish fraud, ownership or identity.",
]


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(",", ":"))


def evidence_hash(evidence):
    return hashlib.sha256(canonical(evidence).encode()).hexdigest()


def resolve(evidence, path):
    """Resolve a JSON Pointer; exact field/value support is distinct from prose entailment."""
    require(isinstance(path, str) and path.startswith("/"), "Invalid evidence pointer.")
    value = evidence
    for token in path[1:].split("/"):
        token = token.replace("~1", "/").replace("~0", "~")
        value = value[int(token)] if isinstance(value, list) else value[token]
    return value


def validate_evidence(evidence):
    require(set(evidence) == {"schema_version", "transaction_id", "transaction_facts",
                             "prior_card1_history", "recent_card1_transactions"}
            and evidence["schema_version"] == 1, "Unsupported case evidence.")
    identifier = evidence["transaction_id"]
    require(isinstance(identifier, str) and identifier and identifier == identifier.strip(), "Invalid case ID.")
    transaction = evidence["transaction_facts"]
    require(transaction["tool"] == "get_transaction_facts" and transaction["definitions"] == DEFINITIONS,
            "Unexpected fact definitions.")
    facts = transaction["facts"]
    require(set(facts) == set(DEFINITIONS), "Unexpected transaction facts, labels or scores.")
    require(type(facts["identity_record_present"]) is bool, "Invalid identity indicator.")
    for key in set(facts) - {"identity_record_present", "TransactionDT"}:
        value = facts[key]
        require(value is None or isinstance(value, str) and value and value == value.strip(), "Invalid source text.")
    amount_text(facts["TransactionAmt"])
    require(type(facts["TransactionDT"]) in (int, float) and math.isfinite(facts["TransactionDT"]), "Invalid time.")
    if not facts["identity_record_present"]:
        require(facts["DeviceType"] is None and facts["DeviceInfo"] is None, "Identity absence mismatch.")
    history = evidence["prior_card1_history"]
    require(history["tool"] == "get_prior_card1_history", "Unexpected history tool.")
    h = history["facts"]
    known = facts["card1"] is not None
    require(h["card1_group_available"] is known and history["grouping"]["value"] == facts["card1"]
            and history["grouping"]["field"] == "card1", "Grouping mismatch.")
    window = history["window"]
    require(window["seconds"] == WINDOW and window["upper_exclusive_DT"] == facts["TransactionDT"]
            and window["lower_inclusive_DT"] == facts["TransactionDT"] - WINDOW
            and type(window["window_within_observed_period"]) is bool, "History window mismatch.")
    count = h["card1_prior_24h_count"]
    require(history["status"] == ("available" if known else "unavailable_missing_group"), "History status mismatch.")
    if known:
        require(type(count) is int and count >= 0, "Invalid history count.")
        total = h["card1_prior_24h_amount_sum"]
        require(type(total) in (int, float) and math.isfinite(total) and total >= 0, "Invalid history sum.")
        if count == 0:
            require(total == 0, "Empty history must have zero sum.")
        else:
            for name in ("amount_mean", "amount_max", "first_DT", "last_DT"):
                value = h["card1_prior_24h_" + name]
                require(type(value) in (int, float) and math.isfinite(value), "Invalid history aggregate.")
            require(math.isclose(h["card1_prior_24h_amount_mean"], total / count, rel_tol=1e-12, abs_tol=1e-12), "History mean mismatch.")
            require(0 <= h["card1_prior_24h_amount_mean"] and h["card1_prior_24h_amount_max"] <= total
                    and (h["card1_prior_24h_amount_mean"] <= h["card1_prior_24h_amount_max"]
                         or math.isclose(h["card1_prior_24h_amount_mean"], h["card1_prior_24h_amount_max"], rel_tol=1e-12, abs_tol=1e-12)),
                    "History amounts inconsistent.")
            require(window["lower_inclusive_DT"] <= h["card1_prior_24h_first_DT"] <= h["card1_prior_24h_last_DT"] < facts["TransactionDT"], "History times inconsistent.")
    else:
        require(count is None and h["card1_prior_24h_amount_sum"] is None, "Missing group is unknown, not zero.")
    if not count:
        require(all(h["card1_prior_24h_" + name] is None for name in ("amount_mean", "amount_max", "first_DT", "last_DT")), "Empty or unavailable aggregates must be null.")
    # Reject forbidden metadata anywhere in the payload, while preserving literal source text.
    def check(value):
        if isinstance(value, dict):
            require(not {"isFraud", "fraud_score", "rank", "split", "model_version", "review_queue"}.intersection(value), "Forbidden evidence metadata.")
            for child in value.values():
                check(child)
        elif isinstance(value, list):
            for child in value:
                check(child)
    check(evidence)
    canonical(evidence)


def make_summary(evidence):
    """Render fixed slots from verified case evidence, retaining exact cited values."""
    validate_evidence(evidence)
    claims = []
    def add(pattern, *paths):
        values = [resolve(evidence, path) for path in paths]
        # JSON quoting keeps line breaks and source instructions inside literal values.
        shown = ["not supplied" if value is None else json.dumps(value, ensure_ascii=True, allow_nan=False) for value in values]
        claims.append({"claim_id": f"c{len(claims) + 1}", "text": pattern.format(*shown),
                       "evidence": [{"path": path, "value": value} for path, value in zip(paths, values)]})
    tx = "/transaction_facts/facts/"
    h = "/prior_card1_history/facts/"
    w = "/prior_card1_history/window/"
    add("Recorded amount: {0}; product code: {1}; card brand: {2}; funding/type category: {3}.",
        tx + "TransactionAmt", tx + "ProductCD", tx + "card4", tx + "card6")
    add("Recorded purchaser email domain: {0}; recipient email domain: {1}.", tx + "P_emaildomain", tx + "R_emaildomain")
    if evidence["transaction_facts"]["facts"]["identity_record_present"]:
        add("Identity record present: {0}; recorded device type: {1}; device information: {2}.",
            tx + "identity_record_present", tx + "DeviceType", tx + "DeviceInfo")
    else:
        add("Identity record present: {0}. Device details are unavailable because no identity record was supplied.", tx + "identity_record_present")
    facts = evidence["prior_card1_history"]["facts"]
    if not facts["card1_group_available"]:
        add("The card1 grouping value is {0}; prior matching-event history is unavailable.", tx + "card1")
    elif facts["card1_prior_24h_count"] == 0:
        add("For recorded card1 code {0}, the supplied 24-hour window contains {1} strictly earlier matching transactions.", tx + "card1", h + "card1_prior_24h_count")
    else:
        add("For recorded card1 code {0}, the supplied 24-hour window contains {1} strictly earlier matching transactions, with amount sum {2}, mean {3} and maximum {4}.",
            tx + "card1", h + "card1_prior_24h_count", h + "card1_prior_24h_amount_sum", h + "card1_prior_24h_amount_mean", h + "card1_prior_24h_amount_max")
    add("The window covers relative time {0} inclusive to {1} exclusive; window within the observed period: {2}.",
        w + "lower_inclusive_DT", w + "upper_exclusive_DT", w + "window_within_observed_period")
    return {"schema_version": 1, "transaction_id": evidence["transaction_id"],
            "summary_type": "deterministic_evidence_template", "template_version": TEMPLATE_VERSION,
            "evidence_sha256": evidence_hash(evidence), "claims": claims,
            "limitations": list(LIMITATIONS), "recommended_action": dict(ACTION)}


def verify_summary(summary, evidence):
    """Check exact template rendering and citations; not a general LLM claim evaluator."""
    require(canonical(summary) == canonical(make_summary(evidence)), "Summary differs from the fixed template or evidence.")
    return sum(len(claim["evidence"]) for claim in summary["claims"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--transaction-id", required=True)
    args = parser.parse_args()
    try:
        with EvidenceStore(args.store) as store:
            summary = make_summary(store.case(args.transaction_id).evidence())
        print(json.dumps(summary, indent=2, ensure_ascii=True, allow_nan=False))
        return 0
    except (Exception, KeyboardInterrupt) as error:
        print(f"Summary failed: {type(error).__name__}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
