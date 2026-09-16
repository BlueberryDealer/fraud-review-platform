"""Build and verify deterministic summaries against a recorded investigation store."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import case_summary as template
import investigation_tools as investigation
from investigation_tools import EvidenceStore, digest, read_json, require

KIND = "template_summary_build"


def atomic_json(value, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent,
                                     prefix="template-report-", suffix=".tmp", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(value, stream, indent=2, ensure_ascii=True, allow_nan=False)
            stream.write("\n")
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def fingerprint(path):
    require(path.is_file() and not path.is_symlink(), f"Missing or linked input: {path.name}.")
    return {"size_bytes": path.stat().st_size, "sha256": digest(path)}


def execute(args, report, stage):
    paths = [args.context_report, args.store / "manifest.json", args.store / "context.sqlite",
             args.store / "case-evidence.jsonl", Path(__file__), Path(template.__file__), Path(investigation.__file__)]
    before = {str(path): fingerprint(path) for path in paths}
    reference = read_json(args.context_report)
    require(reference.get("schema_version") == 1 and reference.get("kind") == "investigation_context_build"
            and reference.get("status") == "PASS" and reference.get("model_fitted") is False
            and reference.get("test_performance_evaluated") is False and reference.get("llm_called") is False,
            "A successful development-only investigation build is required.")
    require(digest(args.store / "manifest.json") == reference["output_manifest_sha256"], "Context manifest changed.")
    cases, citations = set(), 0
    print("Verifying context and replaying recorded case evidence...", flush=True)
    with EvidenceStore(args.store) as store:
        manifest = store.manifest
        require(manifest["store_version"] == reference["store_version"]
                and manifest["provenance"] == reference["provenance"]
                and manifest["case_evidence"] == reference["case_evidence"]
                and manifest["database"] == reference["database"], "Context reference mismatch.")
        expected = manifest["case_evidence"]
        require(fingerprint(args.store / "case-evidence.jsonl") == {k: expected[k] for k in ("size_bytes", "sha256")}, "Case evidence changed.")
        with (args.store / "case-evidence.jsonl").open(encoding="utf-8") as source, (stage / "summaries.jsonl").open("w", encoding="utf-8", newline="") as output:
            for line in source:
                # Duplicate keys are rejected before any case can be accepted.
                def pairs(items):
                    result = {}
                    for key, value in items:
                        require(key not in result, "Duplicate evidence key.")
                        result[key] = value
                    return result
                evidence = json.loads(line, object_pairs_hook=pairs)
                identifier = evidence["transaction_id"]
                require(identifier not in cases, "Duplicate case ID.")
                cases.add(identifier)
                replay = store.case(identifier).evidence()
                require(template.canonical(evidence) == template.canonical(replay), "Recorded evidence differs from database replay.")
                summary = template.make_summary(replay)
                citations += template.verify_summary(summary, replay)
                output.write(template.canonical(summary) + "\n")
        require(len(cases) > 0 and len(cases) == expected["rows"] == reference["review_cases"], "Case population mismatch.")
    require(all(fingerprint(path) == before[str(path)] for path in paths), "An input changed during summary generation.")
    record = fingerprint(stage / "summaries.jsonl")
    output_manifest = {"schema_version": 1, "kind": KIND, "status": "PASS", "rows": len(cases),
                       "template_version": template.TEMPLATE_VERSION, "files": {"summaries.jsonl": record},
                       "context_manifest_sha256": digest(args.store / "manifest.json"),
                       "template_sha256": digest(template.__file__)}
    atomic_json(output_manifest, stage / "manifest.json")
    report.update(review_cases=len(cases), evidence_replays=len(cases), citation_values_checked=citations,
                  checks={"recorded_evidence_matches_store": "PASS", "fixed_template_and_citations": "PASS",
                          "case_population": "PASS", "inputs_unchanged": "PASS"},
                  inputs=before, files={"summaries.jsonl": record},
                  output_manifest_sha256=digest(stage / "manifest.json"), output_directory=str(args.output))


def within(path, directory):
    return path.resolve() == directory.resolve() or directory.resolve() in path.resolve().parents


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name, default in {
        "store": ROOT / "data/processed/investigation-context-v1",
        "context-report": ROOT / "evidence/investigation-context.json",
        "output": ROOT / "data/processed/template-summaries-v1",
        "report": ROOT / "evidence/template-summaries.json",
    }.items():
        parser.add_argument(f"--{name}", type=Path, default=default)
    args = parser.parse_args()
    protected = [args.context_report, Path(__file__), Path(template.__file__), Path(investigation.__file__)]
    if args.output.exists() or args.output.is_symlink():
        parser.error("Output exists; use a fresh output directory.")
    if args.report.suffix != ".json" or args.report.is_symlink() or within(args.report, args.output):
        parser.error("Report must be a separate JSON file.")
    if any(within(path, args.store) for path in (args.output, args.report)) or within(args.store, args.output):
        parser.error("Outputs overlap the context store.")
    if any(within(path, args.output) or args.report.resolve() == path.resolve()
           or args.report.exists() and path.exists() and args.report.samefile(path) for path in protected):
        parser.error("Outputs overlap protected inputs.")
    if args.report.exists():
        try:
            require(read_json(args.report).get("kind") == KIND, "Existing report belongs to another stage.")
        except (ValueError, OSError) as error:
            parser.error(str(error))
    report = {"schema_version": 1, "kind": KIND, "status": "RUNNING",
              "run_time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "environment": {"python": platform.python_version()},
              "reproduction_command": ".\\.venv\\Scripts\\python.exe analytics/build_template_summaries.py",
              "arguments": {key: str(value) for key, value in vars(args).items()},
              "template_version": template.TEMPLATE_VERSION,
              "llm_called": False, "model_fitted": False, "test_performance_evaluated": False,
              "limitations": ["Fixed wording and a constant manual-review action; no independent risk assessment.",
                              "Checks verify deterministic template slots and citations, not arbitrary LLM prose entailment.",
                              "Validation queue cases are a development population, not a blinded evaluation sample.",
                              "No model scores, labels or ranks enter the summaries; operational provenance is in this report.",
                              "No human rating, LLM comparison or cloud deployment is performed."]}
    try:
        atomic_json(report, args.report)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="template-summary-", dir=args.output.parent) as temporary:
            stage = Path(temporary) / "output"
            stage.mkdir()
            execute(args, report, stage)
            require(not args.output.exists(), "Output appeared during the build.")
            stage.rename(args.output)
        report["status"] = "PASS"
    except (Exception, KeyboardInterrupt) as error:
        report["status"] = "FAIL"
        report["error"] = f"{type(error).__name__}: {error}"
    report["finished_time_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        atomic_json(report, args.report)
    except OSError as error:
        print(f"Could not save evidence: {error}", file=sys.stderr)
        return 1
    if report["status"] != "PASS":
        print(f"Template summaries: FAIL\n{report['error']}", file=sys.stderr)
        return 1
    print(f"Template summaries: PASS\nCases: {report['review_cases']:,}\nEvidence replay and citation checks: PASS")
    print(f"No LLM called; test performance not evaluated.\nEvidence: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
