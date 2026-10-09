"""Verify real-model parity and review persistence in disposable Docker containers.

Never operates on the Compose service or its review volume. No cloud or LLM calls.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, ProxyHandler
import uuid

ROOT = Path(__file__).resolve().parents[2]
KIND = "workspace_container_verification"
HOST = "127.0.0.1:8765"
IMAGE_FILES = [
    "requirements.workspace.txt",
    *[f"src/{name}.py" for name in (
        "api", "database", "analyst_workspace", "workspace_store", "local_review_demo",
        "investigation_tools", "case_summary", "fraud_scoring", "fraud_scoring_native",
        "run_container_workspace")],
    *[f"src/local_review_assets/{name}" for name in ("index.html", "app.css", "app.js")],
    *[f"src/models/scoring-model-v3/{name}" for name in
      ("model.ubj", "manifest.json", "preprocessing.json", "synthetic-request.json")],
    "data/synthetic/local-review-case.json",
]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fingerprints():
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in IMAGE_FILES}


def expected_case():
    sys.path.insert(0, str(ROOT / "src"))
    from local_review_demo import prepare_case
    return prepare_case(ROOT / "data/synthetic/local-review-case.json",
                        ROOT / "src/models/scoring-model-v3", "model")


def check_case(actual, expected):
    require(actual["scoring"]["model_executed"] is True
            and actual["scoring"]["source"] == "verified_v3_model", "Container did not execute the verified model.")
    require({k: v for k, v in actual.items() if k != "review"} == expected,
            "Container case differs from local real-model scoring/evidence. Do not loosen checks or substitute fixture scores.")


class API:
    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"
        self.opener = build_opener(ProxyHandler({}))

    def request(self, path, payload=None, token=None):
        # Disposable tests use an ephemeral published port. Preserve the app's
        # fixed logical Host/Origin; the browser uses Compose's port 8765.
        headers = {"Host": HOST}
        body = None
        if payload is not None:
            body = json.dumps(payload, allow_nan=False).encode()
            headers.update({"Content-Type": "application/json", "Origin": f"http://{HOST}"})
        if token:
            headers["X-Review-Token"] = token
        request = Request(self.base + path, data=body, headers=headers)
        try:
            response = self.opener.open(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            content = response.read(2_000_001)
            require(len(content) <= 2_000_000, "Unexpected response size.")
            return response.status, json.loads(content)

    def ok(self, path, payload=None, token=None):
        status, value = self.request(path, payload, token)
        require(status == 200, f"Unexpected HTTP {status} at {path}.")
        return value


class DockerTrial:
    def __init__(self, image):
        self.tag = image
        self.owner = str(uuid.uuid4())
        self.volume = "fraud-review-check-" + self.owner
        self.names = []
        self.volume_attempted = False
        self.image_id = None

    def command(self, *arguments, timeout=30):
        result = subprocess.run(["docker", *arguments], capture_output=True, text=True, timeout=timeout)
        require(result.returncode == 0,
                f"docker {arguments[0]} failed (exit {result.returncode}): {result.stderr.strip()[:500]}")
        return result.stdout.strip()

    def inspect(self, kind, name):
        # Missing resources are normal during cleanup; daemon errors are not.
        result = subprocess.run(["docker", kind, "inspect", name],
                                capture_output=True, text=True, timeout=30)
        if result.returncode:
            if "no such" in result.stderr.lower():
                return None
            raise RuntimeError(f"Cannot inspect owned {kind}; cleanup is incomplete.")
        return json.loads(result.stdout)[0]

    def open(self):
        self.image_id = self.command("image", "inspect", "--format", "{{.Id}}", self.tag)
        require(self.image_id.startswith("sha256:"), "Unexpected image ID.")
        require(self.inspect("volume", self.volume) is None, "Verification volume already exists.")
        self.volume_attempted = True
        self.command("volume", "create", "--label", "fraud-review-check=" + self.owner, self.volume)
        info = self.inspect("volume", self.volume)
        require(info is not None and (info.get("Labels") or {}).get("fraud-review-check") == self.owner,
                "Verification volume ownership differs; refusing to mount it.")

    def start(self):
        name = self.volume + "-" + str(len(self.names) + 1)
        require(self.inspect("container", name) is None, "Verification container already exists.")
        self.names.append(name)  # Also clean up a container whose start failed.
        identifier = self.command(
            "run", "--detach", "--pull=never", "--platform=linux/amd64", "--name", name,
            "--label", "fraud-review-check=" + self.owner,
            "--publish", "127.0.0.1::8765", "--mount", f"type=volume,src={self.volume},dst=/state",
            "--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m,mode=1777",
            "--cap-drop=ALL", "--security-opt=no-new-privileges:true", "--pids-limit=128",
            "--memory=2g", "--cpus=1", self.image_id)
        config = self.inspect("container", name)
        binding = config["NetworkSettings"]["Ports"]["8765/tcp"]
        require(len(binding) == 1 and binding[0]["HostIp"] == "127.0.0.1", "Container is not loopback-only.")
        require(config["Config"]["User"] == "10001:10001" and config["HostConfig"]["ReadonlyRootfs"],
                "Container user/root-filesystem protection differs.")
        api = API(int(binding[0]["HostPort"]))
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            try:
                status, health = api.request("/health")
                if status == 200:
                    require(health["status"] == "ready" and health["scoring_mode"] == "model", "Unexpected readiness.")
                    return name, identifier, api
            except (URLError, TimeoutError, ConnectionError):
                pass
            running = self.command("container", "inspect", "--format", "{{.State.Running}}", name)
            require(running == "true", f"Container exited during startup; inspect its build and runtime configuration ({name}).")
            time.sleep(0.25)
        raise TimeoutError("Container did not become ready within 90 seconds.")

    def remove_container(self, name):
        info = self.inspect("container", name)
        if info is None:
            return
        require((info["Config"].get("Labels") or {}).get("fraud-review-check") == self.owner,
                "Refusing cleanup of an unowned container.")
        if info["State"]["Running"]:
            self.command("stop", "--time", "15", name)
        self.command("rm", name)
        require(self.inspect("container", name) is None, "Verification container was not removed.")

    def close(self):
        errors = []
        for name in self.names:
            try:
                self.remove_container(name)
            except Exception as error:
                errors.append(str(error))
        if self.volume_attempted:
            try:
                info = self.inspect("volume", self.volume)
                if info:
                    require((info.get("Labels") or {}).get("fraud-review-check") == self.owner,
                            "Refusing cleanup of an unowned volume.")
                    self.command("volume", "rm", self.volume)
            except Exception as error:
                errors.append(str(error))
        if errors:
            raise RuntimeError("Cleanup incomplete: " + "; ".join(errors))


def exercise(trial, expected, hashes, report):
    trial.open()
    report["image_id"] = trial.image_id
    first_name, first_id, api = trial.start()
    # Check the actual image contents, not just the tag or one matching score.
    code = ("import hashlib,json,pathlib; names=" + repr(IMAGE_FILES)
            + "; print(json.dumps({n:hashlib.sha256(pathlib.Path('/app',n).read_bytes()).hexdigest() for n in names}))")
    in_image = json.loads(trial.command("exec", first_name, "python", "-c", code))
    require(in_image == hashes, "Image files differ from this checkout. Rebuild before verification.")
    report["image_packages"] = trial.command("exec", first_name, "python", "-m", "pip", "freeze").splitlines()
    report["docker_versions"] = json.loads(trial.command("version", "--format", "{{json .}}"))
    path = "/api/cases/" + expected["transaction_id"]
    first = api.ok(path)
    check_case(first, expected)
    require(first["review"]["revision"] == 0, "Verification storage was not fresh.")
    token = api.ok("/api/session")["write_token"]
    payload = {"status": "in_review", "note": "Synthetic container persistence check.",
               "expected_revision": 0, "request_id": str(uuid.uuid4())}
    require(api.request(path + "/reviews", payload)[0] == 403, "Missing write token was accepted.")
    saved = api.ok(path + "/reviews", payload, token)
    require(saved["replayed"] is False and saved["case"]["review"]["revision"] == 1, "Review not saved.")
    retry = api.ok(path + "/reviews", payload, token)
    require(retry["replayed"] is True and retry["case"] == saved["case"], "Retry changed the review.")
    trial.remove_container(first_name)
    _, second_id, reopened = trial.start()
    require(second_id != first_id, "Container was not replaced.")
    restored = reopened.ok(path)
    require(restored == saved["case"], "Review history or case changed across container replacement.")
    check_case(restored, expected)
    next_token = reopened.ok("/api/session")["write_token"]
    require(next_token != token, "Session token did not rotate.")
    stale = {**payload, "request_id": str(uuid.uuid4())}
    require(reopened.request(path + "/reviews", stale, next_token)[0] == 409, "Stale review was accepted.")
    require(reopened.ok(path) == restored, "Rejected write changed the saved review.")
    report.update(checks={name: "PASS" for name in (
        "image_files_match_checkout", "local_real_model_case_equality", "loopback_nonroot_readonly",
        "review_saved", "duplicate_retry_idempotent", "history_survives_container_replacement",
        "session_rotates", "missing_token_rejected", "stale_revision_rejected")},
        model_version=expected["scoring"]["model_version"],
        fraud_score=expected["scoring"]["fraud_score"], containers_replaced=1)


def write_report(path, report):
    temporary = path.with_name(path.name + ".tmp-" + str(uuid.uuid4()))
    try:
        temporary.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def run(image, report_path, *, expected_loader=expected_case, trial_factory=DockerTrial):
    require(not report_path.is_symlink(), "Report cannot be a symlink.")
    if report_path.exists():
        require(json.loads(report_path.read_text(encoding="utf-8")).get("kind") == KIND,
                "Existing report belongs to another stage; it was preserved.")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report = {"schema_version": 1, "kind": KIND, "status": "RUNNING",
              "started_utc": datetime.now(timezone.utc).isoformat(), "image_reference": image,
              "test_population": "one synthetic case, real V3 model",
              "llm_called": False, "test_performance_evaluated": False,
              "limitations": ["Local single-user SQLite workflow; no AWS, authentication, HA or load test.",
                              "One-case cross-platform parity is not full validation replay.",
                              "The base image tag and OS packages are not pinned to immutable digests."]}
    write_report(report_path, report)
    trial = None
    try:
        hashes = fingerprints()
        report["input_sha256"] = hashes
        expected = expected_loader()  # Full host model integrity/environment checks.
        trial = trial_factory(image)
        exercise(trial, expected, hashes, report)
        require(fingerprints() == hashes, "Checkout changed during verification.")
        report["status"] = "PASS"
    except (Exception, KeyboardInterrupt) as error:
        report.update(status="FAIL", error=f"{type(error).__name__}: {error}")
    finally:
        if trial is not None:
            try:
                trial.close()
                report["cleanup"] = "PASS"
            except Exception as error:
                report.update(status="FAIL", cleanup="FAIL", cleanup_error=str(error))
        report["finished_utc"] = datetime.now(timezone.utc).isoformat()
        write_report(report_path, report)
    print(f"Container verification: {report['status']}\nEvidence: {report_path}")
    if report.get("error"):
        print(report["error"], file=sys.stderr)
    if report.get("cleanup_error"):
        print(report["cleanup_error"], file=sys.stderr)
    return 0 if report["status"] == "PASS" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", default="fraud-review-workspace:local")
    parser.add_argument("--report", type=Path, default=ROOT / "evidence/workspace-container.json")
    args = parser.parse_args()
    if args.report.suffix != ".json" or args.report.resolve().parent != (ROOT / "evidence").resolve():
        parser.error("Use a separate .json report directly inside the repository evidence directory.")
    try:
        return run(args.image, args.report)
    except (ValueError, OSError) as error:
        print(f"Container verification could not write evidence: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
