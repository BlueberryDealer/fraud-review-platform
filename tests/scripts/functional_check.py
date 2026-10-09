"""Exercise the analyst review workflow end to end against a running workspace.

Run against the deployed service through its load balancer:

    python tests/scripts/functional_check.py --base http://<load-balancer-dns> \
        --expect-storage postgresql --out evidence/aws/<date>-functional.txt

Behind Cognito sign-in, sign in with a browser, copy the request's Cookie header
from the browser's developer tools into the FUNCTIONAL_CHECK_COOKIE environment
variable, and add --insecure if the certificate is self-signed. The cookie is sent
only to --base and is never printed or saved.

Each check sends the requests a browser would and states the expected and actual
result. The checks save real reviews, each marked "Functional check", so the
case history records that the test ran. The write token is never printed.
"""

import argparse
import os
import ssl
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

UNKNOWN_CASE = "functional-check-no-such-case"


class SignInRequired(OSError):
    """The load balancer redirected to sign-in: no session cookie, or an expired one."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Client:
    def __init__(self, base, timeout=10, cookie=None, insecure=False):
        self.base = base.rstrip("/")
        parts = urllib.parse.urlsplit(self.base)
        self.origin = f"{parts.scheme}://{parts.netloc}"
        self.timeout = timeout
        self.token = None
        self.cookie = cookie
        context = ssl.create_default_context()
        if insecure:  # a self-signed certificate: encrypted, but the server is not verified
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        self.opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context), NoRedirect)

    def call(self, method, path, body=None, content_type="application/json"):
        headers = {"Accept": "application/json"}
        if self.cookie:
            headers["Cookie"] = self.cookie
        data = None
        if method == "POST":
            headers["Origin"] = self.origin
            headers["X-Review-Token"] = self.token or ""
            headers["Content-Type"] = content_type
            data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                status, raw, kind = response.status, response.read(), response.headers.get("Content-Type", "")
        except urllib.error.HTTPError as error:
            if error.code in (301, 302, 303, 307, 308):
                target = error.headers.get("Location", "")
                error.close()
                if "amazoncognito.com" in target:
                    raise SignInRequired("redirected to sign-in; set FUNCTIONAL_CHECK_COOKIE from a signed-in browser") from None
                raise OSError(f"redirected to {urllib.parse.urlsplit(target).scheme or 'another'} address; use the https:// address") from None
            status, raw, kind = error.code, error.read(), error.headers.get("Content-Type", "")
        if "json" in kind:
            try:
                return status, json.loads(raw.decode("utf-8"))
            except ValueError:
                pass
        return status, raw.decode("utf-8", errors="replace")

    def review(self, case, status, note, revision, request_id=None, **extra):
        payload = {"status": status, "note": note, "expected_revision": revision,
                   "request_id": request_id or str(uuid.uuid4()), **extra}
        return self.call("POST", f"/api/cases/{urllib.parse.quote(case)}/reviews", payload), payload


def run(base, expect_storage=None, cookie=None, insecure=False):
    client = Client(base, cookie=cookie, insecure=insecure)
    results = []

    def check(code, description, expected, actual, passed):
        results.append({"id": code, "check": description, "expected": expected,
                        "actual": actual, "passed": bool(passed)})
        return bool(passed)

    status, body = client.call("GET", "/livez")
    check("F1", "Service is alive", "200 alive", f"{status} {body.get('status') if isinstance(body, dict) else body}",
          status == 200 and isinstance(body, dict) and body.get("status") == "alive")

    status, body = client.call("GET", "/health")
    storage = body.get("storage") if isinstance(body, dict) else None
    check("F2", "Service is ready and reports its storage",
          f"200 ready{', ' + expect_storage if expect_storage else ''}", f"{status} {storage}",
          status == 200 and body.get("status") == "ready" and (expect_storage is None or storage == expect_storage))

    status, body = client.call("GET", "/")
    check("F3", "Analyst workspace page loads", "200 page", f"{status} page",
          status == 200 and isinstance(body, str) and "Fraud review" in body)

    status, body = client.call("GET", "/api/session")
    client.token = body.get("write_token") if isinstance(body, dict) else None
    check("F4", "Session issues a write token (value not shown)", "200 with token of 32+ characters",
          f"{status} {'token issued' if client.token and len(client.token) >= 32 else 'no valid token'}",
          status == 200 and bool(client.token) and len(client.token) >= 32)

    status, body = client.call("GET", "/api/cases")
    case = body[0]["transaction_id"] if status == 200 and isinstance(body, list) and body else None
    check("F5", "Review queue lists at least one case", "200, 1 or more cases",
          f"{status}, {len(body) if isinstance(body, list) else 0} case(s)", case is not None)
    if case is None:
        return results

    status, body = client.call("GET", f"/api/cases/{urllib.parse.quote(case)}")
    try:
        score = body["scoring"]["fraud_score"]
        revision, history = body["review"]["revision"], len(body["review"]["history"])
    except (KeyError, TypeError):
        score = revision = history = None
    check("F6", "Case shows a model score and its review history", "200, score between 0 and 1",
          f"{status}, score {score}, revision {revision}, {history} history entries",
          status == 200 and isinstance(score, (int, float)) and 0 <= score <= 1 and isinstance(revision, int))
    if revision is None:
        return results

    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    note = f"Functional check {stamp}: workflow verified end to end."
    (status, body), saved = client.review(case, "in_review", note, revision)
    new = body.get("case", {}).get("review", {}) if isinstance(body, dict) else {}
    check("F7", "Valid review is saved as the next revision", f"200, revision {revision + 1}, not a replay",
          f"{status}, revision {new.get('revision')}, replayed {body.get('replayed') if isinstance(body, dict) else None}",
          status == 200 and new.get("revision") == revision + 1 and body.get("replayed") is False
          and len(new.get("history", [])) == history + 1 and new["history"][0]["note"] == note)

    (status, body), _ = client.review(case, "in_review", note, revision, request_id=saved["request_id"])
    again = body.get("case", {}).get("review", {}) if isinstance(body, dict) else {}
    check("F8", "Retrying the same request does not save it twice", f"200, replayed, revision still {revision + 1}",
          f"{status}, replayed {body.get('replayed') if isinstance(body, dict) else None}, revision {again.get('revision')}",
          status == 200 and body.get("replayed") is True and again.get("revision") == revision + 1)

    (status, _), _ = client.review(case, "in_review", note + " Changed.", revision, request_id=saved["request_id"])
    check("F9", "A request ID cannot be reused for a different decision", "409", str(status), status == 409)

    (status, _), _ = client.review(case, "escalated", "Stale revision.", revision)
    check("F10", "Saving over someone else's newer review is refused", "409", str(status), status == 409)

    current = revision + 1
    for code, description, kwargs in (
            ("F11", "Unknown review status is rejected", {"status": "approved", "note": "Invalid status."}),
            ("F12", "Blank note is rejected", {"status": "in_review", "note": "   "}),
            ("F13", "Note over 2,000 characters is rejected", {"status": "in_review", "note": "x" * 2001}),
    ):
        (status, _), _ = client.review(case, kwargs["status"], kwargs["note"], current)
        check(code, description, "400", str(status), status == 400)

    (status, _), _ = client.review(case, "in_review", "Unexpected field.", current, decision="approve")
    check("F14", "Unexpected fields are rejected", "400", str(status), status == 400)

    (status, _), _ = client.review(UNKNOWN_CASE, "in_review", "Unknown case.", 0)
    check("F15", "Review for an unknown case is rejected", "404", str(status), status == 404)

    status, _ = client.call("POST", f"/api/cases/{urllib.parse.quote(case)}/reviews",
                            b"status=in_review", content_type="text/plain")
    check("F16", "Non-JSON request body is rejected", "415", str(status), status == 415)

    seen = []
    for _ in range(6):
        status, body = client.call("GET", f"/api/cases/{urllib.parse.quote(case)}")
        review = body.get("review", {}) if isinstance(body, dict) else {}
        latest = review.get("history", [{}])[0].get("note") if review.get("history") else None
        seen.append((status, review.get("revision"), latest == note))
    check("F17", "Saved review is returned on every one of 6 reloads", f"6 of 6 show revision {current}",
          f"{sum(1 for s, r, n in seen if s == 200 and r == current and n)} of 6",
          all(s == 200 and r == current and n for s, r, n in seen))
    return results


def report(results, base_label, started):
    passed = sum(r["passed"] for r in results)
    lines = [f"Functional check run {started} against {base_label}",
             f"Result: {'PASS' if passed == len(results) else 'FAIL'}, {passed} of {len(results)} checks passed", ""]
    for r in results:
        lines.append(f"{r['id']:4s} {'PASS' if r['passed'] else 'FAIL'}  {r['check']}")
        lines.append(f"      expected {r['expected']}; actual {r['actual']}")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", required=True, help="e.g. http://my-alb-123.ap-southeast-1.elb.amazonaws.com")
    parser.add_argument("--expect-storage", choices=("postgresql", "sqlite"))
    parser.add_argument("--label", default="the deployed service",
                        help="How the target is described in the output; the address itself is not recorded.")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--insecure", action="store_true",
                        help="Accept a self-signed certificate; traffic is still encrypted.")
    args = parser.parse_args()
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        results = run(args.base, args.expect_storage, os.environ.get("FUNCTIONAL_CHECK_COOKIE") or None, args.insecure)
    except SignInRequired as error:
        print(f"Sign-in required: {error}.", file=sys.stderr)
        return 2
    except OSError as error:
        print(f"Could not reach the service: {error}. Check the address and that your IP is allowed.", file=sys.stderr)
        return 2
    text = report(results, args.label, started)
    print(text, end="")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
        print(f"Saved: {args.out}")
    return 0 if results and all(r["passed"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
