# Functional test verification: Ingestion, Database, and Case Review APIs

**Date (UTC):** 2026-09-15

**Run by:** Derrick

## Objective
Verify that the end-to-end data ingestion, chronological splitting, native model scoring, and context generation pipeline executes deterministically without data corruption, and that the review database schema and case APIs correctly handle analyst status updates and notes.

## Setup
* Python 3.13.12 running inside `.venv`
* Dependencies installed via `src/requirements.txt`
* Raw IEEE-CIS competition CSVs placed in `data/raw/`
* Automated test harness executed from repository root

## Command
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_case_api.py -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_build_native_validation_queue.py -v