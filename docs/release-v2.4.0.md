# waker-ai v2.4.0 — Night Queue, All-Nighter UI, and English-first surface

**Release date:** 2026-12-20
**Baseline:** v2.3.2 (prepared locally, first published in this release)
**Status:** release built and validated.

## Highlights

### Night Queue

Waker can now supervise a whole night of work as a queue of jobs:

- Source plan in `docs/night-queue.yaml` (or imported via CLI); `prepare`
  generates and lints one frozen run contract per job; `arm` freezes the
  manifest and hashes; `run --detach` runs the queue daemon; `report --morning`
  summarizes the night.
- One job = one contract = one Waker run/session. Jobs run sequentially in queue
  order under a repo lock with `depends_on` ordering, night-window limits,
  per-job and total cost caps.
- Default failure policy is `stop_on_failure: true`; failed/timeout jobs are
  terminal and never auto-retried. `on_failure: continue` (or
  `--continue-on-failure`) opts into continuing independent jobs.
- Only `interrupted` jobs (crash/reboot while non-terminal) auto-resume, via
  detached `waker start --resume <run_id> --detach`, default at most 2 times
  (`max_auto_resumes: 2`).
- Night rules: mandatory explicit phases (no auto-wrap), max 3 tasks per phase,
  15–30m phase budget, max 12 tasks per default contract, real `scope` +
  `verify` on every task, ambiguous items stay `needs_input`.
- CLI: `waker queue import|add|prepare|list|arm|run|status|watch|report|stop|pause|resume|retry`.

### All-Nighter UI and one-window auto-open

- `waker queue watch --repo .` renders the read-only All-Nighter Cyber-Deck:
  queue header, night ladder, event feed, active run/phase/task telemetry, and
  the same laser-beam border animation as `waker watch` (active only while the
  queue is genuinely running and the daemon is alive).
- On an interactive Windows desktop the watch window now opens **automatically**
  for `waker start`, `waker queue run`, and `waker queue resume`. One
  All-Nighter window covers the whole queue/night and reuses the marker
  `.waker/queue/watch.window`; it never opens one per job or sub-phase.
- Opt out with `--no-watch-window`, `WAKER_NO_UI=1`, or `CI=1`; pass
  `--watch-window` to force. Headless/non-Windows skips the window and prints
  the `waker queue watch` / `--mini` fallback.
- Manual controls: `waker queue watch --window`, `--mini`, `--no-fx`, `--hold`.

### Chat-first control

- `@waker queue setup <goal>` builds a plan from a plain-language goal;
  `@waker queue setup <plan-file>` imports/converts an existing plan.
- `@waker queue setup` with no arguments **always asks back first**, showing any
  candidate plan/handoff and asking for confirmation, or running a guided
  3-question Grill-Me if none exists. Zero-arg never gets the 0-question skip.
- Grill-Me asks 0 questions only when the input is explicit (never zero-arg) and
  the setup agent's review finds no unresolved doubt.
- Approval gate: `Run overnight? (ok / edit)`; only `ok`, `1`, or `yes` counts.
  `@waker queue go` starts only an already prepared + armed queue after reading
  real state; it never re-arms or bypasses approval.

### Gemini / generic queue workers

Queue settings and jobs accept `agent_command`; the queue passes it as
`--agent <agent_command>` to the generic adapter:

```yaml
settings:
  adapter: generic
  agent_command: "gemini -p {prompt}"
```

Gemini runs as T2 (fresh process/context digest, no native session resume) and
its cost may be unmeasured (`0`/unknown).

### Kick caps and resume semantics

- All timeout profiles now default to **15 kicks**:
  `small=15`, `medium=15`, `large=15`, `overnight=15`.
- `waker run --resume` without `--max-kicks` preserves the run's existing cap;
  queue auto-resume also preserves it. Kicks never accumulate across resumes or
  jobs. Only an explicit `--max-kicks N` raises the cap.
- Queue `retry <id>` starts a fresh attempt with a fresh 15-kick cap.

### Legacy gate baseline

For legacy metric rules `SLOP003/004/005/008`, baseline keys ignore
message/line/number changes so old debt no longer becomes a false new blocker
after an unrelated edit. New files/symbols and non-metric/security rules still
match by message identity. Grade is diagnostic, not a success threshold: only
actionable findings with severity `error` block `DONE`.

### English-first product surface

README, the Night Queue runbook, packaged skill templates (OpenCode, Claude,
Gemini, generic), the `.opencode` mirror, queue report text, approval prompts,
and release docs are English. Vietnamese input parsing (planner constraints,
evidence phrases) remains supported as input compatibility.

### Included from v2.3.2

- Test-config integrity hashing (`pyproject.toml`, `pytest.ini`, `tox.ini`,
  `setup.cfg`, `**/conftest.py`, `**/sitecustomize.py`) with `--test-globs` and
  `--test-config-globs`.
- Daemon bearer-token auth for non-loopback binds (`--token` /
  `WAKER_DAEMON_TOKEN`).
- `--checkpoint auto|off|required`.
- `CONTRACT_TAMPER` diagnosis (exit code 8).

## Upgrade notes

- Run `waker setup` (or
  `waker install-skill --for opencode|claude|gemini|generic`) after upgrading
  to sync the English skill templates, then restart your chat CLI.
- If you explicitly set `max_kicks` in queue job configs or `--max-kicks` flags,
  those values still override the profile default (15).
- Existing queues prepared before this release should be re-prepared/re-armed
  because `agent_command` and report schema changes are included; run
  `waker queue stop`, then `prepare`, approve, and `arm`.
- On Windows desktop, `waker queue run` / `resume` / `start` will now open a
  UI window by default; add `--no-watch-window` or set `WAKER_NO_UI=1` in
  scripts/CI.

## Verification

- Full pytest suite: **571 passed, 2 skipped, 0 failed** (573 collected). Skips
  are the opt-in real-OpenCode E2E (`WAKER_LIVE_TEST=1`) and the symlink test
  when symlink creation is not permitted on the platform.
- `python -m build`: `waker_ai-2.4.0.tar.gz` + `waker_ai-2.4.0-py3-none-any.whl`.
- `twine check dist/waker_ai-2.4.0*`: both artifacts PASSED.
- Clean-venv wheel smoke test: `waker --version` returned `waker 2.4.0`,
  `waker queue --help` listed all queue commands, `waker queue watch --mini`
  exited 0 on an empty repo, and all four packaged skill templates were present.
- Self-dogfood verifier `scripts/dogfood_verify.py j1|j2|j3|j4`: OK.
