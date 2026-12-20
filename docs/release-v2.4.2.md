# waker-ai v2.4.2 — Cross-platform CI fixes

**Release date:** 2026-12-20
**Baseline:** v2.4.1
**Status:** release built and validated.

## Why this patch

GitHub Actions `tests` failed on Python 3.11 runners (Ubuntu/Windows) and the
Ubuntu Python 3.12 job hung/timed out. Root causes fixed here:

- **Python 3.11 syntax:** `src/waker/dashboard.py` used `\u2014` escapes inside
  f-string expressions in `_history_rows`, which Python 3.11 rejects
  (`SyntaxError: f-string expression part cannot include a backslash`). The
  dash is now a local variable, compatible with Python 3.11+.
- **POSIX `kill_tree`:** on Linux/macOS it called
  `os.killpg(os.getpgid(pid), SIGKILL)` even when the target was not its own
  process-group leader. Queue stop/fallback tests spawn plain child processes,
  so this could signal the test/supervisor process group. It now uses
  `killpg` only when the target pid is its own group leader and not the
  caller's group; otherwise it kills just that pid.
- **Linux zombies:** `winproc.pid_alive` now treats `/proc/<pid>/stat` state
  `Z` as dead, so queue monitoring cannot hang on an already-exited but
  unreaped worker.

## Changes

- `src/waker/dashboard.py`: Python 3.11-safe `_history_rows`.
- `src/waker/process.py`: safe POSIX process-group handling in `kill_tree`.
- `src/waker/winproc.py`: Linux zombie detection in `pid_alive`.
- `tests/test_dashboard.py`: regression test for empty history dashes.
- `tests/test_process.py`: regression test for POSIX process-group safety.
- Version `2.4.2`; README/CHANGELOG/status updated.

## Verification

- Local targeted tests (`test_process`, `test_dashboard`, `test_winproc`,
  `test_queue_09`, `test_queue_reconcile`, `test_queue_store`, `test_ui_queue`):
  PASSED; Python 3.11 f-string hazard scan across `src/` and `tests/`: 0.
- `python -m build`: `waker_ai-2.4.2.tar.gz` + `waker_ai-2.4.2-py3-none-any.whl`.
- `twine check dist/waker_ai-2.4.2*`: both PASSED.
- Clean-venv wheel smoke: `waker --version` → `waker 2.4.2`,
  `waker queue watch --mini` exit 0.
- GitHub Actions `tests` matrix (Ubuntu/Windows × Python 3.11/3.12) and
  `publish` workflow verified after push.
