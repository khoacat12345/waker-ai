# waker-ai v2.4.1 — Complete end-to-end README walkthrough

**Release date:** 2026-12-20
**Baseline:** v2.4.0
**Status:** release built and validated.

## Highlights

This is a documentation patch that also refreshes the PyPI package metadata.

- **README "How to use Waker from start to finish"** — a complete operator
  walkthrough with a table of contents:
  - **One-time setup:** install/upgrade, `waker setup`, skill sync, restart,
    `waker doctor`, `waker detect`.
  - **Single-run workflow:** plan via `/waker` or `waker plan`, Grill-Me rules,
    lint, approval (`Run now? (ok / edit)`), foreground/background start,
    auto-opening Cyber-Deck on Windows, live watch commands, stop/recover/resume
    (`--resume` preserves `max_kicks`; `--extend 30m` for timed-out phases), and
    final report with diagnosis glossary.
  - **Night Queue workflow:** `@waker queue setup <goal|plan-file>` and zero-arg
    always-ask-back behavior, Architect mandatory rules, approval gate
    (`Run overnight? (ok / edit)`), `arm` + `run --detach`, one auto-opening
    All-Nighter window per queue/night, during-night chat/CLI controls,
    `@waker queue go`, and morning report with a next-action table.
  - **Copy-paste command cheat sheet** for single runs, recovery, Night Queue
    CLI, and chat triggers.
  - **Safety rules** for both single-run and Night Queue modes.
- Republished as v2.4.1 so PyPI metadata carries the updated README. No
  runtime code changes from v2.4.0.

## Upgrade notes

- Run `pip install --upgrade waker-ai` to get v2.4.1 metadata; runtime behavior
  is identical to v2.4.0.
- No skill template changes since v2.4.0; existing `waker setup` skills remain
  current.

## Verification

- Docs-only patch on top of tested v2.4.0 code (571 passed, 2 skipped, 0 failed
  in the v2.4.0 full suite); targeted tests (skill install, CLI, budget) passed
  after the README/version changes.
- `scripts/dogfood_verify.py j1|j2|j3|j4`: OK.
- `python -m build`: `waker_ai-2.4.1.tar.gz` + `waker_ai-2.4.1-py3-none-any.whl`.
- `twine check dist/waker_ai-2.4.1*`: both artifacts PASSED.
- Clean-venv wheel smoke test: `waker --version` returned `waker 2.4.1`,
  `waker queue watch --mini` exited 0, and wheel metadata/info description
  contains the new README walkthrough section.
