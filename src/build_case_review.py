"""Build an offline analyst review from an existing agent trace; no inference."""

import argparse
import hashlib
import html
import json
from pathlib import Path
import sys
import tempfile

import case_summary as template
from investigation_tools import EvidenceStore, read_json, require

VERSION = "analyst_review_v1"


def sha(value):
    return hashlib.sha256(value).hexdigest()


def escaped(value):
    return html.escape(str(value), quote=True)


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=True, allow_nan=False) + "\n", encoding="utf-8")


def inspect_trace(trace):
    require(trace.get("schema_version") == 1 and trace.get("kind") == "anthropic_investigation_trial"
            and trace.get("status") in ("PASS", "FAIL"), "Expected a completed Anthropic PASS or FAIL trace.")
    evidence = trace.get("case_evidence")
    require(isinstance(evidence, dict), "Trace has no case evidence.")
    template.validate_evidence(evidence)
    require(trace.get("transaction_id") == evidence["transaction_id"], "Trace and evidence case differ.")
    require(template.evidence_hash(evidence) == trace.get("evidence_sha256"), "Evidence hash mismatch.")
    # Display old failed drafts faithfully, including a wrong model-written ID.
    # Do not re-grade historical runs using a newer agent implementation.
    if "draft" in trace:
        requests = trace.get("requests")
        require(isinstance(requests, list) and requests, "Draft has no recorded request.")
        response = requests[-1].get("response", {})
        texts = [block.get("text") for block in response.get("content", []) if block.get("type") == "text"]
        require(len(texts) == 1 and isinstance(texts[0], str), "Draft has no single recorded response text.")
        # Parse with the same strict duplicate-key/nonfinite rules as read_json.
        def pairs(items):
            result = {}
            for key, value in items:
                require(key not in result, "Duplicate response JSON key.")
                result[key] = value
            return result
        def constant(value):
            raise ValueError("Nonstandard response JSON number.")
        parsed = json.loads(texts[0], object_pairs_hook=pairs, parse_constant=constant)
        require(template.canonical(parsed) == template.canonical(trace["draft"]), "Draft differs from raw response.")
    if trace["status"] == "PASS":
        require("draft" in trace and "summary" in trace
                and template.canonical(trace["summary"]) == template.canonical(trace["draft"]),
                "PASS trace must preserve its accepted draft unchanged.")
    else:
        require("summary" not in trace, "FAIL trace must not publish an accepted summary.")
    return evidence, template.make_summary(evidence)


def render_page(trace, summary, metadata):
    def references(items, model=False):
        if not isinstance(items, list):
            return ""
        lines = []
        for ref in items:
            if not isinstance(ref, dict):
                continue
            value = ref.get("value_json") if model else template.canonical(ref.get("value"))
            lines.append("<li><code>" + escaped(ref.get("path", "")) + "</code> = <code>" + escaped(value) + "</code></li>")
        return "<details><summary>Citations</summary><ul>" + "".join(lines) + "</ul></details>"

    facts = "".join("<article><p>" + escaped(c["text"]) + "</p>" + references(c["evidence"]) + "</article>"
                    for c in summary["claims"])
    facts += "<details><summary>Evidence limitations</summary><ul>" + "".join(
        "<li>" + escaped(v) + "</li>" for v in summary["limitations"]) + "</ul></details>"
    draft = trace.get("draft")
    model_parts = []
    if isinstance(draft, dict):
        model_parts.append("<p>Model-written case ID: <code>" + escaped(draft.get("transaction_id", "missing")) + "</code></p>")
        observations = draft.get("observations", [])
        if isinstance(observations, list):
            for index, finding in enumerate(observations):
                if isinstance(finding, dict):
                    model_parts.append("<article><h3>Observation " + str(index + 1) + "</h3><p>" + escaped(finding.get("text", "")) + "</p>"
                                       + references(finding.get("references"), True) + "</article>")
        assessment = draft.get("assessment")
        if isinstance(assessment, dict):
            model_parts.append("<article><h3>Assessment</h3><p>" + escaped(assessment.get("text", "")) + "</p>"
                               + references(assessment.get("references"), True) + "</article>")
        for key, title in (("uncertainties", "Uncertainties"), ("next_steps", "Proposed next steps")):
            values = draft.get(key)
            if isinstance(values, list):
                model_parts.append("<h3>" + title + "</h3><ol>" + "".join("<li>" + escaped(v) + "</li>" for v in values) + "</ol>")
        model_parts.append("<p>Model recommendation: <strong>" + escaped(draft.get("recommended_action", "missing")) + "</strong></p>")
    else:
        model_parts.append("<p>No structured draft is available. Review the recorded failure in the source trace.</p>")
    if "draft" in trace:
        model_parts.append("<details><summary>Complete original draft JSON</summary><pre>" + escaped(
            json.dumps(draft, indent=2, ensure_ascii=False, allow_nan=False)) + "</pre></details>")
    scope = ("Matched to the local evidence store." if metadata["database_replay"] == "PASS" else
             "Rendered from the recorded evidence snapshot; the local database was not checked.")
    # Escaping '<' prevents source text closing a script element. This block
    # contains only application metadata; model/source text is HTML-escaped above.
    payload = json.dumps(metadata, ensure_ascii=True, allow_nan=False).replace("<", "\\u003c")
    page = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'none'; img-src 'none'; base-uri 'none'; form-action 'none'">
<title>Case __CASE__ — analyst review</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f3f5f8;color:#182334;font:16px/1.55 system-ui,sans-serif}
header,main{max-width:1440px;margin:auto;padding:24px}header{padding-bottom:8px}h1{margin:4px 0;font-size:30px}
h2{font-size:22px;margin-top:0}h3{font-size:16px;margin-bottom:4px}.eyebrow{font-weight:650;color:#52647b}
.notice{padding:14px 18px;border-left:4px solid #b56b09;background:#fff4df;border-radius:6px}
.columns{display:grid;grid-template-columns:1fr 1fr;gap:22px;margin:22px 0}.panel{background:white;padding:24px;border:1px solid #d8dfe8;border-radius:10px}
article{border-bottom:1px solid #e1e6ee;padding:10px 0 16px}article:first-of-type{padding-top:0}p{margin:8px 0}details{margin:12px 0}summary{cursor:pointer;color:#24577d}
code,pre{font:13px/1.5 ui-monospace,monospace;overflow-wrap:anywhere}pre{white-space:pre-wrap}li{margin:7px 0}
label{display:block;font-weight:600;margin:14px 0 5px}input,select,textarea{width:100%;font:inherit;padding:9px;border:1px solid #aab8c8;border-radius:5px}textarea{min-height:100px}
button{font:inherit;background:#174e77;color:white;border:0;border-radius:5px;padding:10px 16px;cursor:pointer;margin-top:16px}
.finding{padding:14px;background:#f3f5f8;border-radius:6px;margin:14px 0}.secondary{background:#52647b}small{display:block;color:#52647b}
@media(max-width:850px){.columns{grid-template-columns:1fr}header,main{padding:16px}.panel{padding:18px}}
@media print{body{background:white}.columns{display:block}.panel{margin-bottom:18px}button{display:none}}
</style></head><body>
<header><div class="eyebrow">Fraud review · development workspace</div><h1>Case __CASE__</h1>
<p>Recorded agent result: <strong>__STATUS__</strong> · Human review: <strong>not yet recorded on this page</strong></p>
<div class="notice">An agent PASS checks structure and citation values. It does not establish that the explanation is correct or that its recommendations are useful.</div>
<p>__ERROR__</p></header><main>
<div class="columns"><section class="panel"><h2>Recorded facts</h2><p>Application-generated deterministic template. __SCOPE__</p>__FACTS__</section>
<section class="panel"><h2>AI draft — unreviewed</h2><p>Original model wording. No manual corrections have been substituted.</p>__DRAFT__</section></div>
<section class="panel"><h2>Record your review</h2><p>Assess the draft against the facts. These notes do not change the agent output or make a fraud decision.</p>
<label for="reviewer">Reviewer initials or identifier</label><input id="reviewer" maxlength="100" autocomplete="off">
<label for="verdict">Draft review outcome</label><select id="verdict"><option value="not_reviewed">Not reviewed</option><option value="needs_revision">Needs revision</option><option value="suitable_for_human_review">Suitable for analyst use with human oversight</option><option value="unusable">Unusable</option></select>
<div id="findings"></div><button class="secondary" id="add" type="button">Add finding</button>
<label for="notes">Overall review notes</label><textarea id="notes" maxlength="12000"></textarea>
<button id="download" type="button">Download review record</button><p id="message" role="status"></p>
<small>Edits are held in this page only. Download the JSON record to save them before closing or refreshing. Nothing is uploaded. This is development review, not a blinded rating interface.</small>
</section><details><summary>Provenance and checks</summary><pre>__META__</pre></details>
</main><script id="metadata" type="application/json">__PAYLOAD__</script>
<script>
'use strict';
const metadata = JSON.parse(document.getElementById('metadata').textContent);
function addFinding(){
  const row = document.createElement('div'); row.className = 'finding';
  for(const [key,label] of [['section','Draft section (for example, observation 8)'],['path','Supporting evidence path'],['comment','Finding and reason']]){
    const wrapper=document.createElement('label');wrapper.textContent=label;
    const field=document.createElement(key==='comment'?'textarea':'input');field.dataset.key=key;field.maxLength=4000;
    wrapper.appendChild(field);row.appendChild(wrapper);
  }
  document.getElementById('findings').appendChild(row);
}
document.getElementById('add').addEventListener('click',addFinding);addFinding();
document.getElementById('download').addEventListener('click',()=>{
  const reviewer=document.getElementById('reviewer').value.trim();
  const outcome=document.getElementById('verdict').value;
  const message=document.getElementById('message');
  if(!reviewer||outcome==='not_reviewed'){message.textContent='Enter your reviewer identifier and select a review outcome.';return;}
  const findings=Array.from(document.querySelectorAll('.finding')).map(row=>Object.fromEntries(Array.from(row.querySelectorAll('[data-key]')).map(field=>[field.dataset.key,field.value.trim()]))).filter(item=>Object.values(item).some(Boolean));
  if(findings.some(item=>!item.section||!item.comment)){message.textContent='Each finding needs a section and a reason.';return;}
  const notes=document.getElementById('notes').value.trim();
  if(['needs_revision','unusable'].includes(outcome)&&!findings.length&&!notes){message.textContent='Record a reason for this outcome.';return;}
  const record={schema_version:1,kind:'human_case_review',review_version:metadata.review_version,transaction_id:metadata.transaction_id,trace_sha256:metadata.trace_sha256,evidence_sha256:metadata.evidence_sha256,draft_sha256:metadata.draft_sha256,reviewer,reviewed_at_utc:new Date().toISOString(),outcome,findings,notes,blinded:false,attribution:'human_review',agent_output_modified:false};
  const blob=new Blob([JSON.stringify(record,null,2)+'\\n'],{type:'application/json'});
  const url=URL.createObjectURL(blob);const link=document.createElement('a');link.href=url;link.download='review-'+metadata.transaction_id.replace(/[^a-zA-Z0-9_-]/g,'_')+'.json';link.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);message.textContent='Download requested. Keep the JSON file with your review evidence.';
});
</script></body></html>"""
    values = {"CASE": escaped(metadata["transaction_id"]), "STATUS": escaped(trace["status"]),
              "ERROR": escaped(trace.get("error", "")), "SCOPE": escaped(scope), "FACTS": facts,
              "DRAFT": "".join(model_parts), "META": escaped(json.dumps(metadata, indent=2)), "PAYLOAD": payload}
    # One replacement pass prevents source text that resembles a marker from
    # being interpreted as a later template substitution.
    import re
    return re.sub(r"__(CASE|STATUS|ERROR|SCOPE|FACTS|DRAFT|META|PAYLOAD)__", lambda m: values[m.group(1)], page)


def build(trace_path, output, store_path=None):
    trace_path, output = Path(trace_path), Path(output)
    require(not output.exists() and not output.is_symlink(), "Output already exists; choose a fresh directory.")
    require(output.resolve() not in trace_path.resolve().parents and output.resolve() != trace_path.resolve(),
            "Output cannot contain or replace the input trace.")
    raw = trace_path.read_bytes()
    trace = read_json(trace_path)
    require(sha(raw) == sha(trace_path.read_bytes()), "Trace changed while reading.")
    evidence, summary = inspect_trace(trace)
    replay = "NOT_RUN"
    if store_path is not None:
        store_path = Path(store_path)
        require(store_path.resolve() != output.resolve() and store_path.resolve() not in output.resolve().parents
                and output.resolve() not in store_path.resolve().parents, "Output must be outside the evidence store.")
        with EvidenceStore(store_path) as store:
            require(store.manifest["store_version"] == trace.get("store_version"), "Trace and store versions differ.")
            require(template.canonical(store.case(trace["transaction_id"]).evidence()) == template.canonical(evidence),
                    "Trace evidence differs from database replay.")
        replay = "PASS"
    metadata = {"schema_version": 1, "kind": "offline_case_review_build", "status": "PASS", "review_version": VERSION,
                "transaction_id": trace["transaction_id"], "trace_sha256": sha(raw),
                "evidence_sha256": template.evidence_hash(evidence),
                "draft_sha256": sha(template.canonical(trace["draft"]).encode()) if "draft" in trace else None,
                "template_sha256": sha(template.canonical(summary).encode()), "template_version": template.TEMPLATE_VERSION,
                "recorded_agent_status": trace["status"], "database_replay": replay,
                "human_review_status": "NOT_RECORDED", "blinded": False, "llm_called": False,
                "implementation_sha256": {name: sha(Path(__file__).with_name(name).read_bytes()) for name in (
                    "build_case_review.py", "case_summary.py", "investigation_tools.py")},
                "limitations": ["Build PASS is not agent or human-review approval.",
                                "Recorded agent checks are not re-evaluated against a different agent version.",
                                "Hashes establish consistency with supplied artifacts, not independent source authenticity."]}
    page = render_page(trace, summary, metadata)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="case-review-", dir=output.parent) as temporary:
        stage = Path(temporary) / "output"
        stage.mkdir()
        (stage / "trace.json").write_bytes(raw)
        write_json(stage / "recorded-evidence.json", evidence)
        write_json(stage / "deterministic-summary.json", summary)
        if "draft" in trace:
            write_json(stage / "agent-draft.json", trace["draft"])
        (stage / "index.html").write_text(page, encoding="utf-8")
        metadata["files"] = {p.name: {"sha256": sha(p.read_bytes()), "size_bytes": p.stat().st_size}
                             for p in sorted(stage.iterdir())}
        write_json(stage / "review-build.json", metadata)
        require(not output.exists() and not output.is_symlink(), "Output appeared during build.")
        stage.rename(output)
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--store", type=Path, help="Optional verified local context store for independent database replay")
    args = parser.parse_args()
    try:
        report = build(args.trace, args.output, args.store)
        print(f"Review build: PASS\nCase: {report['transaction_id']}\nDatabase replay: {report['database_replay']}")
        print(f"No LLM called. Open: {args.output / 'index.html'}")
        return 0
    except (Exception, KeyboardInterrupt) as error:
        print(f"Review build: FAIL\n{type(error).__name__}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
