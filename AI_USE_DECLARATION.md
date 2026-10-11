# AI use declaration

## Tools used

| Tool | Where used | Verification performed |
| --- | --- | --- |
| Claude (Anthropic), chat assistant | Drafting and revising code in `src/`, `analytics/` and `tests/`; the AWS runbook `src/infra/aws-deployment.md`; evidence records in `evidence/`; the confusion matrix script; step-by-step guidance during deployment and testing on AWS | Every code change runs the full automated suite (346 tests) on SQLite and PostgreSQL in continuous integration before use. Behaviour on AWS was checked by the team's own runs of the functional, security, resilience and monitoring tests, recorded with dates in `evidence/`. Figures quoted in documents were checked against the machine-generated JSON and text files they cite. Evidence files were checked for account IDs, addresses and email addresses before commit |
| Claude (Anthropic), chat assistant | Revising `report.pdf` against the project brief: restructuring sections to the required headings and page limit, updating results to match the dated records in `evidence/`, adding evidence screenshots as captioned figures, filling the reference list, and checking manifest paths and the submission structure | Every number, date and file path in the report was checked against the evidence record or configuration export it cites. The team reviewed the revised text and remains responsible for every claim |
| ChatGPT (OpenAI) | An earlier revision of the report: inspecting the supplied material, checking architecture descriptions and AWS pricing, and drafting additions | Pricing was checked against AWS's published price lists (report references [2]–[5]); test results were taken only from the team's dated records in `evidence/`, not from generated text |
| Gemini (Google) | Formatting and layout of the report | The team checked the formatted report against the source text and the evidence it cites |

AI output was treated as a draft. Design decisions, AWS configuration, test execution and
the final wording are the team's, and the team is responsible for every claim in the
submission.

## External code, baselines and datasets

| Source | Licence | How used | Modifications |
| --- | --- | --- | --- |
| IEEE-CIS Fraud Detection (Vesta Corporation), Kaggle | Competition rules | Model training and evaluation | Not redistributed; retrieval documented in `data/README.md` |
| XGBoost | Apache-2.0 | Fraud scoring model | None; used as a library |
| scikit-learn, pandas, NumPy, SciPy | BSD-3-Clause | Data preparation, baselines, metrics | None |
| FastAPI, Starlette, Uvicorn, Pydantic | MIT / BSD-3-Clause | Web service | None |
| psycopg | LGPL-3.0 | PostgreSQL driver | None; used unmodified as a library |
| boto3, botocore | Apache-2.0 | Sending cases to Amazon SQS | None |
| matplotlib | Matplotlib licence (PSF-based) | Confusion matrix chart | None |
| Python and the Debian container base image | PSF licence; Debian open-source licences | Runtime and container | None |

No code was copied from other projects or tutorials. Baselines (constant prior, logistic
regression, XGBoost on 12 fields) were written by the team and are recorded in
`evidence/README.md`.

## Runtime LLM use

The investigation worker calls the Anthropic Messages API with model `claude-sonnet-5`
for High-risk cases only (`src/anthropic_agent.py`). It sends the case's evidence, never
its score or a fraud label; the transactions are anonymised dataset records or synthetic.
The reply is treated as untrusted: a report is stored and shown only if every value it
cites matches the evidence exactly, and the page labels it as AI-generated. The analyst
makes the decision. Model, prompt version, validation version and settings are recorded
in every trace. The API key is held in AWS Secrets Manager and given only to the worker.
