# Direct Anthropic investigation pilot

This component calls Anthropic's Messages API from a bounded Python agent. It uses
existing case-scoped investigation tools to retrieve evidence, then requests a
structured analyst summary. The pilot is evidence-only: the model is not given
fraud labels, XGBoost scores or queue ranks. No model is trained by this component.

## Requirements

Use the existing Python 3.13 project environment. The runtime requires only the
Python standard library and the existing `src/investigation_tools.py` and
`src/case_summary.py`. No Anthropic package, Claude Code installation, Pro login,
OpenRouter account or extra Python dependency is required. Live inference requires
an Anthropic Console API key with model access and available API credit. This is
separate from a Claude Pro subscription.

The local store must already exist at
`data/processed/investigation-context-v1`. It is produced by
`analytics/build_investigation_context.py`. Tests construct a small synthetic store
and reuse `tests/test_case_summary.py`'s fixture; they need no real dataset or key.
Run commands from the repository root.

## Offline verification

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_anthropic_agent.py -v
```

To verify a case in an existing store without a network request:

```powershell
.\.venv\Scripts\python.exe src/anthropic_agent.py --transaction-id 3480693 --output data/processed/anthropic-pilot/dry-001 --dry-run
$LASTEXITCODE
```

Expected: `DRY_RUN_PASS`, exit code 0 and a `trace.json` in the specified output
directory. This checks evidence and local configuration only. It does not verify
API credentials, model availability, endpoint compatibility or reasoning quality.
Every invocation requires a fresh output directory, including after failure.

## Optional live execution

Create a project API key in the [Anthropic Console](https://platform.claude.com/).
Use a key scoped to the project's workspace, configure available spending controls,
and fund only the initial pilot. The runner uses `ANTHROPIC_API_KEY` from its process
environment. It does not read Claude subscription credentials or OpenRouter keys.
It uses the single-workspace key route; multi-workspace key selection is not
implemented in this pilot.

In PowerShell, enter the key at the masked prompt:

```powershell
$anthropicSecret = Read-Host "Anthropic API key" -AsSecureString
$env:ANTHROPIC_API_KEY = [System.Net.NetworkCredential]::new("", $anthropicSecret).Password
Remove-Variable anthropicSecret
```

Run one case first:

```powershell
.\.venv\Scripts\python.exe src/anthropic_agent.py --transaction-id 3480693 --output data/processed/anthropic-pilot/live-001
$LASTEXITCODE
```

Inspect the trace locally:

```powershell
$trial = Get-Content .\data\processed\anthropic-pilot\live-001\trace.json -Raw | ConvertFrom-Json
$trial | Select-Object status, transaction_id, llm_called, checks, error | ConvertTo-Json -Depth 6
$trial.requests | ForEach-Object { $_.response.usage } | ConvertTo-Json -Depth 6
$trial.summary | ConvertTo-Json -Depth 10
```

When finished, remove the key from this terminal session:

```powershell
Remove-Item Env:ANTHROPIC_API_KEY -ErrorAction SilentlyContinue
```

This does not revoke the key or erase it from the provider account. Credentials
belong in deployment secret storage for a future service, never in browser code.
End users of a future hosted application would not supply the provider key.

## Fixed experimental configuration

| Setting | Pilot value |
| --- | --- |
| Endpoint | `https://api.anthropic.com/v1/messages` |
| API version | `2023-06-01` |
| Model | `claude-sonnet-5`; requested and returned identity must match |
| Thinking | Adaptive; display omitted; medium effort |
| Temperature | Omitted; Sonnet 5 rejects non-default sampling settings |
| Output token limit | 4,096 per request, including reasoning; CLI permits 256–4,096 |
| Request limit | Four per case; zero automatic retries |
| HTTP timeout | 45 seconds per request |
| Response size limit | 2,000,000 bytes per response |
| Tools | Three read-only case-bound tools, each exactly once |
| Automatic model/provider fallback | None |

The HTTP timeout is a socket-operation timeout, not a guaranteed whole-case wall
clock deadline. Request and token bounds are not a monetary spending cap. A full
case can make several API requests, each including accumulated conversation input.
Reasoning output is billable even when its display is omitted. Usage fields are
recorded verbatim; dollar cost is not invented from incomplete token categories.
Use Console billing and the applicable model rates to reconcile actual charges.

Sonnet 5 is the first direct-API pilot candidate, not a proven winner. The previous
OpenRouter example configuration used Sonnet 4.5, so this is not a matched provider
comparison. Do not attribute any future differences solely to connection choice.

## Tool and output controls

The application binds every tool to the selected transaction and fixed historical
window. It allows no model-supplied transaction ID, SQL, URL or time cutoff. Each
returned tool batch is validated before any tool in that batch is executed. Tool
results must match the verified evidence snapshot. Native `tool_use` responses
are followed by one user message containing their corresponding `tool_result`
blocks. Opaque thinking signatures are passed back unchanged.

The API is asked to use a tool until all three have completed. The application
rejects early summaries and repeats. Afterward, tools are disabled and
`output_config.format` supplies the JSON schema. Only an `end_turn` response with
one JSON text block can become a summary. Truncation, refusal, unexpected tools,
model mismatch, missing usage and invalid citations stop the run.

Each observation and assessment must cite an approved scalar JSON Pointer and
its exact JSON-encoded value, preserving types. Advice is restricted to manual
review, requesting more information or escalation. It never executes a fraud
approval or blocking action.

**PASS validates protocol, structure and cited values. It does not establish that
free-form prose is supported by those citations or that advice is useful.** The
trace explicitly records `claim_entailment: NOT_EVALUATED` and
`recommendation_usefulness: NOT_EVALUATED`; human review is required.

## Evidence and reproducibility

The fresh run directory records RUNNING, PASS or FAIL checkpoints, settings,
Python version, source/prompt/schema hashes, store version, case evidence,
requests, raw API responses, token usage, timings, executed tools, draft output
and validation results. Authentication headers are not stored. An abrupt process
termination can leave RUNNING evidence; it is not a successful result. Inspect
case text and traces for suitability before sharing; they contain source values.

Fixed model identity does not guarantee byte-identical live output. Submission
reproducibility includes offline tests and the deterministic template baseline;
an integrated offline demonstration and clearly labelled recorded-response replay
are still required work. These tests do not substitute for live model evaluation.
This component implements neither AWS deployment nor blinded human evaluation.

## Technical references

Consulted 2026-09-15:

- [Messages endpoint and authentication](https://platform.claude.com/docs/en/api/overview)
- [Tool results and message ordering](https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls)
- [Structured output schema](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)
- [Sonnet 5 settings](https://platform.claude.com/docs/en/models/sonnet-5/overview)
- [Thinking and tool workflows](https://platform.claude.com/docs/en/build-with-claude/thinking-tool-workflows)
- [Model identity and infrastructure limitations](https://platform.claude.com/docs/en/about-claude/models/model-ids-and-versions)
