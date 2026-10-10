"""Loopback-only synthetic scoring → evidence → persisted analyst review demo.

Default model mode uses the unchanged, verified V3 runtime. Fixture mode uses an
explicitly labelled illustrative score and needs only the standard library.
Neither mode calls an LLM, updates fraud labels, or deploys a cloud service.
"""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import secrets
import sqlite3
import sys
import tempfile
import threading
from urllib.parse import urlsplit
import uuid

import case_summary
import investigation_tools as evidence_tools

ROOT = Path(__file__).resolve().parents[1]
ASSETS = Path(__file__).with_name("local_review_assets")
STATUSES = ("in_review", "needs_information", "escalated", "closed_no_action")
CLOSED = "closed_no_action"  # final until reopened as in_review
KIND = "local_review_demo"
BANDS = {"kind": "illustrative_demo_bands", "medium_from": 0.30, "high_from": 0.70,
         "validated_operational_policy": False}
MAX_BODY = 8192


def require(condition, message):
    if not condition:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def hash_value(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def loads(text):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "Duplicate JSON key.")
            result[key] = value
        return result
    def constant(_):
        raise ValueError("Nonstandard JSON number.")
    return json.loads(text, object_pairs_hook=pairs, parse_constant=constant)


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".review-", suffix=".tmp", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(json.dumps(value, indent=2, ensure_ascii=True, allow_nan=False) + "\n")
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def risk_band(score):
    require(type(score) in (int, float) and math.isfinite(score) and 0 <= score <= 1,
            "Expected a finite score between 0 and 1.")
    return "High" if score >= BANDS["high_from"] else "Medium" if score >= BANDS["medium_from"] else "Low"


def build_evidence(sample):
    """Use the real case-scoped evidence runtime over explicitly synthetic events."""
    require(sample.get("schema_version") == 1 and sample.get("kind") == "synthetic_local_review_case"
            and sample.get("synthetic") is True, "Only the documented synthetic sample is supported.")
    request = sample["request"]
    require(isinstance(request, dict) and set(request) == {"TransactionID", "transaction", "identity"},
            "Invalid synthetic scoring request.")
    identifier = request["TransactionID"]
    require(isinstance(identifier, str) and identifier.startswith("demo-")
            and len(identifier) < 100 and all(c.isalnum() or c in "-_" for c in identifier), "Invalid demo case ID.")
    tx = request["transaction"]
    require(isinstance(tx, dict) and all(key in tx for key in evidence_tools.TX_FIELDS), "Missing evidence fields.")
    require(request["identity"] is None, "This first synthetic case requires missing identity.")
    current_time = sample["TransactionDT"]
    require(type(current_time) in (int, float) and math.isfinite(current_time) and current_time >= 0,
            "Invalid synthetic event time.")
    require(isinstance(sample["history"], list) and len(sample["history"]) <= 100, "Invalid synthetic history.")
    events = []
    for event in sample["history"]:
        require(isinstance(event, dict) and set(event) == {"TransactionID", "TransactionDT", "TransactionAmt", "card1"},
                "Invalid synthetic history fields.")
        require(isinstance(event["TransactionID"], str) and event["TransactionID"].startswith("demo-"), "Invalid history ID.")
        t = event["TransactionDT"]
        require(type(t) in (int, float) and math.isfinite(t) and 0 <= t < current_time, "History must be strictly earlier.")
        require(event["card1"] is None or isinstance(event["card1"], str) and event["card1"].strip() == event["card1"]
                and event["card1"], "Invalid grouping value.")
        facts = dict.fromkeys(evidence_tools.TX_FIELDS)
        facts.update(TransactionAmt=evidence_tools.amount_text(event["TransactionAmt"]), card1=event["card1"])
        events.append((event["TransactionID"], t, facts))
    facts = {k: tx[k] for k in evidence_tools.TX_FIELDS}
    evidence_tools.amount_text(facts["TransactionAmt"])
    events.append((identifier, current_time, facts))
    require(len({event[0] for event in events}) == len(events), "Duplicate synthetic event IDs.")
    with tempfile.TemporaryDirectory(prefix="review-evidence-") as temporary:
        directory = Path(temporary)
        database = directory / "context.sqlite"
        with closing(sqlite3.connect(database)) as connection:
            with connection:
                connection.execute("CREATE TABLE transactions(tid TEXT PRIMARY KEY, dt REAL NOT NULL, amount TEXT NOT NULL, card1 TEXT, facts_json TEXT NOT NULL)")
                connection.execute("CREATE TABLE identities(tid TEXT PRIMARY KEY, device_type TEXT, device_info TEXT)")
                for tid, dt, row in sorted(events):
                    connection.execute("INSERT INTO transactions VALUES (?,?,?,?,?)",
                                       (tid, dt, row["TransactionAmt"], row["card1"], canonical(row)))
        record = {"size_bytes": database.stat().st_size, "sha256": evidence_tools.digest(database)}
        runtime_hash = evidence_tools.digest(evidence_tools.__file__)
        atomic_json(directory / "manifest.json", {
            "schema_version": 1, "kind": evidence_tools.KIND, "status": "PASS", "window_seconds": evidence_tools.WINDOW,
            "database": record, "runtime_sha256": runtime_hash,
            "store_version": hashlib.sha256((record["sha256"] + ":" + runtime_hash).encode()).hexdigest(),
            "observed_start_DT": min(event[1] for event in events), "provenance": {"synthetic": True}})
        with evidence_tools.EvidenceStore(directory) as store:
            result = store.case(identifier).evidence()
    case_summary.validate_evidence(result)
    return result


def prepare_case(sample_path, bundle, scoring):
    sample = evidence_tools.read_json(sample_path)
    evidence = build_evidence(sample)
    request = sample["request"]
    require(scoring in ("model", "fixture"), "Unsupported scoring mode.")
    if scoring == "model":
        from fraud_scoring_native import Scorer
        scorer = Scorer(bundle)
        output = scorer.score([request])[0]
        require(output["TransactionID"] == request["TransactionID"], "Scoring case mismatch.")
        result = {**output, "source": "verified_v3_model", "model_executed": True}
    else:
        result = {"TransactionID": request["TransactionID"], "fraud_score": 0.72,
                  "model_version": None, "feature_set": None,
                  "score_kind": "illustrative_fixture_score", "source": "synthetic_fixture", "model_executed": False}
    band = risk_band(result["fraud_score"])
    summary = case_summary.make_summary(evidence)
    references = case_summary.verify_summary(summary, evidence)
    return {"schema_version": 1, "transaction_id": request["TransactionID"], "synthetic": True,
            "request_sha256": hash_value(request), "evidence_sha256": case_summary.evidence_hash(evidence),
            "scoring": result, "risk_band": band, "band_policy": BANDS,
            "evidence": evidence, "summary": summary, "summary_checks": {"status": "PASS", "references_checked": references},
            "investigation_mode": "deterministic_template", "llm_called": False}


class Conflict(ValueError):
    pass


class ReviewStore:
    """Mutable analyst state; immutable scoring/evidence are kept separately."""
    def __init__(self, directory, case):
        self.directory = Path(directory)
        require(not self.directory.is_symlink(), "State directory cannot be a symlink.")
        marker = self.directory / "owner.json"
        if self.directory.exists():
            require(self.directory.is_dir(), "State must be a directory.")
            require(not any(self.directory.iterdir()) or marker.is_file(), "Refusing an unrelated state directory.")
        self.directory.mkdir(parents=True, exist_ok=True)
        expected_marker = {"kind": KIND, "schema_version": 1}
        if marker.exists():
            require(not marker.is_symlink() and evidence_tools.read_json(marker) == expected_marker, "Unrecognised state owner.")
        else:
            atomic_json(marker, expected_marker)
        self.database = self.directory / "review.sqlite"
        require(not self.database.is_symlink(), "State database cannot be a symlink.")
        self.case_id = case["transaction_id"]
        encoded, fingerprint = canonical(case), hash_value(case)
        with closing(self.connect()) as connection:
            with connection:
                connection.execute("CREATE TABLE IF NOT EXISTS cases(id TEXT PRIMARY KEY, immutable_json TEXT NOT NULL, immutable_sha TEXT NOT NULL, status TEXT NOT NULL, revision INTEGER NOT NULL)")
                connection.execute("CREATE TABLE IF NOT EXISTS reviews(id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT NOT NULL REFERENCES cases(id), revision INTEGER NOT NULL, status TEXT NOT NULL, note TEXT NOT NULL, actor TEXT NOT NULL, created_utc TEXT NOT NULL, request_id TEXT NOT NULL, request_json TEXT NOT NULL, UNIQUE(case_id, revision), UNIQUE(case_id, request_id))")
                old = connection.execute("SELECT immutable_sha, immutable_json FROM cases WHERE id=?", (self.case_id,)).fetchone()
                if old:
                    require(old["immutable_sha"] == fingerprint and old["immutable_json"] == encoded,
                            "Case/model/evidence differs from saved state. Choose a new --state-dir; old decisions are preserved.")
                else:
                    require(connection.execute("SELECT COUNT(*) FROM cases").fetchone()[0] == 0, "State belongs to another sample.")
                    connection.execute("INSERT INTO cases VALUES (?,?,?,?,?)", (self.case_id, encoded, fingerprint, "awaiting_review", 0))

    def connect(self):
        connection = sqlite3.connect(self.database, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA trusted_schema=OFF")
        return connection

    def get_case(self, identifier):
        with closing(self.connect()) as connection:
            row = connection.execute("SELECT * FROM cases WHERE id=?", (identifier,)).fetchone()
            if row is None:
                raise KeyError("Unknown case.")
            immutable = loads(row["immutable_json"])
            require(hash_value(immutable) == row["immutable_sha"], "Stored case integrity mismatch.")
            reviews = [dict(r) for r in connection.execute(
                "SELECT revision,status,note,actor,created_utc FROM reviews WHERE case_id=? ORDER BY revision DESC", (identifier,))]
        return {**immutable, "review": {"status": row["status"], "revision": row["revision"], "history": reviews}}

    def save_review(self, identifier, payload):
        require(isinstance(payload, dict) and set(payload) == {"status", "note", "expected_revision", "request_id"}, "Unexpected review fields.")
        require(payload["status"] in STATUSES, "Unsupported review status.")
        note = payload["note"]
        require(isinstance(note, str) and 1 <= len(note.strip()) <= 2000 and "\x00" not in note, "Supply a note of 1–2000 characters.")
        require(type(payload["expected_revision"]) is int and payload["expected_revision"] >= 0, "Invalid expected revision.")
        require(isinstance(payload["request_id"], str) and str(uuid.UUID(payload["request_id"])) == payload["request_id"], "Invalid request ID.")
        encoded = canonical(payload)
        with closing(self.connect()) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute("SELECT revision, status FROM cases WHERE id=?", (identifier,)).fetchone()
                if row is None:
                    raise KeyError("Unknown case.")
                previous = connection.execute("SELECT request_json FROM reviews WHERE case_id=? AND request_id=?", (identifier, payload["request_id"])).fetchone()
                if previous:
                    if previous[0] != encoded:
                        raise Conflict("This request ID was already used for a different decision.")
                    replayed = True
                else:
                    if row[0] != payload["expected_revision"]:
                        raise Conflict("Another review was saved. Reopen the case before submitting again.")
                    if row[1] == CLOSED and payload["status"] != "in_review":
                        raise Conflict("This case is closed. Reopen it as In review, with a note, before changing it.")
                    revision = row[0] + 1
                    connection.execute("INSERT INTO reviews(case_id,revision,status,note,actor,created_utc,request_id,request_json) VALUES (?,?,?,?,?,?,?,?)",
                                       (identifier, revision, payload["status"], note.strip(), "local-demo-analyst", utc(), payload["request_id"], encoded))
                    connection.execute("UPDATE cases SET status=?, revision=? WHERE id=?", (payload["status"], revision, identifier))
                    replayed = False
        return {"case": self.get_case(identifier), "replayed": replayed}


def evaluation(bundle):
    path = ROOT / "evidence/native-scoring-export.json"
    if not path.is_file():
        return None
    result = evidence_tools.read_json(path)
    if result.get("status") != "PASS" or result.get("bundle", {}).get("manifest_sha256") != evidence_tools.digest(Path(bundle) / "manifest.json"):
        return None
    return {"scope": "recorded_validation", "rows": result["validation"]["rows"],
            "metrics": result["validation"]["metrics"], "test_evaluated": False}


class DemoServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, store, port=0, recorded_evaluation=None):
        self.store = store
        self.token = secrets.token_urlsafe(32)
        self.recorded_evaluation = recorded_evaluation
        super().__init__(("127.0.0.1", port), Handler)
        self.origin = "http://127.0.0.1:" + str(self.server_port)


class Handler(BaseHTTPRequestHandler):
    server_version = "LocalReviewDemo"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *_):
        # Do not emit query strings, request bodies, notes or the local write token.
        pass

    def respond(self, status, value, content_type="application/json; charset=utf-8"):
        body = canonical(value).encode() if content_type.startswith("application/json") else value
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(body)

    def allowed_host(self):
        if self.headers.get("Host") != self.server.origin.removeprefix("http://"):
            self.respond(403, {"error": "Host not allowed."})
            return False
        return True

    def do_GET(self):
        if not self.allowed_host():
            return
        path = urlsplit(self.path).path
        try:
            assets = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"), "/app.css": ("app.css", "text/css; charset=utf-8")}
            if path in assets:
                filename, content_type = assets[path]
                return self.respond(200, (ASSETS / filename).read_bytes(), content_type)
            if path == "/api/session":
                return self.respond(200, {"write_token": self.server.token, "actor": "local-demo-analyst",
                                          "authentication": "local_single_user_demo", "evaluation": self.server.recorded_evaluation})
            if path == "/health":
                with closing(self.server.store.connect()) as connection:
                    connection.execute("SELECT 1").fetchone()
                return self.respond(200, {"status": "ok", "scope": "local_demo"})
            if path == "/api/cases":
                case = self.server.store.get_case(self.server.store.case_id)
                return self.respond(200, [{"transaction_id": case["transaction_id"], "scoring": case["scoring"],
                                          "risk_band": case["risk_band"], "review": case["review"], "synthetic": True}])
            parts = path.strip("/").split("/")
            if len(parts) == 3 and parts[:2] == ["api", "cases"]:
                return self.respond(200, self.server.store.get_case(parts[2]))
            self.respond(404, {"error": "Not found."})
        except KeyError:
            self.respond(404, {"error": "Unknown case."})
        except Exception:
            self.respond(500, {"error": "Local read failed. Inspect the state and restart."})

    def do_POST(self):
        if not self.allowed_host():
            return
        if self.headers.get("Origin") != self.server.origin or not secrets.compare_digest(self.headers.get("X-Review-Token", ""), self.server.token):
            return self.respond(403, {"error": "Same-origin write token required."})
        if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
            return self.respond(415, {"error": "JSON request required."})
        parts = urlsplit(self.path).path.strip("/").split("/")
        if len(parts) != 4 or parts[:2] != ["api", "cases"] or parts[3] != "reviews":
            return self.respond(404, {"error": "Not found."})
        try:
            require(self.headers.get("Transfer-Encoding") is None, "Transfer encoding is not supported.")
            require(len(self.headers.get_all("Content-Length", [])) == 1, "One content length is required.")
            length = int(self.headers["Content-Length"])
            require(0 < length <= MAX_BODY, "Review request is too large or empty.")
            raw = self.rfile.read(length)
            require(len(raw) == length, "Incomplete request.")
            result = self.server.store.save_review(parts[2], loads(raw.decode("utf-8")))
            self.respond(200, result)
        except Conflict as error:
            self.respond(409, {"error": str(error)})
        except KeyError:
            self.respond(404, {"error": "Unknown case."})
        except (ValueError, TypeError, AttributeError, OverflowError):
            self.respond(400, {"error": "Invalid review: check status, note, revision and request ID."})
        except Exception:
            self.respond(500, {"error": "Local write failed. Reopen the case to check its saved state."})


def request(server, method, path, payload=None, authorised=True):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
    try:
        headers = {"Content-Type": "application/json", "Origin": server.origin}
        if authorised:
            headers["X-Review-Token"] = server.token
        connection.request(method, path, canonical(payload) if payload is not None else None, headers)
        response = connection.getresponse()
        return response.status, loads(response.read().decode())
    finally:
        connection.close()


def verify_workflow(state_dir, case):
    """Real loopback HTTP requests and a stopped/recreated server + DB connection."""
    require(not Path(state_dir).exists(), "Verification needs a fresh --state-dir to preserve previous reviews.")
    store = ReviewStore(state_dir, case)
    original_hash = hash_value(case)
    payload = {"status": "needs_information", "note": "Synthetic verification: obtain additional context before deciding.",
               "expected_revision": 0, "request_id": str(uuid.uuid4())}
    server = DemoServer(store)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    path = "/api/cases/" + case["transaction_id"]
    try:
        status, before = request(server, "GET", path)
        require(status == 200 and before["review"]["revision"] == 0, "Initial case read failed.")
        denied, _ = request(server, "POST", path + "/reviews", payload, authorised=False)
        require(denied == 403, "Unauthorised local write was not rejected.")
        status, saved = request(server, "POST", path + "/reviews", payload)
        require(status == 200 and saved["case"]["review"]["revision"] == 1, "Review write failed.")
        status, repeated = request(server, "POST", path + "/reviews", payload)
        require(status == 200 and repeated["replayed"] and repeated["case"]["review"]["revision"] == 1, "Duplicate write was not idempotent.")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    restarted = DemoServer(ReviewStore(state_dir, case))
    thread = threading.Thread(target=restarted.serve_forever, daemon=True)
    thread.start()
    try:
        status, reopened = request(restarted, "GET", path)
        require(status == 200 and reopened["review"]["status"] == payload["status"]
                and len(reopened["review"]["history"]) == 1
                and reopened["review"]["history"][0]["note"] == payload["note"], "Review did not survive restart.")
        immutable = {k: v for k, v in reopened.items() if k != "review"}
        require(hash_value(immutable) == original_hash, "Review changed scoring or evidence.")
    finally:
        restarted.shutdown()
        restarted.server_close()
        thread.join(timeout=5)
    return {"http_case_read": "PASS", "write_token_rejection": "PASS", "review_saved": "PASS",
            "duplicate_request_idempotency": "PASS", "review_survives_server_restart": "PASS",
            "scoring_and_evidence_unchanged": "PASS", "template_citations": "PASS", "review_revision": 1}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scoring", choices=("model", "fixture"), default="model")
    parser.add_argument("--sample", type=Path, default=ROOT / "data/synthetic/local-review-case.json")
    parser.add_argument("--bundle", type=Path, default=ROOT / "src/models/scoring-model-v3")
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Port must be between 1024 and 65535.")
    if args.report and not args.verify:
        parser.error("--report is only used with --verify.")
    state_dir = args.state_dir or ROOT / "data/processed" / ("local-review-" + args.scoring + ("-check-v1" if args.verify else "-v1"))
    report_path = args.report or ROOT / "evidence" / ("local-review-" + args.scoring + ".json")
    protected = [args.sample, Path(__file__), Path(case_summary.__file__), Path(evidence_tools.__file__),
                 ROOT / "src/fraud_scoring.py", ROOT / "src/fraud_scoring_native.py", *ASSETS.glob("*"),
                 *(args.bundle / n for n in ("model.ubj", "manifest.json", "preprocessing.json", "synthetic-request.json")),
                 ROOT / "evidence/native-scoring-export.json"]
    if any(state_dir.resolve() == p.resolve() or state_dir.resolve() in p.resolve().parents for p in protected):
        parser.error("State directory cannot contain project inputs.")
    if args.verify:
        if report_path.suffix != ".json" or report_path.is_symlink() or state_dir.resolve() in report_path.resolve().parents or report_path.resolve() == state_dir.resolve() or any(report_path.resolve() == p.resolve() or report_path.exists() and p.exists() and report_path.samefile(p) for p in protected):
            parser.error("Report must be a separate JSON file outside state and inputs.")
        if report_path.exists():
            try:
                require(evidence_tools.read_json(report_path).get("kind") == KIND, "Existing report belongs to another stage.")
            except (ValueError, OSError) as error:
                parser.error(str(error))
    report = {"schema_version": 1, "kind": KIND, "status": "RUNNING", "run_time_utc": utc(),
              "scoring_mode": args.scoring, "synthetic": True, "llm_called": False,
              "test_performance_evaluated": False, "python": sys.version.split()[0],
              "arguments": {"sample": str(args.sample), "bundle": str(args.bundle), "state_dir": str(state_dir)},
              "limitations": ["Local single-user demonstration, not cloud authentication or deployment.",
                              "Risk bands are illustrative, not a validated alert policy.",
                              "Fixture mode does not run XGBoost; template mode does not run an LLM.",
                              "The restart check does not simulate power loss or cloud failover."]}
    try:
        if args.verify:
            atomic_json(report_path, report)
        case = prepare_case(args.sample, args.bundle, args.scoring)
        if args.verify:
            report.update(checks=verify_workflow(state_dir, case), scoring=case["scoring"],
                          case_id=case["transaction_id"], case_sha256=hash_value(case),
                          input_sha256=evidence_tools.digest(args.sample),
                          implementation_sha256={p.name: evidence_tools.digest(p) for p in protected if p.is_file() and p.suffix in (".py", ".html", ".js", ".css")},
                          status="PASS", finished_time_utc=utc())
            atomic_json(report_path, report)
            print("Local review verification: PASS")
            print("HTTP workflow, citation checks, duplicate-write protection and saved review after restart: PASS")
            print("Scoring: " + case["scoring"]["source"] + "; no LLM called.")
            print("Evidence: " + str(report_path))
            return 0
        server = DemoServer(ReviewStore(state_dir, case), args.port, evaluation(args.bundle))
        print("Local review demo: " + server.origin, flush=True)
        print("Scoring: " + case["scoring"]["source"] + "; investigation: deterministic template; synthetic data only.", flush=True)
        print("Review database: " + str(state_dir / "review.sqlite"), flush=True)
        print("Press Ctrl+C to stop. Restart the same command to reopen saved decisions.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0
    except (Exception, KeyboardInterrupt) as error:
        if args.verify:
            report.update(status="FAIL", error=f"{type(error).__name__}: {error}", finished_time_utc=utc())
            atomic_json(report_path, report)
        print(f"Local review failed: {type(error).__name__}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
