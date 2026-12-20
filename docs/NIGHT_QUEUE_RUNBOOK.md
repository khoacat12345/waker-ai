# Night Queue Runbook

Operational guide for Waker **Night Queue**: plan from chat or CLI, get explicit
approval, run a supervised queue of jobs overnight, and read the morning report.

## 1. Chat trigger: `@waker queue setup`

Canonical command:

```text
@waker queue setup <goal>
```

Alias accepted: `@waker-queue-setup <goal>`. Both single-run mode and Night
Queue use the same `waker` skill; do not create a separate skill.

Input forms:

- `@waker queue setup <goal>` — create a new plan from a plain-language goal.
- `@waker queue setup <plan-file>` — read an existing plan file (Architect mode
  converts a natural-language plan into `docs/night-queue.yaml`; an existing
  queue YAML is imported/prepared directly).
- `@waker queue setup` **zero-arg, no prompt/goal/plan** — **ALWAYS ASK BACK
  FIRST**: always ask back before doing anything; never silently pick, convert,
  prepare, or run any plan from the chatbox or disk.
  - If the chatbox has a plan/handoff or candidate file, restate the
    path/title/summary and ask one confirmation question, for example
    `Use this plan? (ok / other file / describe a new goal)`, then wait for the
    reply.
  - If no plan exists yet, run the guided Grill-Me to ask for the goal and the
    missing blocking information (at most 3 questions in one round).
  - Zero-arg never qualifies for the 0-question skip, even when a plan looks
    complete.

### When are 0 questions allowed?

Only when **both** conditions are true:

1. The user supplied an explicit prompt/goal/plan reference (never zero-arg)
   and the chosen plan is unambiguous.
2. The setup agent's review finds no unresolved doubt: goal/scope/verify are
   concrete, cost caps (`max_total_cost_usd`, `max_cost_usd`), window + phase
   budgets, and failure policy are clear or the user explicitly delegated them
   to safe defaults, with no remaining conflict.

If any item is missing or unclear, ask back before preparing; never guess from
old chat history. Never invent `scope` or `verify`.

### Handoff from the planning agent

The planning agent saves the plan to a tracked file and emits a handoff block
the user can copy without writing a prompt:

```markdown
<!-- waker:handoff -->
Plan: docs/night-plan.md
Next: @waker queue setup docs/night-plan.md
<!-- /waker:handoff -->
```

If the plan is already Waker queue YAML, use `Plan: docs/night-queue.yaml` and
`Next: @waker queue setup docs/night-queue.yaml`. The user can copy the `Next`
line (which includes the explicit plan file) to skip plan-selection questions,
or type zero-arg `@waker queue setup` and confirm the plan first.

### Architect mode and Grill-Me

- Phases are mandatory and explicit: **no auto-wrap**; each phase has at most 3
  tasks, phase budget 15–30 minutes, and every task has a real `scope` +
  `verify`, plus `depends_on`, `max_cost_usd`, and profile `overnight`.
- Ask follow-up questions (one round, at most 3 questions) if missing: total
  night cost cap + per-job cap; run window `HH:MM-HH:MM` (crossing midnight
  supported) + max phase minutes + profile; failure policy.
- Never promise exact cost before the run: if the provider does not report
  cost, record `unknown/0`.

## 2. Approval gate

Before arming, print the approval table: job id/title, phases/tasks, time
budget, max cost/job, total cost cap, window, failure policy, and lint status
(`ready` / `needs_input`).

Ask exactly one question:

```text
Run overnight? (ok / edit)
```

Only `ok`, `1`, or `yes` counts as approval; anything else is feedback to edit
the plan. Never arm or run while any job is `needs_input` or before explicit
approval. If the user edits the plan: edit the queue source → `waker queue
prepare` → print the approval table again → ask `Run overnight? (ok / edit)`
again.

## 3. CLI operations

### Import → prepare → arm → run

```bash
waker queue import --file docs/night-queue.yaml --repo .
waker queue prepare --repo .
waker queue list --repo .
waker queue arm --all --repo .
# or, only if the user explicitly agrees to skip needs_input jobs:
waker queue arm --ready-only --repo .
waker queue run --detach --repo . --window 23:00-07:00 --max-total-cost 3.0 --watch-window
waker queue status --repo .
waker queue watch --repo .
waker queue report --morning --repo .
```

- `queue arm --all`: arm all valid jobs; if any job is still `needs_input`, the
  queue is not considered ready to run.
- `queue arm --ready-only`: arm only `ready` jobs, skip `needs_input`/draft
  jobs, and list the skipped jobs clearly.
- `queue run --detach`: run the queue daemon in the background; `--window`
  limits the run window, `--max-total-cost` sets the whole-queue cost cap.

### One All-Nighter window

`--watch-window` opens **exactly one All-Nighter window for the whole queue/night**
(`Waker All-Nighter`, running `waker queue watch`) and keeps that single window
updating across every job and phase. Never open an extra window per job/phase;
if a window is already open for this repo, reuse it (marker dedupe in
`.waker/queue/watch.window`). On headless/non-Windows environments, skip the
window and print the fallback `waker queue watch` / `--mini` command.

On an interactive Windows desktop the window now opens **automatically** for
`waker start`, `waker queue run`, and `waker queue resume` (pass
`--no-watch-window`, set `WAKER_NO_UI=1`, or set `CI=1` to opt out; an explicit
`--watch-window` still forces it). The deck uses the same Cyber-Deck laser
beam animation as `waker watch`, active only while the queue is genuinely
running and the daemon is alive; completed/paused queues render a static frame.

Open the window manually with:

```bash
waker queue watch --repo . --window
```

### `@waker queue go`

`@waker queue go` only starts a queue that is **already prepared + armed**; it
never re-plans and never re-asks approval (approval already happened at
setup/arm):

- Queue is `running`: report that it is running; do not start a second daemon
  and do not open another window.
- Queue is `paused`/`stopped`/`failed` with armed jobs remaining: run
  `waker queue resume --detach --repo . --watch-window`.
- Queue is prepared + armed and not started yet: run
  `waker queue run --detach --repo . --watch-window`.
- No armed jobs or any `needs_input`: report the state and stop; **never
  auto-arm and never bypass the approval gate**.

### Pause / stop / resume / retry

```bash
waker queue pause --repo .       # finish the current job, then pause the queue
waker queue stop --repo .        # stop the current job and the queue daemon
waker queue resume --detach --repo . --watch-window
waker queue retry <id> --repo .  # retry a failed/timeout/interrupted job
```

- `pause`: wait for the current job to finish, then stop accepting new jobs.
- `stop`: emergency stop; kill the worker process tree.
- `resume`: continue a paused/stopped queue (or reattach a live job), without
  creating a new attempt for an already-failed job.
- `retry <id>`: create a new attempt (new run id, `attempt += 1`, reset
  `resume_count = 0`) for a `failed`/`timeout`/`interrupted` job.

## 4. Night execution rules

- **One job at a time, sequentially** in queue order; no parallel jobs.
- **One job = one contract = one run/session**.
- **Repo lock**: only one queue daemon holds the lock per repo; stale locks are
  checked on restart.
- **`depends_on`**: a job only runs after every dependency has completed
  successfully.
- **Default failure policy `stop_on_failure: true`**: a failed/timeout job stops
  the queue (terminal jobs are never auto-retried). Set `on_failure: continue`
  per job (or `--continue-on-failure`) to continue remaining independent jobs.
- **Interrupted auto-resume**: if a job was interrupted by crash/reboot (Waker
  PID died while the run was non-terminal), the queue auto-resumes with
  detached `waker start --resume <run_id> --detach`, at most **2 times**
  (`max_auto_resumes: 2`); past the limit or if resume fails, the queue becomes
  `paused` with reason `interrupted`. Never use foreground `waker resume` for
  auto-resume. Terminal failures (`BREAKER`, `TIMEOUT`, `SUSPECT_TEST`, ...) are
  not auto-resumed; retry them only with `queue retry <id>`.
- **Kick cap**: all timeout profiles (`small`, `medium`, `large`, `overnight`)
  default to **15 kicks**. Resume preserves the original cap and never
  accumulates kicks; only an explicit `--max-kicks N` raises it. `queue retry`
  starts a fresh attempt with a fresh 15-kick cap (no cross-attempt
  accumulation).
- **Frozen manifest**: an armed queue freezes `.waker/queue/manifest.yaml` +
  `spec_hash`; editing `queue.yaml` mid-night is not reloaded by the daemon. To
  change the plan: `stop` → edit → `prepare` → approve again → `arm`.

## 5. Logs, state, and reports

- `.waker/queue/state.json` — queue runtime source of truth (atomic write):
  status, queue_id, current job/attempt, per-job status, cost, resume_count.
- `.waker/queue/events.jsonl` — append-only audit events (one JSON per line:
  `job.started`, `job.finished`, `job.auto_resumed`, ...).
- `.waker/queue/report.md` — queue morning report generated by
  `waker queue report --morning`.
- `.waker/runs/<run_id>/run.json` — state of each Waker run belonging to a job.
- `.waker/runs/<run_id>/report.md` — acceptance report of each run.
- `.waker/runs/<run_id>/kick-*/prompt.txt` — prompts sent to the agent on each
  kick (useful for investigating why the agent failed or was woken again).

Read the real state from `waker queue status --repo .` and
`waker queue report --morning --repo .`; never guess state from chat memory.

## 6. Safety

- Never arm or run before approval; never merge or deploy; never edit tests to
  pass; never invent `scope`/`verify`.
- After updating the skill/CLI, remind the user to sync installed skills with
  `waker setup` or `waker install-skill --for opencode|claude|gemini|generic`,
  then restart the chat CLI.
