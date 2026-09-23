# Install the FastAPI analyst workspace

Apply this package to your original working repository after the backend merge and startup/SQLite fix. It is based on main commit `6fa3a08` plus those changes and the approved local demo.

1. Check `git status --short`. Commit your successful previous backend fix first if still pending. Compare before replacing files if you or Derrick have made further edits.
2. Merge the ZIP folders into the repository root. The only existing code files replaced are `src/api.py` and `src/database.py`; the other packaged paths are new. Model files, original demo code and UI assets are not replaced.
3. Run the three test commands in `src/ANALYST_WORKSPACE.md`, then start `src/run_analyst_workspace.py --scoring model` using the existing virtual environment.
4. Open http://127.0.0.1:8765, save a note, restart and reopen it.

Expected test counts: 7 + 13 + 10. A Starlette/HTTPX deprecation warning may remain. It is separate from test success.

Commit after your Windows tests and manual workflow check pass:

```powershell
git add -- src/api.py src/database.py src/analyst_workspace.py src/workspace_store.py src/run_analyst_workspace.py src/ANALYST_WORKSPACE.md
git add -- tests/test_analyst_workspace.py evidence/analyst-workspace-development.json evidence/analyst-workspace-development-tests.txt INSTALL_ANALYST_WORKSPACE.md
git diff --cached --stat
git commit -m "Integrate analyst UI with FastAPI and transactional review history"
git push origin feature/mowli
```

The packaged development evidence reports the Linux run only. Record your Windows results separately rather than rewriting that history as if it ran on Windows. No production hosting or paid AI call is included in this step.
