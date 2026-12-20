![Waker v2.3 storyboard demo: Grill-Me chatbox, phase budget Cyber-Deck, anti-slop attempt 2, DONE](docs/demo-v23.gif)

# waker-ai

[![tests](https://github.com/khoacat12345/waker-ai/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/khoacat12345/waker-ai/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/waker-ai.svg)](https://pypi.org/project/waker-ai/)
[![Agensi](https://img.shields.io/badge/Agensi-Marketplace-0066FF)](https://www.agensi.io/skills/waker-ai)
[![Anti-Slop](https://img.shields.io/badge/anti--slop-100%2F100-brightgreen)](docs/ANTI_SLOP_SPEC.md)


**Never let your AI coding agent sleep on the job again.**

`waker` is an independent supervisor for AI coding agents. It watches the disk
(not the agent's words), verifies a frozen contract, and wakes the agent up until
every task has on-disk evidence and every gate is green.

> Agent claims. Waker verifies. The disk decides.

```text
$ waker run --tasks .waker/tasks.yaml --adapter opencode --test "pytest -q"

**waker · run cff9c232 · 1/1 — 100%**
`████████████████`  ⏱ 00:45  🔁 0/5  🧪 PASS  💰 $0.0016

|   | Task | Work              | Evidence      | Gate |
|---|------|-------------------|---------------|------|
| ✅ | T1   | create live.txt   | src/live.txt  | pass |
```

## Why

AI agents do four things that ruin unattended runs:

1. **Stop early** — finish 1 of 5 tasks, exit 0, go quiet.
2. **Lie** — print "all tasks completed" while the test suite is red.
3. **Cheat** — edit the tests until they pass.
4. **Spin** — rewrite the same two lines five times with no progress.

Waker handles all four because it never trusts the agent's output. It only
trusts `git diff` and exit codes.

## Feature comparison

| Capability | Manual babysitting | `until` loop in bash | Agent built-in "auto" | **waker-ai** |
|---|:---:|:---:|:---:|:---:|
| Verifies work on disk (not claims) | ❌ | partial | ❌ | ✅ |
| Session resume across wakes | ❌ | ❌ | partial | ✅ T1 |
| Detects test tampering | ❌ | ❌ | ❌ | ✅ |
| Detects "claimed done, tests red" | ❌ | ❌ | ❌ | ✅ |
| Detects frozen / thrashing agents | ❌ | ❌ | ❌ | ✅ |
| Per-task checklist with evidence | ❌ | ❌ | partial | ✅ |
| Cost guard (USD) | ❌ | ❌ | ❌ | ✅ |
| Works with many CLIs | ❌ | ✅ | ❌ | ✅ T1/T2/T3 |
| Survives chatbox close (`--detach`) | ❌ | ✅ | ❌ | ✅ |
| Live TUI + web dashboard | ❌ | ❌ | ❌ | ✅ |
| Runs 100% offline for parsing/lint | ❌ | ✅ | ❌ | ✅ 0 token |

## Install

```bash
pip install waker-ai

# one command: detect installed CLIs and install the waker skill
waker setup

# Windows PTY tier-3 (optional)
pip install "waker-ai[pty]"
```

From source:

```bash
git clone https://github.com/khoacat12345/waker-ai
cd waker-ai
python -m venv .venv
.venv\Scripts\activate        # Windows
pip install -e ".[dev]"
pytest
```

## Quickstart (60 seconds)

```bash
# 0) detect the test runner already used by the repo
waker detect

# 1a) prompt with scope/verify -> contract (0 token, deterministic)
waker plan --prompt "Phase 1: auth, scope: src/auth/**, verify: pytest tests/auth -q"

# 1b) vague prompt -> one OpenCode planning turn writes the contract
waker plan --via opencode --model <provider/model> \
  --prompt "build an expense tracker app with login and Excel export"

# 2) validate the contract - fail closed on missing scope/verify
waker lint --tasks .waker/tasks.yaml

# 3) supervise the agent
waker run --tasks .waker/tasks.yaml \
  --adapter opencode --model opencode-go/deepseek-v4.1-flash \
  --test "pytest tests/ -q" \
  --max-kicks 5 --max-cost 0.50

# 4) after a crash/reboot, continue the same run (preserves max_kicks; add
#    --max-kicks N only when you explicitly want to raise the cap)
waker run --resume <run_id> --repo .
```

Background mode, then watch from anywhere:

```bash
waker start --detach --tasks .waker/tasks.yaml \
  --adapter opencode --model <provider/model> --test "pytest tests/ -q"

waker status --repo .
waker watch --repo . --run <run_id>
waker dashboard --repo . --open
waker stop --repo .
```

### How to see it live

```powershell
# Watch the current run in this terminal
waker watch --repo . --run <run_id>

# Windows: separate terminal window (waits for Enter before closing)
waker watch --repo . --run <run_id> --window

# SSH / chatbox / no GUI fallback
waker watch --repo . --run <run_id> --mini
```

`--window` is Windows-only. If it cannot open, use `--mini`; do not start a
second run just to view progress.

Install the chatbox skill:

```bash
waker setup                          # detects OpenCode/Claude/Gemini, installs globally
# or explicit:
waker install-skill --for opencode --global   # ~/.opencode/skills/waker/SKILL.md
waker install-skill --for claude --global     # ~/.claude/skills/waker/SKILL.md
waker install-skill --for gemini --global     # ~/.gemini/config/skills/waker/SKILL.md
waker install-skill --for generic             # AGENTS.md block (idempotent)
```

Skills are loaded when the chat session starts — restart your CLI after
installing. A `pip install` cannot write into your agent's config by itself
(that is a security boundary); `waker setup` is the one-time post-install step.

## v2.2 — Chatbox-first and time-aware

### Grill-Me only when the prompt is vague

The chatbox follows a conditional **Grill-Me Check** before planning:

- Prompt already has goal, scope, verify and required inputs:
  **silent-pass, 0 questions**.
- Prompt is missing blocking information: ask at most **3 questions, one round**.
- Questions are blocking only; preferences/naming/style are never grilled.
- “Tùy bạn” for a preference is recorded as a preference. It is never used to
  invent `scope` or `verify`.
- The instruction lives in the `waker` skill; code-enforced
  `questions.yaml` is deferred to v2.3.

### Phase selection

```bash
# small task: one implicit phase, no phase question
waker plan --prompt "..." --phases none

# user supplies/edits phases
waker plan --prompt "..." --phases manual

# large project: rule-based proposal + budget, user approves
waker plan --prompt "..." --phases auto --profile large --json
```

`auto` groups existing tasks by phase/scope and allocates phase budgets from the
selected profile. It never invents scope or verify. The chatbox prints the plan,
waits for `ok` / `1` / `chạy`, and supports natural-language edits such as
“tăng P2 lên 3h, P1 còn 30m” before the contract is frozen. Small clear tasks
use the `/waker` fast path; non-TTY/chatbox mode never reads raw terminal keys.

### Timeout profiles

| Profile | Turn | Run | Verify | Freeze | Kicks |
|---|---:|---:|---:|---:|---:|
| `small` | 5m | 20m | 2m | 3m | 15 |
| `medium` | 15m | 90m | 5m | 5m | 15 |
| `large` | 30m | 5h | 15m | 10m | 15 |
| `overnight` | 45m | 8h | 30m | 15m | 15 |

```bash
waker run --tasks .waker/tasks.yaml --profile large ...
waker start --profile overnight ...
```

Explicit flags still win over profile values. Wall-clock or turn exhaustion now
returns diagnosis **`TIMEOUT`** (exit 7), separate from `BREAKER` (kick/cost
limits). `verify_timeout` and `freeze_after` remain distinct signals.

### Phase display

The Cyber-Deck shows the current phase and budget:

```text
PHASE 2/2  Docs  01:12:10 / 02:00:00  [######----]
```

Colors are green under 80% of phase budget, yellow from 80%, red from 95%.
Phase timing comes from the run state, not from a synthetic timer.

## Update notifications

`waker` checks PyPI in the background at most once every 6 hours. On an
interactive terminal it prints a small notice when a newer version is
available:

```text
╭──────────────────────────────────────────────────────╮
│ Update available: 1.2.0 → 1.2.1                      │
│ Run: pip install --upgrade waker-ai                  │
╰──────────────────────────────────────────────────────╯
```

The check never blocks a command. Disable it with `WAKER_UPDATE_CHECK=0` or
`NO_UPDATE_NOTIFIER=1`; CI is skipped automatically. It sends no telemetry —
it only reads the public PyPI JSON metadata.

## Anti-Slop Audit & AST Watchdog (v2.0)

`waker audit` is a read-only, deterministic AST quality gate. It does not run
the agent, modify source, or depend on an LLM. The same gate runs inside
`waker run` after every turn: warnings are advisory, while blocking errors
prevent `DONE` and produce a precise wake prompt.

```bash
waker audit --anti-slop              # changed files, Markdown + score + badge
waker audit --all                    # whole tracked tree
waker audit --all-gates              # core + tests + types + comments + arch + deps + security
waker audit --arch                   # circular imports and layer boundaries
waker audit --dead-code              # unused private/public symbols and imports
waker audit --deps                   # allowlist, new dependencies, pinning
waker audit --security               # eval/pickle/shell/TLS/secrets/SQL
waker audit --format json            # machine-readable findings + score
waker audit --format sarif            # SARIF 2.1.0 for GitHub Advanced Security
waker audit --format badge           # copy-paste Markdown badge
waker audit --write-baseline          # baseline legacy debt (explicit)
```

The Cleanliness Score is `0–100` (errors cost 10, warnings 3) and the badge is
a static shields.io Markdown snippet:

```markdown
![waker anti-slop](https://img.shields.io/badge/anti--slop-96%2F100-brightgreen)
```

### What the AST Watchdog checks

| Family | Rules | Default |
|---|---|---|
| Core anti-slop | `SLOP000–008` | blocking errors, warning heuristics |
| Test integrity | `TEST001–008` | blocking; mock ratio warning |
| Type evidence | `TYPE001–012` | blocking evidence holes; heuristic casts warning |
| Comments/suppression/stubs | `COMMENT/SUPPRESS/STUB` | warnings; placeholders/stubs errors |
| Architecture | `ARCH001–004` | layer/cycle errors; fan-out/dynamic warning |
| Dead code | `DEAD001–004` | private/import errors; public warning |
| Dependencies | `PKG001–004` | allowlist/new-dep errors; pin/mapping warning |
| Security | `SEC001–007` | blocking errors |

Calibration is intentional: `TYPE006`, `TYPE009`, `TYPE010`, `TYPE011` and
`TYPE012` are warnings because AST-heavy code legitimately uses
`isinstance`/`getattr`; the high-confidence `TYPE001–005` and `TYPE007–008`
remain blocking. A finding includes a stable fingerprint, file, line/column,
severity, confidence, message and a repair recipe.

### Baseline: legacy debt does not block adoption

Run once on a legacy repository, commit the baseline, and only new findings
will block:

```bash
waker audit --all --write-baseline
git add .waker/anti-slop-baseline.json
waker audit --all
```

The engine also snapshots pre-run findings in memory. If an agent touches an
old file, its existing violations are treated as debt; a newly introduced
violation in the same file still blocks. Use
`waker audit --baseline-file <path>` (or `--baseline <path>.json`) to select
another baseline. `waker run --no-baseline` disables baseline suppression for
that run.

### Engine enforcement: kick, revert, abort

After every turn, the engine scans changed Python files. A blocking finding
sets `Diagnosis.SLOP`, denies `DONE` even when the agent's tests are green, and
puts the following evidence in the next wake prompt:

```text
ERROR SEC001 src/pay.py:42 - Dynamic code execution via `eval()`.
       Fix: Parse data or use an explicit dispatch table; never eval untrusted input.
```

The default policy is `kick` (keep the file and make the agent fix it).
`on_violation="revert"` restores only the violating paths from the pre-turn
checkpoint and preserves unrelated work; it never runs `git reset --hard`.
`on_violation="abort"` stops immediately with exit code `6`.

The Rich TUI quality row shows the score, grade (`A+` at 100), error count and
warning count for the latest turn. `waker status --format json` exposes the
same block as `quality`.

### SARIF for CI

```bash
waker audit --all --all-gates --format sarif > waker.sarif
```

Upload `waker.sarif` to GitHub Advanced Security or any SARIF 2.1.0 consumer.
The report includes rule IDs, locations, fingerprints and the quality score.

## Blind evaluation (v1.1)

The Architect (chatbox) can write **hidden tests** that the worker never sees:

```bash
waker vault init --repo .
# → vault_id: 9f3a2c7d1e4b (the vault lives outside the repo)

waker vault add --vault 9f3a2c7d1e4b --suite auth --task T1 tests/test_auth_hidden.py
waker vault validate --vault 9f3a2c7d1e4b --repo .
# → fails on baseline? good. import error / skip / flaky? reject.

waker run --tasks .waker/tasks.yaml --vault 9f3a2c7d1e4b --adapter opencode ...
```

```yaml
- id: T1
  verify: "pytest tests/test_auth_smoke.py -q"   # public smoke, worker sees
  public_api: ["login(name, password) -> token | None"]
  blind:
    suite: auth
    baseline: red          # hidden must fail before work
    leak: message          # minimal | message
```

- `DONE` requires **100% hidden pass** plus public smoke and constraints.
- Failures are sanitized: `hidden://auth/test_3: AssertionError: ...`; no source,
  no paths, no locals.
- `VAULT_TAMPER` stops the run if the vault hash changes.
- **Honest scope:** v1.1 is blind by construction, not an adversarial sandbox.
  The worker runs as the same OS user; real isolation (Docker/Windows Sandbox)
  is v1.2. See [`docs/BLIND_EVALUATION_SPEC.md`](docs/BLIND_EVALUATION_SPEC.md).

## How done is decided

For every task:

```python
done(T) = (git diff ∩ T.scope ≠ ∅) and (T.verify exits 0)
```

| Gate | Stops |
|---|---|
| `scope ∩ diff` | touching an unrelated file to look busy |
| `verify` exit 0 | claiming success while tests are red |
| test hash | editing the exam (`TAMPER` → restore + kick) |
| contract hash | moving the goalposts mid-run |
| cost / kicks / wall clock | burning the budget in a retry loop |

## Adapters

| Tier | Mechanism | CLIs | Status |
|---|---|---|---|
| **T1** | native session resume | OpenCode (`run --session --format json`) | ✅ live E2E |
| **T1** | native session resume | Claude Code (`-p --resume --output-format stream-json`) | 🧪 beta (unit-tested, no live CI) |
| **T2** | fresh process + context digest | any CLI with a non-interactive flag (`aider --message`, `gemini -p`, custom commands) | ✅ |
| **T3** | PTY keystroke injection (ConPTY + pyte) | any text-mode TUI, even without a headless mode | ✅ Windows only |

`waker doctor` detects what is installed and prints the tier:

```text
$ waker doctor --inject-test
OK opencode      tier T1  (opencode 2.0.32)
OK claude        tier T1  (claude 1.x)
-- aider         tier -
OK any-text-cli  tier T3  (pywinpty)
injector self-test: PASS - marker seen
```

The injector self-test drives a harmless shell, never an AI session.

Importantly: **cost guard is exact only for OpenCode.** It reads
`opencode session export` before/after each turn. For Claude it uses the
`total_cost_usd` delta from the stream; for generic/PTY it is 0 (no measurement).

## Safety on Windows

- Every run is assigned to a **Win32 Job Object**
  (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`); `taskkill /T /F` is always issued as a
  fallback, so grandchildren die too.
- **Live freeze probe**: no stdout **and** no file activity for `--freeze-after`
  seconds → kill the tree and mark the turn `FROZEN`; no waiting for a
  15-minute timeout.
- Prompts are passed as argv, never through a shell (shell quoting corrupts
  prompts that contain quotes or backslashes).

## CLI

```text
waker plan        prompt -> contract (0 token; --phases none|manual|auto, --profile)
waker lint        contract validation (0 token)
waker detect      detect pytest / npm / cargo / go / make test
waker run         supervise in the foreground (--resume <id> to continue)
waker start       supervise in the background (detached)
waker stop        stop a run (tree kill)
waker serve       loopback HTTP control plane
waker status      markdown/JSON snapshot
waker watch       live Rich TUI
waker dashboard   static HTML or live web dashboard
waker report      print the acceptance report
waker doctor      environment + adapter tier + injector test
waker setup       detect CLIs and install the skill (one command)
waker install-skill  opencode / claude / gemini / generic
waker queue       night queue: add/import/prepare/arm/run/status/watch/report/stop/pause/resume/retry
```

## Night Queue

Plan and run a supervised queue of jobs overnight from chat or CLI.
Full operations guide (Vietnamese): [`docs/NIGHT_QUEUE_RUNBOOK.md`](docs/NIGHT_QUEUE_RUNBOOK.md).

```bash
waker queue import --file docs/night-queue.yaml --repo .
waker queue prepare --repo .
waker queue list --repo .
waker queue arm --all --repo .          # or --ready-only when explicitly approved
waker queue run --detach --repo . --window 23:00-07:00 --max-total-cost 3.0 --watch-window
waker queue status --repo .
waker queue watch --repo .             # live All-Nighter deck (--mini/--no-fx)
waker queue report --morning --repo .
```
`--watch-window` opens **exactly one All-Nighter window for the whole
queue/night** and reuses that single window across every job and phase; it
never opens one per job/phase (marker dedupe in `.waker/queue/watch.window`).
On an interactive Windows desktop the window now opens **automatically** for
`waker start`, `waker queue run` and `waker queue resume` (pass
`--no-watch-window`, set `WAKER_NO_UI=1`, or set `CI=1` to opt out). Headless,
non-Windows and CI runs skip the window and fall back to the printed
`waker queue watch` / `--mini` command. An explicit `--watch-window` still
forces it.

Chat trigger: `@waker queue setup <mục tiêu>` (alias `@waker-queue-setup <mục tiêu>`).
`@waker queue setup` with no prompt/goal/plan **always asks back first**:
it shows any chatbox/handoff/candidate plan it found and asks for confirmation
(`Dùng plan này? (ok / file khác / mô tả mục tiêu mới)`); if none exists it
runs a guided 3-question flow. Pass a plan file or goal explicitly to avoid the
selection question. Grill-Me asks 0 questions only when the input is explicit
(never zero-arg) AND the setup agent's review finds no unresolved doubt:
plan identity/scope/verify, cost caps, window/phase budgets, and failure
policy are all clear.
The same `waker` skill runs a short Grill-Me for cost cap, window, and failure
policy, requires explicit phases (no auto-wrap, <= 3 tasks/phase, 15-30m
budget, real scope + verify), prints an approval table, and only arms/runs
after `ok` / `1` / `chạy`. `@waker queue go` starts an already
prepared+armed queue (resume if paused/stopped/failed with armed jobs, run if
not yet started) after reading the real state; it never re-arms or bypasses
the approval gate. Other queue commands: `stop`, `pause`, `resume`,
`retry <id>`.

If you already installed the skill, re-run `waker setup` (or
`waker install-skill --for opencode|claude|gemini|generic`) to sync the
updated Night Queue section, then restart the chat CLI.

### Gemini / generic worker via `agent_command`

Queue jobs can use the generic adapter with a custom command through
`agent_command` (settings-level default, overridable per job):

```yaml
settings:
  adapter: generic
  agent_command: "gemini -p {prompt}"
jobs:
  - id: j1
    prompt: "fix the failing tests"
```

Gemini CLI runs through the generic/T2 adapter (fresh process, no native
session resume). Its cost may not be measured, so the queue records `0`/unknown
for cost; use `--max-cost`/cost guards with that caveat in mind.

## Demo

The animated demo at the top is generated by
[`scripts/make_demo_gif.py`](scripts/make_demo_gif.py). The 45-second recording
script lives in [`docs/demo-45s.md`](docs/demo-45s.md).

## Design

Full design and decision log: [`plan.md`](plan.md).
Release notes: [`docs/release-v2.2.0.md`](docs/release-v2.2.0.md).
Phase reports: `.waker/runs/phase1_report.md`, `phase2_report.md`, `phase3_report.md`.

## Status

**v2.3.2 - Integrity hardening** - test-config protection, daemon auth,
explicit checkpoints, and contract tamper diagnosis, on top of the v2.3.1
phase-visibility work, phase-budget enforcement, deterministic AST anti-slop
watchdog, chatbox Grill-Me, timeout profiles, baseline tracking, selective
rollback, SARIF, and the Rich Cyber-Deck.

Maturity:

- **Anti-Slop gate** - Python stdlib only; 30+ rules; full pytest suite green.
- **OpenCode T1** - live E2E verified.
- **Claude T1** - beta: command/stream/permission handling unit-tested, no live
  CI run yet (the CLI is not installed on the build runner).
- **PTY T3** - Windows only; POSIX support is planned.
- **Cost guard** - exact for OpenCode, best-effort for Claude, 0 for generic/PTY.
- **Integrity guards** - test-config hashing, daemon bearer auth,
  `--checkpoint auto|off|required`, and `CONTRACT_TAMPER` exit code 8.

PyPI: **v2.3.1 is the latest published release**. v2.3.2 is prepared locally
for the release gate and has not been merged, tagged, pushed, or published yet.

## License

MIT
