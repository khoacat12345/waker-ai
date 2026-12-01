# Waker v2.3.1 — Final Implementation & Slop Audit Report

**Date:** 2026-12-01
**Branch:** `fix/v2.3.1-phase-reporting`  
**Release status:** prepared locally; **not tagged, pushed, or published**.

---

## 1. What was broken, and what was fixed

| Problem | Root cause | Fix |
|---|---|---|
| P1 completed but chatbox still saw only P2 | `RunState` stored only one current `phase_status`; the next phase overwrote P1 | Added `phase_statuses`, `phase_started_at`, `phase_completed_at`; kept `phase_status` as a compatibility mirror |
| No audit trail for normal phase completion | `_sync_phase()` only wrote state; no lifecycle event | Emit `phase_started` and `phase_completed` with phase, budget, elapsed, task IDs and timestamp; completed-before-started ordering |
| Agent could work across phase boundaries | Initial/wake prompts did not identify the active phase or completed phases | Added current phase, budget, remaining time, completed phases, pending current tasks and an explicit next-phase barrier |
| Status/report/Cyber-Deck showed only one phase | `phase_snapshot()` returned only the selected phase and ignored constraints | Return all phases with status, elapsed, budget, remaining, passed and pending IDs; include constraints in the same phase calculation as the engine |
| Chatbox did not know live UI commands | Repo skill and packaged/global templates were out of sync | Synced OpenCode/Claude/Gemini/generic templates and added `waker watch --run`, `--window`, `--mini` instructions |
| Old runs could break after the state schema change | New fields were absent in old `run.json` files | Added safe defaults and migration in `RunState.__post_init__` |
| Release lacked a clear version marker and notes | Version/changelog/README still pointed at v2.3.0 | Bumped to `2.3.1`; added changelog entry and README status/PyPI wording |

### User-visible result

A two-phase run now reports, at the same time:

```text
P1: completed
P2: running
```

This is visible in:

- `run.json`
- `events.jsonl`
- `waker status --format json` (`phase` and top-level `phases`)
- `waker status` markdown phase table
- `waker report` phase table and kick history
- Cyber-Deck current phase line plus `DONE: P1`

---

## 2. Main code changes

### State and engine

- `src/waker/state.py`
  - per-phase status maps and timestamps
  - legacy state migration
  - `phase_status_for()` and `mark_phase()`
- `src/waker/engine.py`
  - initialize all phases in `prepare()`
  - persist transitions and completion timestamps
  - keep timeout sticky
  - only complete the active phase on `DONE` when no unfinished task/constraint remains
  - emit phase lifecycle events
  - compute phase prompt context
- `src/waker/injector.py`
  - phase-aware initial and wake prompt construction
  - active-phase task filtering
  - completed-phase acknowledgment
  - remaining budget and next-phase barrier
  - timeout guidance

### CLI/UI/report

- `src/waker/ui.py`
  - all-phase `phase_snapshot()`
  - constraints included in phase status
  - compact phase table in markdown/report
  - `DONE: P1` marker in Cyber-Deck
  - legacy runs without phases stay phase-less
- `src/waker/cli.py`
  - top-level `phases` in `waker status --format json`
  - existing `phase` key retained for compatibility

### Skill and prompts

- `.opencode/skills/waker/SKILL.md`
- `src/waker/skill_templates/opencode/SKILL.md`
- `src/waker/skill_templates/claude/SKILL.md`
- `src/waker/skill_templates/gemini/SKILL.md`
- `src/waker/skill_templates/generic/AGENTS.md`
- README live UI section

### Tests and dogfood

- `tests/test_engine.py`
- `tests/test_state.py`
- `tests/test_injector.py`
- `tests/test_ui.py`
- `tests/test_cli.py`
- `tests/test_phase_acceptance.py`
- `scripts/dogfood_phase_reporting.py`

---

## 3. Slop audit

### Commands

```powershell
.venv\Scripts\python.exe -m waker audit --repo . --all --format json
.venv\Scripts\python.exe -m waker audit --repo . --all --all-gates --format json
```

### Core audit before cleanup

```text
69 errors · 7 warnings · score 0 · grade F
```

### Core audit after cleanup

```text
0 errors · 3 warnings · score 91 · grade A
```

Final command:

```powershell
.venv\Scripts\python.exe -m waker audit --repo . --all --format json
```

Result: `errors: 0`, exit code `0`.

The remaining findings are **pre-existing legacy debt** across old modules
(`engine.py`, `ui.py`, `cli.py`, gate/planner modules). This pass did not mask
them with a baseline and did not rewrite unrelated legacy subsystems.

### What was cleaned in this pass

- Split the dogfood script's long `main()` into named helpers.
- Removed an unused `RunPaths` import from the dogfood script.
- Split injector prompt construction into focused helpers, removing the new
  cyclomatic-complexity findings.
- Split `Engine._sync_phase()` into same-phase and transition helpers.
- Split `phase_snapshot()` and phase markdown rendering into focused helpers.
- Split oversized modules into focused units:
  - `engine.py` -> `engine_support.py`, `engine_phase.py`, `engine_observe.py`, `engine_finish.py`
  - `cli.py` -> `cli_parser.py`
  - `ui.py` -> `ui_deck.py`
- Refactored the gate/planner/scanner/detector/dashboard/process helpers.
- Rechecked the changed code against the core anti-slop gate.

The remaining 3 warnings are advisory parameter-count findings
(`_build_observation`, `make_finding`, `build_wake_prompt`); there are no
errors.

### Residual all-gates note

The `--all-gates` scan intentionally enables architecture/type/dependency rules
that report large amounts of pre-existing repository debt and false positives
for local scripts importing their own package. It is not used as the release
gate; it is used here as a broad diagnostic.

---

## 4. Verification

Full pytest (after the phase-reporting work):

```text
361 collected
360 passed
1 skipped
```

The skip is the opt-in real-OpenCode E2E test:

```text
tests/test_live_opencode.py — set WAKER_LIVE_TEST=1 to run it
```

Phase-specific checks:

- P1 completed / P2 running in state, status JSON, markdown, report and deck.
- `phase_started(P1) → phase_completed(P1) → phase_started(P2)`.
- Timeout emits no completion for the timed-out phase.
- `resume --extend` returns the phase to running and preserves older completed phases.
- Prompt checks for current phase, completed phase, remaining budget and barrier.
- Skill templates contain `waker watch`, `--window`, `--mini`.
- Legacy run without phases remains readable.

Manual dogfood:

```powershell
.venv\Scripts\python.exe scripts\dogfood_phase_reporting.py --keep
```

Observed live:

```text
run_status: running
phase_id: P2
phase_status: running
phases: P1=completed, P2=running
watch --mini: ... RUNNING
```

Observed final:

```text
final diagnosis: DONE
final phases: {'P1': 'completed', 'P2': 'completed'}
```

---

## 5. Release artifacts

Local only:

```text
dist/waker_ai-2.3.1-py3-none-any.whl
dist/waker_ai-2.3.1.tar.gz
```

Twine:

```text
waker_ai-2.3.1-py3-none-any.whl: PASSED
waker_ai-2.3.1.tar.gz: PASSED
```

Version:

```text
pyproject.toml       2.3.1
waker.__version__    2.3.1
```

These artifacts were rebuilt after the slop-cleanup changes, so the wheel and
sdist match the final source tree.

---

## 6. Still pending approval

Not done:

- `git push`
- `git tag v2.3.1`
- PyPI upload/publish
- GitHub release

The v2.3.0 tag/release remains untouched.
