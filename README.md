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

## Contents

- [How to use Waker from start to finish](#how-to-use-waker-from-start-to-finish)
- [What's new in v2.4.0](#whats-new-in-v240)
- [Feature comparison](#feature-comparison)
- [Install](#install)
- [Quickstart (60 seconds)](#quickstart-60-seconds)
- [Night Queue reference](#night-queue)
- [Chatbox-first planning and timeout profiles](#chatbox-first-planning-and-timeout-profiles)
- [Anti-Slop Audit & AST Watchdog](#anti-slop-audit--ast-watchdog-v20)
- [Blind evaluation](#blind-evaluation-v11)
- [How done is decided](#how-done-is-decided)
- [Adapters](#adapters)
- [Safety on Windows](#safety-on-windows)
- [CLI reference](#cli)
- [Status](#status)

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

## What's new in v2.4.0

v2.4.0 is the Night Queue release — the largest product update since v2.0:

- **Night Queue** — plan a supervised queue of jobs from chat or CLI, approve
  once, then run sequentially overnight with repo locks, frozen manifests,
  dependency ordering, failure policy, auto-resume for interrupted jobs,
  morning reports, and per-job run contracts.
- **All-Nighter UI with one-window auto-open** — `waker queue watch` renders the
  live Cyber-Deck board (same laser-beam border animation as `waker watch`,
  active only while the queue is really running). On an interactive Windows
  desktop the All-Nighter window now opens **automatically** for
  `waker queue run`, `waker queue resume`, and `waker start`, and a single
  deduped window covers the whole queue/night — never one per job or phase.
- **Chat-first queue control** — `@waker queue setup` with zero arguments
  always asks back first; `@waker queue go` starts only an already prepared +
  armed queue and never bypasses the approval gate.
- **Gemini / generic workers** — queue settings and jobs accept
  `agent_command` (for example `gemini -p {prompt}`) through the generic/T2
  adapter.
- **Unified kick cap: 15** — every profile (`small`, `medium`, `large`,
  `overnight`) now defaults to 15 kicks. Resume preserves the existing cap and
  **never accumulates** kicks; only an explicit `--max-kicks N` raises it.
- **Stable legacy baseline** — legacy metric findings (`SLOP003/004/005/008`)
  keep stable baseline keys across edits so old debt no longer turns into false
  new blockers; new files, new symbols, and security/non-metric findings still
  block as before.
- **English-first product surface** — README, Night Queue runbook, chatbox
  skill templates (OpenCode / Claude / Gemini / generic), CLI reports, approval
  gates, and release docs are fully English.
- **Includes the v2.3.2 integrity hardening** (first published in this release):
  test-config protection, daemon bearer auth for non-loopback binds, explicit
  `--checkpoint auto|off|required` modes, and `CONTRACT_TAMPER` diagnosis.

## How to use Waker from start to finish

This is the complete operator walkthrough — install once, plan a contract,
approve it, let Waker supervise the agent ("grind" through the work), watch it
live, recover when needed, and read the final or morning report. It covers both
**single runs** (one task/contract) and **Night Queue** (many jobs through the
night).

### 0. One-time setup (per machine)

```bash
# 1) install / upgrade Waker
pip install --upgrade waker-ai
# optional Windows PTY tier-3 (for text-mode TUIs without a headless flag)
pip install --upgrade "waker-ai[pty]"

# 2) verify installation and adapters
waker --version
waker doctor --inject-test

# 3) install the chatbox skill globally (OpenCode / Claude / Gemini / generic)
waker setup
# or pick providers explicitly:
waker install-skill --for opencode --global
waker install-skill --for claude --global
waker install-skill --for gemini --global
waker install-skill --for generic

# 4) restart your chat CLI once so it loads the waker skill
```

Then, inside each project repo you want Waker to supervise:

```bash
cd <your-repo>
waker detect          # detects pytest / npm / cargo / go / make test
```

`waker setup` only installs the skill; it does not start any process. Re-run
`waker install-skill ...` after upgrading Waker so the chatbox gets the latest
skill rules, then restart the chat CLI.

### 1. Choose your workflow

| Goal | Mode | Entry point |
|---|---|---|
| One task or one contract, finish in minutes/hours while you stay nearby | **Single run** | `/waker ...` in chat, or `waker plan` + `waker start --detach` |
| A list of jobs to run sequentially overnight, then read a morning report | **Night Queue** | `@waker queue setup <goal>` in chat, or `waker queue import ...` in CLI |

Both modes use the same `waker` skill and the same evidence rules: only
`git diff ∩ scope` + `verify` exit codes decide `DONE`. The agent's words are
never evidence.

### 2. Single-run workflow — one task, start to finish

#### Step 1 — Plan the contract

Chat (recommended when the skill is installed):

```text
/waker <your goal>
```

The skill first runs a short **Grill-Me Check**:

- If your prompt already has goal + scope + verify + required inputs:
  **0 questions** (silent pass).
- If blocking info is missing: it asks at most **3 questions in one round**.
- It never invents `scope` or `verify`; vague tasks stop and ask you to split.

Or deterministic CLI (0 token):

```bash
# clear prompt with scope + verify -> tasks.yaml
waker plan --prompt "Phase 1: auth, scope: src/auth/**, verify: pytest tests/auth -q" \
  --out .waker/tasks.yaml --repo .

# vague prompt -> one OpenCode planning turn writes the contract
waker plan --via opencode --model <provider/model> \
  --prompt "build an expense tracker app with login and Excel export" \
  --out .waker/tasks.yaml --repo .

# small task: one implicit phase; large task: phases + profile
waker plan --prompt "..." --phases none
waker plan --prompt "..." --phases auto --profile large --json
```

You can also paste or edit phase budgets in natural language before freezing;
for example "increase P2 to 3h, keep P1 at 30m". Ask for approval again after
any edit.

#### Step 2 — Lint and review before starting

```bash
waker lint --tasks .waker/tasks.yaml --repo .
```

- Any **ERROR** (missing `scope`/`verify`, duplicate scope, empty verify) blocks
  the start. Fix the contract or let a planning turn fill it; never start on a
  dirty lint.
- In chat, a large plan prints the phase table and asks one question:
  `Run now? (ok / edit)`. Only `ok`, `1`, or `yes` counts as approval; a clear
  small task (`/waker` explicit, ≤2 tasks, one phase) uses the fast path.
- Waker never starts large work on a vague "maybe" — you must approve.

#### Step 3 — Start the supervisor

Foreground (visible in this terminal):

```bash
waker run --repo . --tasks .waker/tasks.yaml \
  --adapter opencode --model <provider/model> \
  --test "pytest tests/ -q" \
  --profile medium --max-cost 1.0
```

Background / detached (survives closing the chatbox):

```bash
waker start --detach --repo . --tasks .waker/tasks.yaml \
  --adapter opencode --model <provider/model> \
  --test "pytest tests/ -q" \
  --profile medium --max-cost 1.0
```

On Windows, use `--adapter generic --agent "claude -p --resume {session} {prompt}"`
for Claude Code (beta T1) or `--adapter generic --agent "gemini -p {prompt}"`
for Gemini CLI (T2; cost may be unmeasured).

On an interactive Windows desktop, `waker start --detach` opens the Cyber-Deck
window **automatically** (one window for this run). Disable with
`--no-watch-window`, `WAKER_NO_UI=1`, or `CI=1`; force with `--watch-window`.

#### Step 4 — Watch it live (read-only UI)

```powershell
waker status --repo .                         # table / JSON snapshot
waker watch --repo . --run <run_id>           # terminal Cyber-Deck
waker watch --repo . --run <run_id> --window  # separate Windows window (waits Enter)
waker watch --repo . --run <run_id> --mini    # one-line fallback for SSH/chatbox
waker dashboard --repo . --open               # optional web dashboard
```

The Cyber-Deck shows phase/task progress, test state, kicks, cost, event feed,
and the anti-slop quality row. The laser-beam animation is active only while the
run is genuinely running. Waker never shows synthetic progress.

#### Step 5 — Stop, recover, or resume

```bash
waker stop --repo .                         # stop current run (process tree kill)
waker status --repo . --format json         # machine-readable state
waker report --repo .                       # acceptance report
waker audit --all                           # optional repo-wide quality scan
```

- **Crash/reboot:** `waker run --resume <run_id> --repo .` continues the same
  run and **preserves the original `max_kicks` cap** (kicks never accumulate).
  Only pass `--max-kicks N` when you explicitly want to raise the cap.
- **Phase timeout:** extend the timed-out phase budget before resuming:
  `waker resume <run_id> --extend 30m --repo .` (keeps evidence, task status,
  and contract hash).
- **Blocked / failing:** read the report and kick history, fix the root cause
  (missing input, environment, wrong scope) and start or resume. Never edit
  tests to turn a run green; Waker detects test editing (`TAMPER`) and restores
  the files.

#### Step 6 — Read the final report

`waker status` / `waker report` tells you the truth from disk:

- `DONE` (exit 0) — every task has in-scope changes and every verify/gate
  passed. Review `git diff` and commit/merge yourself; Waker never merges or
  deploys.
- `TIMEOUT` (exit 7) — turn/wall-clock or phase budget was exhausted. Extend a
  timed-out phase or split the task.
- `BREAKER` (exit 2) — kick or cost budget was exhausted. Inspect the report,
  narrow the task, or explicitly raise `--max-kicks`/`--max-cost`.
- `SLOP` (exit 6, abort policy) — blocking anti-slop finding; fix the listed
  errors (kick policy makes the agent fix them first).
- `BLOCKED` (exit 3) — the agent reported it needs a credential/input.
- `SUSPECT_TEST` (exit 4) — tests look skipped/gamed/flaky; fix the test setup.
- `CONTRACT_TAMPER` (exit 8) / `VAULT_TAMPER` (exit 5) — the frozen contract or
  hidden-test vault changed; restore it and restart safely.
- Mid-run wake-ups (`TAMPER`, `FALSE_DONE`, `THRASH`, `STALL`, `FROZEN`,
  `HIDDEN_FAIL`, etc.) appear in the report's **Kick history** with the exact
  reason injected into the agent's next prompt.

### 3. Night Queue workflow — plan to morning report

Night Queue is for "grind through this list while I sleep": one queue of jobs,
run sequentially, with one approval gate and one All-Nighter window.

#### Step 1 — Start from chat (natural language)

```text
@waker queue setup <goal>
```

Other valid inputs:

- `@waker queue setup docs/night-plan.md` — use an existing plan file
  (natural-language plan is converted by Architect mode; queue YAML is imported
  directly).
- `@waker queue setup` **zero-arg** — Waker **always asks back first**: if it
  finds a candidate plan/handoff it restates it and asks
  `Use this plan? (ok / other file / describe a new goal)`; if nothing exists it
  runs a guided 3-question flow. It never silently picks, prepares, or runs a
  plan from chat history or disk.
- If a planning agent gave you a handoff block (`<!-- waker:handoff -->` with
  `Plan:` and `Next:`), copy the `Next:` line to be explicit.

#### Step 2 — Let the Architect convert it to a queue plan

The setup flow converts your goal/plan into `docs/night-queue.yaml` (or
validates an existing queue YAML), with these mandatory rules:

- explicit phases, **no auto-wrap**; max **3 tasks/phase**, **15–30m** phase
  budget, max **12 tasks** per default contract;
- every task has real `scope` + `verify`; ambiguous items stay `needs_input`;
- `depends_on`, `max_cost_usd`, and profile `overnight` included.

Grill-Me asks **0 questions** only when your input is explicit (never zero-arg)
**and** the setup agent's review finds no unresolved doubt. Otherwise it asks
only the missing/ambiguous blocking items in one round (max 3): total/per-job
cost cap (`max_total_cost_usd`, `max_cost_usd`), run window `HH:MM-HH:MM` +
phase minutes, and failure policy (`stop_on_failure` default vs
`--continue-on-failure`). If you say "whatever"/"up to you", it proposes safe
defaults from `.waker/night-rules.yaml` and shows them in the approval table,
never promising exact cost when the provider may not report it (`unknown/0`).

The agent writes the plan to a tracked file and emits:

```markdown
<!-- waker:handoff -->
Plan: docs/night-queue.yaml
Next: @waker queue setup docs/night-queue.yaml
<!-- /waker:handoff -->
```

#### Step 3 — Approval gate (required before arming)

The agent prints an approval table with job id/title, phases/tasks, time budget,
max cost per job, total cost cap, window, failure policy, and lint status
(`ready` / `needs_input`), then asks exactly one question:

```text
Run overnight? (ok / edit)
```

Only `ok`, `1`, or `yes` counts as approval; anything else is feedback. No job
is armed or run while any job is `needs_input`, and nothing runs before your
explicit approval. If you edit the plan, the agent edits the source →
`waker queue prepare` → prints the new table → asks again.

#### Step 4 — Arm and launch (one night, one queue)

After approval, the agent runs the equivalent of:

```bash
waker queue import --file docs/night-queue.yaml --repo .
waker queue prepare --repo .
waker queue arm --all --repo .          # --ready-only only if you explicitly agree
waker queue run --detach --repo . \
  --window 23:00-07:00 --max-total-cost 3.0 --watch-window
```

What happens next:

- `prepare` generates and lints one contract per job; `arm` freezes the manifest
  and contract hashes (`.waker/queue/manifest.yaml`, `spec_hash`, `armed_by`,
  `approved_at`).
- The queue daemon runs **one job at a time** in order under a repo lock. One
  job = one contract = one Waker run/session. `depends_on` waits for
  dependencies to succeed.
- Default failure policy is `stop_on_failure: true`: a failed/timeout job stops
  the queue and is never auto-retried. `on_failure: continue` (or
  `--continue-on-failure`) continues independent jobs.
- Only an `interrupted` job (crash/reboot while non-terminal) auto-resumes, via
  detached `waker start --resume <run_id> --detach`, at most **2 times**
  (`max_auto_resumes: 2`); after that the queue pauses with reason `interrupted`.
- All profiles default to **15 kicks**; a job's `max_kicks` overrides it (never
  adds on top). Resume preserves the cap and never accumulates kicks. `queue
  retry <id>` creates a fresh attempt with a fresh 15-kick cap.

**The All-Nighter window opens automatically** on an interactive Windows desktop
for `waker queue run`, `waker queue resume`, and `waker start`. It opens
**exactly one window for the whole queue/night** (`Waker All-Nighter`, running
`waker queue watch`), reuses it across every job/phase, and dedupes with
`.waker/queue/watch.window`; it never opens one per job/sub-phase. Opt out with
`--no-watch-window`, `WAKER_NO_UI=1`, or `CI=1`; `--watch-window` forces it.
On headless/non-Windows it prints the `waker queue watch` / `--mini` fallback.

If you prefer pure CLI without chat, the manual flow is:
`waker queue import` → `prepare` → `list` → `arm --all` (or `--ready-only`) →
`run --detach` (same flags as above).

#### Step 5 — During the night (no babysitting needed)

- Watch the single All-Nighter deck: queue header, night ladder, event feed,
  active job/run/phase/task telemetry. The laser-beam border animation runs only
  while the queue is `running` and the daemon is alive; completed/paused queues
  show a static final frame (honest UI, no fake progress).
- Manual watch commands:
  `waker queue watch --repo .`, `--window`, `--mini`, `--no-fx`.
- Read real state any time:

  ```bash
  waker queue status --repo .
  waker queue list --repo .
  waker queue show <job_id> --repo .
  ```

- Chat controls:

  ```text
  @waker queue status        # read-only real state
  @waker queue report        # morning/report summary
  @waker queue pause         # finish current job, then pause
  @waker queue stop          # stop current job + daemon
  @waker queue resume        # resume paused/stopped queue with armed jobs
  @waker queue retry <id>    # new attempt for failed/timeout/interrupted job
  @waker queue go            # start an already prepared + armed queue
  ```

  `@waker queue go` reads state first: if `running`, it reports that and opens
  no second daemon/window; if `paused`/`stopped`/`failed` with armed jobs it
  runs `waker queue resume --detach --repo . --watch-window`; if prepared +
  armed but not started it runs `waker queue run --detach --repo . --watch-window`;
  if there are no armed jobs or any `needs_input` job it reports state and stops.
  It **never auto-arms and never bypasses the approval gate**.

- To change the plan mid-night: `waker queue stop --repo .` → edit the source →
  `waker queue prepare --repo .` → approve again → `arm`. The armed manifest is
  frozen, so editing `queue.yaml` alone is not reloaded by the daemon.

#### Step 6 — Morning report and next action

```bash
waker queue report --morning --repo .
# or in chat:
@waker queue report
```

The report shows queue status, counts (`done` / `failed` / `timeout` / ...),
total cost and tokens, jobs armed for the next night, and a per-job table with
diagnosis, run id, attempt, resume count, duration, kicks, cost, tokens, max
cost, contract path, and report path.

Then drill into any job:

```bash
waker queue show <job_id> --repo .
waker status --repo . --run <run_id>
waker report --repo . --run <run_id>
cat .waker/runs/<run_id>/report.md    # acceptance report + kick history
cat .waker/queue/events.jsonl         # audit events
```

Decide the next action:

| Report shows | What to do |
|---|---|
| All jobs `done` | Review `git diff` and test results; commit/merge yourself (Waker never merges/deploys). |
| A job `failed` / `timeout` | Read its run report/kick history, fix the cause or narrow the task, then `waker queue retry <job_id> --repo .` (fresh attempt, fresh 15-kick cap). |
| Queue stopped on failure, other jobs still armed | Fix/retry the failed job, then `waker queue resume --detach --repo . --watch-window` or `@waker queue go`. |
| Jobs remain `armed` for the next night | Run the next night with `waker queue resume --detach --repo . --watch-window` (after your window starts) or `@waker queue go`. |
| Job `needs_input` | Answer the missing scope/verify/cost/window detail, re-prepare, approve, re-arm. |
| Plan changed | `stop` → edit source → `prepare` → approve (`Run overnight? (ok / edit)`) → `arm` → run. |

For Gemini/generic queue workers (`adapter: generic`, `agent_command: "gemini -p {prompt}"`),
cost may be unmeasured and recorded as `0`/unknown; check the per-job results
yourself rather than trusting the cost number alone.

### 4. Copy-paste command cheat sheet

```bash
# One-time
pip install --upgrade waker-ai
waker setup
waker doctor --inject-test
waker detect

# Single run: plan -> lint -> start -> watch -> report
waker plan --prompt "Phase 1: ..., scope: ..., verify: ..." --out .waker/tasks.yaml --repo .
waker lint --tasks .waker/tasks.yaml --repo .
waker start --detach --repo . --tasks .waker/tasks.yaml \
  --adapter opencode --model <provider/model> --test "pytest -q" \
  --profile medium --max-cost 1.0
waker watch --repo . --run <run_id>            # --window / --mini
waker status --repo .
waker report --repo .
waker stop --repo .

# Resume / recover
waker run --resume <run_id> --repo .           # preserves max_kicks
waker resume <run_id> --extend 30m --repo .    # timed-out phase

# Night Queue CLI (full flow)
waker queue import --file docs/night-queue.yaml --repo .
waker queue prepare --repo .
waker queue list --repo .
waker queue arm --all --repo .                 # or --ready-only when approved
waker queue run --detach --repo . --window 23:00-07:00 --max-total-cost 3.0 --watch-window
waker queue status --repo .
waker queue watch --repo .                     # --window / --mini / --no-fx
waker queue report --morning --repo .
waker queue pause --repo .
waker queue stop --repo .
waker queue resume --detach --repo . --watch-window
waker queue retry <job_id> --repo .
```

Chat triggers: `/waker <goal>`, `@waker queue setup <goal>`,
`@waker queue setup <plan-file>`, `@waker queue setup` (zero-arg — always asks
back first), `@waker queue go`, `@waker queue status|report|pause|stop|resume`,
`@waker queue retry <id>`.

### 5. Safety rules that apply to every mode

- Never start/arm/run before explicit approval; never bypass the approval gate
  or auto-arm from chat.
- Never invent `scope` or `verify`; ambiguous work stays `needs_input` or gets a
  blocking question.
- Never edit tests or `tasks.yaml` after starting; Waker hashes both and reports
  `TAMPER` / `CONTRACT_TAMPER`.
- Waker never merges, deploys, or rewrites history. Only the disk evidence and
  verify exit codes decide `DONE`; review the diff and commit yourself.
- Cost guards are exact only for OpenCode. Claude is best-effort; generic/PTY
  workers (including Gemini via `agent_command`) may report `0`/unknown cost.
- One All-Nighter window per queue/night, and one Cyber-Deck window per run;
  never start a second daemon/window to "watch" the same work.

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
| Overnight job queue + morning report | ❌ | partial | ❌ | ✅ v2.4 |
| Auto-open single All-Nighter window | ❌ | ❌ | ❌ | ✅ v2.4 |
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

After installing or upgrading, sync the chatbox skill once:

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

On an interactive Windows desktop, `waker start --detach` now opens the
Cyber-Deck window automatically. Pass `--no-watch-window` (or set
`WAKER_NO_UI=1` / `CI=1`) to disable it; `--watch-window` forces it.

### How to see it live

```powershell
# Watch the current run in this terminal
waker watch --repo . --run <run_id>

# Windows: force a separate terminal window (waits for Enter before closing)
waker watch --repo . --run <run_id> --window

# SSH / chatbox / no GUI fallback
waker watch --repo . --run <run_id> --mini
```

`--window` is Windows-only. If it cannot open, use `--mini`; do not start a
second run just to view progress.

## Night Queue

Plan and run a supervised queue of jobs overnight from chat or CLI. Full
operations guide: [`docs/NIGHT_QUEUE_RUNBOOK.md`](docs/NIGHT_QUEUE_RUNBOOK.md).

### Quick CLI flow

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

Queue plan example (source plan written by Architect mode or by hand):

```yaml
version: 1
settings:
  default_profile: overnight
  adapter: opencode
  model: opencode-go/deepseek-v4.1-flash
  test: python -m pytest tests/ -q
  window: "23:00-07:00"
  max_total_cost_usd: 3.0
  stop_on_failure: true
  max_jobs_per_night: 4
  auto_resume_interrupted: true
  max_auto_resumes: 2
jobs:
  - id: j1-docs
    title: Write the runbook
    prompt: "Write docs/runbook.md with setup and rollback steps"
    max_cost_usd: 0.30
    max_kicks: 15
    on_failure: stop
  - id: j2-tests
    title: Add regression tests
    tasks_file: docs/jobs/j2-tests.yaml
    max_cost_usd: 0.40
    max_kicks: 15
    depends_on: [j1-docs]
    on_failure: stop
```

One job = one contract = one run/session. `queue prepare` generates and lints
each job contract; `queue arm` freezes the manifest and contract hashes. Editing
the source plan after arming is not reloaded mid-night — stop the queue, edit,
re-prepare, re-approve, and re-arm.

### Night rules

- **Sequential**: one job at a time in queue order; never parallel.
- **Repo lock**: only one queue daemon holds the lock for a repo.
- **`depends_on`**: a job runs only after its dependencies succeeded.
- **Explicit phases**: no auto-wrap; max **3 tasks/phase**, phase budget
  **15–30m**, every task needs a real `scope` + `verify`; max **12 tasks** per
  default contract.
- **Failure policy**: `stop_on_failure: true` by default; failed/timeout jobs
  are terminal and are never auto-retried. Use `on_failure: continue` per job
  (or `--continue-on-failure`) to continue independent jobs.
- **Interrupted auto-resume**: only jobs interrupted by crash/reboot are
  resumed automatically, at most **2 times** (`max_auto_resumes: 2`) via detached
  `waker start --resume <run_id> --detach`. Terminal failures stay stopped;
  retry them explicitly with `waker queue retry <id>`.
- **Kick cap**: all profiles (`small`, `medium`, `large`, `overnight`) default
  to **15 kicks**. Resume preserves the existing cap and never accumulates;
  only explicit `--max-kicks N` raises it. Retry starts a fresh attempt with a
  fresh cap (no cross-attempt accumulation).
- **Pause / stop / resume / retry**:
  ```bash
  waker queue pause --repo .       # finish current job, then pause
  waker queue stop --repo .        # stop current job + daemon
  waker queue resume --detach --repo . --watch-window
  waker queue retry <id> --repo .  # new attempt for failed/timeout/interrupted job
  ```

### Chat workflow: `@waker queue setup` and `@waker queue go`

Chat trigger: `@waker queue setup <goal>` (alias `@waker-queue-setup <goal>`).
The same single `waker` skill handles both single runs and Night Queue.

- `@waker queue setup <goal>` — new plan from a plain-language goal.
- `@waker queue setup <plan-file>` — read an existing plan file (a natural
  language plan is converted by Architect mode; queue YAML is imported
  directly).
- `@waker queue setup` **with no prompt/goal/plan always asks back first**: it
  shows any chatbox/handoff/candidate plan it found and asks for confirmation
  (`Use this plan? (ok / other file / describe a new goal)`); if none exists it
  runs a guided 3-question flow. Zero-arg never gets the 0-question skip, even
  if a plan looks complete.
- **Grill-Me asks 0 questions** only when the input is explicit (never
  zero-arg) AND the setup agent's review finds no unresolved doubt: plan
  identity/scope/verify, cost caps, window/phase budgets, and failure policy are
  all clear.
- Planning agents save the plan to a tracked file and emit a copyable handoff:

  ```markdown
  <!-- waker:handoff -->
  Plan: docs/night-plan.md
  Next: @waker queue setup docs/night-plan.md
  <!-- /waker:handoff -->
  ```

- Before arming, the agent prints the approval table and asks **one** question:
  `Run overnight? (ok / edit)`. Only `ok`, `1`, or `yes` counts as approval;
  anything else is feedback. A plan edit means: edit source → `waker queue
  prepare` → print the table again → ask again.
- `@waker queue go` starts only an already **prepared + armed** queue: it reads
  the real state first, reuses a running queue without opening a second daemon
  or window, resumes paused/stopped/failed queues with armed jobs, runs armed
  queues not yet started, and stops with a status report if there are no armed
  jobs or any `needs_input` job. It never auto-arms and never bypasses the
  approval gate.

### One All-Nighter window

`waker queue watch` renders the read-only All-Nighter deck for the whole queue:
queue header, night ladder, event feed, active run/phase/task telemetry, and the
Cyber-Deck laser-beam border. The beam animation runs only while the queue is
`running` and the daemon is alive; finished queues show a static final frame.

`--watch-window` opens **exactly one All-Nighter window for the whole
queue/night** and reuses that single window across every job and phase; it never
opens one per job/phase (marker dedupe in `.waker/queue/watch.window`). On an
interactive Windows desktop the window opens **automatically** for
`waker start`, `waker queue run`, and `waker queue resume` (pass
`--no-watch-window`, set `WAKER_NO_UI=1`, or set `CI=1` to opt out). Headless,
non-Windows, and CI runs skip the window and fall back to the printed
`waker queue watch` / `--mini` command. An explicit `--watch-window` still
forces it. Manual window: `waker queue watch --repo . --window`.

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

Gemini CLI runs through the generic/T2 adapter (fresh process/context digest,
no native session resume). Its cost may not be measured, so the queue records
`0`/unknown for cost; use `--max-cost`/cost guards with that caveat in mind.

### Queue artifacts

- `.waker/queue/state.json` — runtime source of truth (status, jobs, cost, resumes)
- `.waker/queue/events.jsonl` — append-only audit events
- `.waker/queue/report.md` — morning report from `waker queue report --morning`
- `.waker/runs/<run_id>/run.json` + `report.md` — per-job run state and acceptance

If you already installed the skill, re-run `waker setup` (or
`waker install-skill --for opencode|claude|gemini|generic`) to sync the updated
Night Queue section, then restart the chat CLI.

## Chatbox-first planning and timeout profiles

### Grill-Me only when the prompt is vague

The chatbox follows a conditional **Grill-Me Check** before planning:

- Prompt already has goal, scope, verify and required inputs:
  **silent-pass, 0 questions**.
- Prompt is missing blocking information: ask at most **3 questions, one round**.
- Questions are blocking only; preferences/naming/style are never grilled.
- "Whatever you decide" / "up to you" for a preference is recorded as a
  preference; it is never used to invent `scope` or `verify`.
- The instruction lives in the `waker` skill; code-enforced `questions.yaml` is
  not required.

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
waits for `ok` / `1` / `yes`, and supports natural-language edits such as
"increase P2 to 3h, keep P1 at 30m" before the contract is frozen. Small clear
tasks use the `/waker` fast path; non-TTY/chatbox mode never reads raw terminal
keys.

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

Explicit flags still win over profile values. Every profile defaults to 15
kicks; per-job `max_kicks` overrides it (it does not add on top). `waker run
--resume` without `--max-kicks` preserves the run's original cap — kicks never
accumulate across resumes. Only an explicit `--max-kicks N` raises the cap.
Wall-clock or turn exhaustion returns diagnosis **`TIMEOUT`** (exit 7), separate
from `BREAKER` (kick/cost limits). `verify_timeout` and `freeze_after` remain
distinct signals.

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

The Cleanliness Score is `0–100` (`score = 100 - 10 * errors - 3 * warnings`);
the grade (A/B/C/D/F) is diagnostic, not a success threshold. The gate blocks
`DONE` only when an actionable finding has severity `error`; warnings lower the
score/grade but do not block. The badge is a static shields.io Markdown snippet:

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
violation in the same file still blocks. For legacy metric rules
(`SLOP003/004/005/008`) the baseline key is stable across message/line/number
changes so old debt is not re-blamed after an unrelated edit; new files, new
symbols, and non-metric/security rules still match by message identity. Use
`waker audit --baseline-file <path>` (or `--baseline <path>.json`) to select
another baseline. `waker run --no-baseline` disables baseline suppression for
that run. If you intentionally fix old debt in a file, include it in the task's
`scope` or handle it in a separate cleanup job.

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
  is planned. See [`docs/BLIND_EVALUATION_SPEC.md`](docs/BLIND_EVALUATION_SPEC.md).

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
| contract hash | moving the goalposts mid-run (`CONTRACT_TAMPER`) |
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
Gemini/generic queue workers using `agent_command` are T2, so their cost may be
unmeasured (recorded as `0`/unknown).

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
waker start       supervise in the background (--detach; auto-opens Cyber-Deck on Windows)
waker stop        stop a run (tree kill)
waker serve       loopback HTTP control plane
waker status      markdown/JSON snapshot
waker watch       live Rich TUI (--window, --mini, --no-fx, --hold)
waker dashboard   static HTML or live web dashboard
waker report      print the acceptance report
waker doctor      environment + adapter tier + injector test
waker setup       detect CLIs and install the skill (one command)
waker install-skill  opencode / claude / gemini / generic
waker queue       night queue: add/import/prepare/arm/run/status/watch/report/stop/pause/resume/retry
```

## Demo

The animated demo at the top is generated by
[`scripts/make_demo_gif.py`](scripts/make_demo_gif.py). The 45-second recording
script lives in [`docs/demo-45s.md`](docs/demo-45s.md).

## Design

Full design and decision log: [`plan.md`](plan.md).
Night Queue runbook: [`docs/NIGHT_QUEUE_RUNBOOK.md`](docs/NIGHT_QUEUE_RUNBOOK.md).
Release notes: [`docs/release-v2.4.0.md`](docs/release-v2.4.0.md),
[`docs/release-v2.4.1.md`](docs/release-v2.4.1.md), and
[`docs/release-v2.4.2.md`](docs/release-v2.4.2.md).
Phase reports: `.waker/runs/phase1_report.md`, `phase2_report.md`, `phase3_report.md`.

## Status

**v2.4.2 — cross-platform CI patch** — fixes Python 3.11 f-string syntax in
the dashboard history renderer, makes POSIX `kill_tree` safe for the caller's
process group, and treats Linux zombie processes as dead so queue monitoring
never hangs (plus the v2.4.1 README walkthrough). **v2.4.0 — Night Queue &
All-Nighter UI** — chat-first
overnight queue, single auto-opening All-Nighter Cyber-Deck window,
Gemini/generic queue worker support, unified 15-kick profiles with
non-accumulating resume, stable legacy baseline keys, English-first
docs/skills/UI, plus the v2.3.2 integrity hardening (test-config protection,
daemon auth, explicit checkpoints, and contract tamper diagnosis).

Maturity:

- **Anti-Slop gate** — Python stdlib only; 30+ rules; full pytest suite green.
- **OpenCode T1** — live E2E verified.
- **Claude T1** — beta: command/stream/permission handling unit-tested, no live
  CI run yet (the CLI is not installed on the build runner).
- **Gemini/generic T2** — queue `agent_command` integration tested; cost may be
  unmeasured (`0`/unknown).
- **PTY T3** — Windows only; POSIX support is planned.
- **Cost guard** — exact for OpenCode, best-effort for Claude, 0 for generic/PTY.
- **Integrity guards** — test-config hashing, daemon bearer auth,
  `--checkpoint auto|off|required`, and `CONTRACT_TAMPER` exit code 8.

PyPI: **v2.4.2 is the current release** of this repository.

## License

MIT
