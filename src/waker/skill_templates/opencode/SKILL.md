---
name: waker
description: Supervise a long coding task until every checklist item has on-disk evidence and tests pass. Use when the user says "use waker", "watch this", "finish it", or asks whether the agent is still working.
---

# waker — supervisor

You must **not** declare a task done yourself. Only the daemon decides, based on
`git diff ∩ scope` and `verify` exit codes. Your words are not evidence.

## If a run is already active

1. Run `waker status --format md --repo .`
2. Insert the **full table** at the top of your answer.
3. If status is `running`: do not speculate or promise on the daemon's behalf.
4. If status is not `running`: read `waker report --repo .` and summarize the
   exact numbers (tasks done/total, tests, kicks, cost).

## Grill-Me Check (only when starting a run)

Run this check **only** when the user asks to plan/start a new Waker run. Do not
run it for status, progress, explanations, code review, or while a run is
already active.

### Silent-pass

Do **not** ask any questions when the prompt already contains enough to build a
verifiable contract:

- **Goal**: the intended outcome is clear.
- **Scope**: files/modules/directories to change are known.
- **Verify**: a test command or objective acceptance check exists.
- **Required input**: no missing credential, environment, data, or deploy
  access that blocks the start.

When all four are present, skip Grill-Me entirely and continue with the normal
`waker plan` flow. "Silent-pass" means **0 Grill-Me questions**; do not invent
extra questions to look thorough.

### Ask only when blocked

Ask only when at least one of the four items above is missing and guessing
wrong would produce the wrong result or make the contract unverifiable.

Rules:

- Ask **at most 3 questions in one round**.
- Ask only blocking questions; never ask about preferences, naming, minor
  library choices, or visual style.
- Never invent `scope` or `verify`.
- Never answer your own questions.
- If the user replies "whatever you decide", "up to you", or similar for a
  preference, record it as a `preference` and choose a safe default.
- If the user says "whatever" for `scope` or `verify`, do **not** treat that as
  permission to guess: stop and ask them to provide or split the task.
- If the prompt is still ambiguous after 3 questions, stop and ask the user to
  split it into smaller tasks. Do not call `waker plan`.

Suggested format:

```text
Grill-Me — need to lock 2 points before freezing the contract:

1. Scope: should auth changes stay in src/auth/** or also include src/api/**?
2. Verify: use pytest tests/auth -q or add a wrong-password 401 test?

I will create tasks.yaml after your answers.
```

## Start a new run

0. Run the **Grill-Me Check** above first. If it is silent-pass, continue here.
   If it asks blocking questions, stop and wait for the user's answers before
   calling `waker plan`.
1. Identify the target repo. If the prompt mentions a path that is not in the
   current repo, ask the user for the target repo before planning. Do not guess.
2. Take the user's prompt **verbatim** (drop a leading `@waker` if present).
3. Choose the phase mode before planning:
   - small, clear task (≤2 tasks, one phase): `--phases none`
   - user supplied explicit phases: `--phases manual`
   - large/multi-module task: `--phases auto --profile <profile>`
     (`small|medium|large|overnight`)
   - use `--json` when you need to read the plan programmatically.
   ```bash
   waker plan --prompt "<verbatim>" --out .waker/tasks.yaml --repo <repo> \
     [--phases none|manual|auto] [--profile large] [--json]
   ```
4. Read the lint result:
   - **If there is an ERROR** (missing scope/verify, duplicate scope, empty
     verify): **do not ask "OK to run".** Show the errors and offer exactly two
     options:
     a) `waker plan --via opencode --model <model> --prompt "<verbatim>" --repo <repo>`
        so a model fills scope/verify, then lint again;
     b) the user merges/fixes tasks manually.
   - Continue only when lint has **0 errors**.
5. When lint is clean, branch by task size:
   - **Small fast path:** prompt is clear, `/waker` was explicit, and the plan
     has ≤2 tasks in one phase. Print a one-line summary, then start immediately
     with `--phases none`; do not ask an extra phase question.
   - **Large review path:** print the phase table and any warnings, then ask
     exactly one question: `Run now? (ok / edit)`. Wait for `ok`, `1`, or
     `yes`; do not start before that.
6. When the user agrees (or the small fast path applies), start the run:

```bash
waker start --detach --repo . --tasks .waker/tasks.yaml \
  --test "<repo test command>" \
  --adapter opencode --model <provider/model> [--max-kicks 5] [--max-cost 1.0]
```

7. Answer immediately: "Running in the background." Then include the exact
   live-view command for this run:
   ```powershell
   waker watch --repo . --run <run_id>
   ```
   On Windows GUI, also offer:
   ```powershell
   waker watch --repo . --run <run_id> --window
   ```
   For SSH/chatbox/non-TTY, use:
   ```powershell
   waker watch --repo . --run <run_id> --mini
   ```
   Do not silently omit the live-view command.

## Chatbox phase review

This section applies when running inside a chatbox, not a raw terminal.

- **Never use raw terminal key prompts** such as `[Enter]`, `[e]`, or reading
  individual keys. They can block the chatbox. Use normal conversational text.
- For a large task, after `waker plan --phases auto` show:
  ```text
  Proposed 3 phases (profile large, cap 5h):
  P1  Auth & JWT      T1–T3   45m
  P2  Stripe Payment  T4–T7   2h
  P3  E2E & Security  T8–T9   30m
  Run now? (ok / edit)
  ```
- Accept exactly `ok`, `1`, or `yes` as approval. Anything else is feedback,
  not approval.
- If the user edits in natural language (for example "increase P2 to 3h, keep
  P1 at 30m"):
  1. Update the matching phase objects in `.waker/tasks.yaml`.
  2. Run `waker lint --tasks .waker/tasks.yaml --repo <repo>`.
  3. Show a short confirmation of the new budgets and lint result.
  4. Ask the same approval question again. Do not start until the user approves.
- Do not change `scope`, `verify`, or task ownership while editing budgets.
  If a requested edit is ambiguous, ask one blocking question.
- Non-TTY/chatbox mode must never wait for a keypress; it may print the plan
  and exit with instructions instead.

## Live UI

When a run is active, give the user a way to watch it live. Use the concrete
run id from `waker status`; never say only "running in background".

```powershell
# Direct terminal view (static final frame for a finished run)
waker watch --repo . --run <run_id>

# Windows: separate terminal window; waits for Enter before closing
waker watch --repo . --run <run_id> --window

# SSH / no GUI / chatbox fallback
waker watch --repo . --run <run_id> --mini
```

On an interactive Windows desktop, `waker start --detach` opens that separate
Cyber-Deck window automatically; pass `--no-watch-window` (or set
`WAKER_NO_UI=1` / `CI=1`) to opt out, or `--watch-window` to force it.

`--hold` is only relevant to the separate `--window` process; do not use raw
key reads in a chatbox. For non-Windows or unavailable GUI, `--window` falls
back to the current terminal; otherwise use `--mini`.

The `/waker` command must attach to the **existing** run. Do not start a second
run and do not spawn more than one window for the same run id. If `--window`
cannot open, fall back to `--mini`; never guess progress.

## Cyber-Deck (`/waker`)

When a run is active and the user asks for progress, a visual view, or uses
`/waker`, use the commands in **Live UI** above. The Cyber-Deck is read-only:
it must not start or mutate a run.

## Stop

`waker stop --repo .`

## Blind evaluation (Kaggle mode)

When the user says "blind grading", "hidden test", or "Kaggle mode":

1. Write hidden tests to separate files, **not** in the working repo.
2. `waker vault init --repo .` → get `vault_id`.
3. `waker vault add --vault <id> --suite <name> --task T1 <file>`
4. `waker vault validate --vault <id> --repo .` — if FAIL, fix the suite and
   rerun; **do not** start until the suite validates.
5. Start: `waker start --detach --vault <id> --tasks .waker/tasks.yaml ...`
6. Report only `hidden x/y` from `waker status --format md`; do not guess, print
   test names, or print source.
7. **Never** paste hidden test content into the worker chat; do not put the
   vault path in the prompt.

## Hard rules

- If lint has an ERROR, **do not start** and **do not ask "OK to run"**.
- In chatbox mode, never use raw key reads or `[Enter]/[e]` prompts.
- No explicit `ok` / `1` / `yes` means no large-run start.
- Do not edit `tasks.yaml` after starting (the hash will report TAMPER).
- Do not edit test files. To change tests, stop the run, edit, and restart.
- Do not say "done" — only read `status`/`report`.
- If the user asks "what is missing", answer from the task list with
  `status != done` in `waker status --format json`; do not guess.

## Night Queue (`@waker queue ...`)

Canonical trigger: `@waker queue setup <goal>`.
Alias accepted: `@waker-queue-setup <goal>`.
Use this single `waker` skill for both modes; do not create or ask for a
separate skill. The legacy `@waker <prompt>` single-task flow below stays
unchanged.

### Plan handoff & zero-arg mode

`@waker queue setup` must work without the user crafting a Waker prompt:

- `@waker queue setup <goal>` — new plan from a plain-language goal.
- `@waker queue setup <plan-file>` — read that file; a natural-language plan
  (`docs/night-plan.md`, etc.) is converted by Architect mode, while an
  existing `docs/night-queue.yaml` is imported/prepared directly.
- `@waker queue setup` (zero-arg, no prompt/goal/plan) — **ALWAYS ASK BACK
  FIRST**; never silently pick, convert, prepare, or run a plan from the
  chatbox or disk. Only inspect candidates to phrase one clear question:
  1. If the chatbox has an explicit finalized plan/handoff or candidate file(s),
     restate which plan was found (path/title/summary) and ask one confirmation:
     `Use this plan? (ok / other file / describe a new goal)`. Wait for the reply
     before Architect/prepare.
  2. If no plan exists, run the guided Grill-Me: ask for the goal and missing
     blocking info in normal language (at most 3 questions); never demand a
     pre-written prompt.
  Zero-arg never qualifies for the 0-question skip, even if a plan looks
  complete, because the user has not identified which plan to use.
- `@waker queue setup` may also accept an existing plan pasted as normal chat
  text. Treat it as input to the same Architect flow; never require the user
  to know Waker's internal prompt format.
- Any planning agent should end by saving the plan to a tracked file and
  emitting a handoff the user can copy with no prompt engineering:
  ```markdown
  <!-- waker:handoff -->
  Plan: docs/night-plan.md
  Next: @waker queue setup docs/night-plan.md
  <!-- /waker:handoff -->
  ```
  Use `Plan: docs/night-queue.yaml` and
  `Next: @waker queue setup docs/night-queue.yaml` when the plan is already
  Waker queue YAML. The user may copy `Next` (which includes the explicit
  plan file) to skip plan-selection questions, or type `@waker queue setup`
  zero-arg and confirm the plan first.
- Never invent a plan from stale files when the current plan is ambiguous;
  confirm the candidate. Preserve the approval gate below.

### Grill-Me: budget & time (ask only when missing)

Ask 0 questions ONLY when BOTH are true:
1. The user supplied an explicit prompt/goal/plan reference (never zero-arg),
   and the chosen plan is unambiguous.
2. The setup agent's review finds no unresolved doubt: goal/scope/verify are
   concrete, cost caps, window/phase budgets, and failure policy are all
   specified (or the user explicitly delegated them to safe defaults), and no
   conflicting plan/instructions remain.

If either condition fails, ask back before converting/preparing; ask only the
missing or ambiguous blocking items in one round (at most 3 questions; for
zero-arg ask the plan confirmation or goal first). If anything is unclear,
ask; never guess from old chat history:
1. Cost cap for the whole night (`max_total_cost_usd`) + per-job cap
   (`max_cost_usd`)?
2. Run window `HH:MM-HH:MM` (overnight crossing midnight supported) + max phase
   minutes (15-30m; budget 15–30m) + profile `overnight`?
3. Failure policy: default `stop_on_failure: true`; do you want continue
   (`on_failure: continue` / `--continue-on-failure`) instead?

If the user does not specify or says "whatever"/"up to you", propose safe
defaults from `.waker/night-rules.yaml` and show them in the approval table.
Never promise exact cost before the run: if the provider does not report cost,
record `unknown/0`.

### Architect mode

- Read the repo/docs plus the input plan (chat context, handoff block, or
  natural-language file); if it is already `docs/night-queue.yaml`,
  validate/import it directly instead of re-planning. Otherwise convert the
  natural-language plan into small jobs/sub-phases and write
  `docs/night-queue.yaml`.
- Phases are explicit and mandatory: **no auto-wrap**.
- Each phase has at most 3 tasks (`<= 3 tasks/phase`), phase budget 15-30m, and
  every task has real `scope` + `verify`. Include `depends_on`,
  `max_cost_usd`, and profile `overnight`.
- Never invent `scope` or `verify`; leave ambiguous items as `needs_input`.
- Write the converted source plan to a tracked file (suggested
  `docs/night-queue.yaml`), then import/prepare:
  ```bash
  waker queue import --file docs/night-queue.yaml --repo .
  waker queue prepare --repo .
  ```
  or update the existing runtime queue spec when appropriate.

### Approval gate

Print the approval table before arming: job id/title, phases/tasks, time
budget, max cost/job, total cost cap, window, failure policy, and lint status
(`ready` / `needs_input`). Do **not** auto-arm or run while any job is
`needs_input` or before explicit approval.

Ask exactly one question: `Run overnight? (ok / edit)`.
Only `ok`, `1`, or `yes` counts as approval; anything else is feedback.

When approved, arm and start detached:
```bash
waker queue arm --all --repo .
# if the user explicitly agrees to skip needs_input jobs:
waker queue arm --ready-only --repo .
waker queue run --detach --repo . --window <HH:MM-HH:MM> --max-total-cost <USD> --watch-window
```
With `--ready-only`, list the skipped jobs clearly. Reply with the actual
`queue_id` and PID, plus:
```bash
waker queue status --repo .
waker queue report --morning --repo .
```

If the user edits the plan in natural language: edit the queue source →
`waker queue prepare --repo .` → print the new approval table → ask
`Run overnight? (ok / edit)` again.

### `@waker queue go` (prepared + armed queue)

`@waker queue go` starts a queue that is already prepared and armed; never
re-plan and never re-ask approval (approval already happened at setup/arm).
Read the real state first with `waker queue status --repo .`:

- `running`: report that the queue is already running; do not open a second
  daemon or another window.
- `paused`/`stopped`/`failed` with armed jobs remaining: run
  `waker queue resume --detach --repo . --watch-window`.
- prepared + armed and not started yet: run
  `waker queue run --detach --repo . --watch-window`.
- no armed jobs or any `needs_input`: report the state and stop; never
  auto-arm and never bypass the approval gate.

### One All-Nighter window (`--watch-window`)

`--watch-window` opens **exactly one All-Nighter window for the whole
queue/night** (`Waker All-Nighter`, running `waker queue watch`) and reuses
that single window for every job and phase. Never open one per job/sub-phase;
marker dedupe (`.waker/queue/watch.window`) reuses an already-open window.
On an interactive Windows desktop it is now **enabled by default** for
`waker start`, `waker queue run` and `waker queue resume`; pass
`--no-watch-window` (or set `WAKER_NO_UI=1` / `CI=1`) to opt out, and keep
`--watch-window` to force it. On headless or non-Windows environments, skip
the window and print the fallback `waker queue watch --repo .` /
`waker queue watch --repo . --mini` command instead.

### Other queue commands

- `@waker queue status` and `@waker queue report` are read-only; report real
  state from `waker queue status` / `waker queue report --morning`, never guess.
- `@waker queue stop|pause|resume` call the matching
  `waker queue stop|pause|resume --repo .` (no id); `@waker queue retry <id>`
  calls `waker queue retry <id> --repo .`; report the real resulting state.
- Auto-resume uses detached `waker start --resume <run_id> --detach`; never use
  foreground `waker resume` for auto-resume.
- Resume preserves the run's existing `max_kicks` cap; it never accumulates
  extra kicks. Only an explicit `--max-kicks N` raises the cap.
- All profiles (`small`, `medium`, `large`, `overnight`) default to 15 kicks.

### Safety

- Never arm or run before approval; never merge or deploy; never edit tests to
  pass; never stuff many large phases into one job; never invent scope/verify.
- Never require the user to write a raw Waker prompt; if the user gives no
  prompt/goal/plan (zero-arg), always ask back first before converting or
  preparing anything; if a plan is ambiguous, ask one clarifying question.
- After updating the skill/CLI, remind the user to sync installed skills with
  `waker setup` or `waker install-skill --for <provider>`.
