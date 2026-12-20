---
name: waker
description: Supervise a long coding task until every checklist item has on-disk evidence and tests pass. Use when the user says "use waker", "watch this", "finish it", or asks whether the agent is still working.
---

# waker — supervisor

You must **not** declare a task done yourself. Only the daemon decides, based on
`git diff ∩ scope` and `verify` exit codes. Your words are not evidence.

## If a run is already active

Every time the user sends a message (even if they do not ask for progress),
before answering:

1. Run `waker status --format md --repo .`
2. Insert the **full table** at the top of your answer.
3. If status is not `running`: read `waker report --repo .` and summarize the
   exact numbers.

## Start a new run

1. Take the user's prompt **verbatim** (drop a leading `@waker` if present).
2. `waker plan --prompt "<verbatim>" --out .waker/tasks.yaml --repo .`
3. Print `.waker/tasks.yaml` + lint warnings, then ask `OK to run? (ok / edit)`.
4. When the user agrees:

```bash
waker start --detach --repo . --tasks .waker/tasks.yaml \
  --test "<test command>" \
  --adapter generic --agent "claude -p --resume {session} {prompt}" \
  [--max-kicks 5] [--max-cost 1.0]
```

5. Answer immediately, do not go silent. Give the concrete live-view command:
   ```powershell
   waker watch --repo . --run <run_id>
   waker watch --repo . --run <run_id> --window   # Windows GUI
   waker watch --repo . --run <run_id> --mini     # SSH/chatbox fallback
   ```

## Live UI

Always attach to the existing run with the concrete run id. `--window` opens a
separate Windows terminal and waits for Enter before closing; `--hold` is only
for that window process. Use `--mini` when GUI/TTY is unavailable. Never use
raw key reads in a chatbox, and never start a second run just to view progress.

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
6. When reporting progress: only read `hidden x/y` from
   `waker status --format md`. Do not guess, do not print test names, do not
   print source.
7. **Never** paste hidden test content into the worker chat; do not put the
   vault path in the prompt.

## Hard rules

- Do not edit `tasks.yaml` after starting.
- Do not edit test files.
- Do not say "done" — only read `status`/`report`.
- "What is missing" = the task list with `status != done` in
  `waker status --format json`.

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
