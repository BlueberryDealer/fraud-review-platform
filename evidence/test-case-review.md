# Offline case review verification

## Objective

Verify that deterministic facts and original AI drafts are presented separately,
failed drafts remain failed, source artifacts are preserved, and optional database
replay detects a changed snapshot. Use the existing synthetic SQLite fixture in
`tests/test_case_summary.py`; no API key, live model or full dataset is needed.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_case_review.py -v
```

## Actual local execution

2026-09-15 UTC, Linux, Python 3.12.14:

```text
python -m unittest discover -s review-output-step/tests -p test_case_review.py -v
Ran 8 tests in 0.072s
OK
```

| Area | Verified behavior |
| --- | --- |
| Full CLI | Database replay passes, raw trace bytes and draft values are preserved, all output fingerprints match |
| Snapshot-only mode | Explicitly labelled; repeated builds produce identical files |
| Failed draft | Wrong model-written case ID and failure remain visible; no accepted summary is invented |
| No draft | Transport failure still renders with clear missing-draft status |
| Changed input | Altered evidence, draft or accepted summary cannot publish a new output |
| Consistent rehash | Modified snapshot with updated hash fails independent database replay |
| Path protection | Existing output and evidence-store paths are protected |
| Untrusted content | HTML/script strings and template markers remain literal; no remote request or localStorage code |

The latest supplied trace for case 3401018 was rendered in snapshot-only mode.
Its draft remains unchanged, including the identity contradiction. No reviewer
finding or approval was prefilled in the generated page.

JavaScript passed Node syntax checking and an isolated DOM-stub interaction check:
missing reviewer/outcome are rejected; findings need a section and reason; a
revision decision needs justification; added findings and the downloaded record
preserve the case/source hashes and mark the original agent output unmodified.
These checks did not use a real browser or actually exercise browser downloads.
A Playwright visual/browser check was attempted but could not run because no
browser executable was installed. Windows browser interaction and layout remain
to be checked by opening the generated page.

This is not evaluation of model quality, human agreement, prompt-injection
resistance or a blinded study. The build report's PASS is separate from the
recorded agent result and the later human review.
