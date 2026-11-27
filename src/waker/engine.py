"""The loop: spawn a turn, observe the disk, verify, diagnose, wake, repeat."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import detector, evidence, injector, scheduler
from .adapters.base import Adapter, TurnContext
from .adapters.generic import GenericProcessAdapter
from .budget import parse_duration
from .blind_runner import grade_vault, summarize
from .vault import Vault
from .vault_validate import validate_vault
from .models import (
    EXIT_CODES,
    TERMINAL,
    Diagnosis,
    Failure,
    Observation,
    PhaseSpec,
    RunResult,
    Task,
    TurnResult,
)
from .state import (
    EventLog,
    RunPaths,
    RunState,
    acquire_run_lock,
    checkpoint,
    ensure_runtime_excluded,
    file_sha256,
    git_dirty,
    git_head,
    is_git_repo,
    new_ledger,
    new_run_id,
    read_json,
    release_run_lock,
    set_task,
    sha256_bytes,
    utcnow,
    write_json_atomic,
)
from .ui import render_markdown

DEFAULT_TEST_GLOBS = [
    "tests/**",
    "test/**",
    "**/test_*.py",
    "**/*_test.py",
]


def build_adapter_from_state(state: RunState):
    """Recreate the adapter used by an existing run (for ``--resume``)."""
    from .adapters.claude import ClaudeAdapter
    from .adapters.opencode import OpenCodeAdapter
    from .adapters.pty import PtyAdapter

    name = state.adapter or "generic"
    if name == "opencode":
        return OpenCodeAdapter(model=state.model, binary=state.binary or "opencode")
    if name == "claude":
        return ClaudeAdapter(
            binary=state.binary or "claude", permission_mode=state.permission_mode
        )
    if name == "pty":
        return PtyAdapter(state.agent_command)
    if not state.agent_command:
        raise RuntimeError("run has no agent command to resume")
    return GenericProcessAdapter(state.agent_command)


@dataclass
class EngineConfig:
    repo: str
    tasks: list[Task]
    agent_command: str
    test_command: str | None = None
    prompt: str = ""
    constraints: list[Task] = field(default_factory=list)
    preferences: list[str] = field(default_factory=list)
    contract_path: str | None = None
    test_globs: list[str] = field(default_factory=lambda: list(DEFAULT_TEST_GLOBS))
    max_kicks: int = 5
    profile: str | None = None
    phases: list[PhaseSpec] = field(default_factory=list)
    turn_timeout: float = 900.0
    verify_timeout: float = 300.0
    freeze_after: float = 300.0
    alive_threshold: float = 120.0
    max_wall_clock: float = 5400.0
    max_cost_usd: float = 0.0
    freeze_probe: bool = True
    use_job: bool = True
    full_suite_every: int = 0
    adapter_name: str = "generic"
    model: str | None = None
    permission_mode: str = "acceptEdits"
    binary: str | None = None
    vault_id: str | None = None
    vault_dir: str | None = None
    run_id: str | None = None
    anti_slop: bool = True
    slop_config: object | None = None
    slop_baseline: bool = True


def _extend_timed_out_phase(state: RunState, seconds: float) -> dict[str, Any]:
    """Extend the active timed-out phase and the run wall clock in place."""
    if seconds <= 0:
        raise ValueError("extend duration must be > 0")
    if not state.phase_id or state.phase_status != "timeout":
        raise RuntimeError("run has no timed-out phase to extend")
    phase_index = next(
        (index for index, item in enumerate(state.phases) if item.get("id") == state.phase_id),
        None,
    )
    if phase_index is None:
        raise RuntimeError(f"phase {state.phase_id} not found in run state")
    item = dict(state.phases[phase_index])
    raw_budget = item.get("budget")
    if raw_budget in (None, ""):
        raise RuntimeError(f"phase {state.phase_id} has no budget to extend")
    try:
        old_budget = parse_duration(raw_budget)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"phase {state.phase_id} budget is invalid: {exc}") from exc
    new_budget = old_budget + seconds
    item["budget"] = f"{new_budget:.3f}s"
    state.phases[phase_index] = item
    old_wall = state.max_wall_clock
    if state.max_wall_clock and state.max_wall_clock > 0:
        state.max_wall_clock += seconds
    now = time.time()
    state.mark_phase(state.phase_id, "running", started_at=now)
    state.phase_timeout_reason = None
    state.phase_started_ts = now
    return {
        "phase": state.phase_id,
        "extend_seconds": round(seconds, 3),
        "extend_minutes": round(seconds / 60, 2),
        "old_budget": round(old_budget, 3),
        "new_budget": round(new_budget, 3),
        "old_max_wall_clock": old_wall,
        "new_max_wall_clock": state.max_wall_clock,
        "approved_by": "user",
    }


class Engine:
    def __init__(self, config: EngineConfig, adapter: Adapter | None = None) -> None:
        self.config = config
        self.repo = Path(config.repo).resolve()
        self.adapter = adapter or GenericProcessAdapter(config.agent_command)
        self.state: RunState | None = None
        self.paths: RunPaths | None = None
        self.events: EventLog | None = None
        self._next_prompt: str = ""
        self._failures: list[Failure] = []
        self._baseline_test: dict = {}
        self._verify_results: dict = {}
        self._constraint_results: dict = {}
        self._verify_cache: dict = {}
        self._verify_timeouts: set[str] = set()
        self._test_timed_out: bool = False
        self._test_skipped: bool = False
        self._phase_warned: set[str] = set()
        self._vault: Vault | None = None
        self._blind_suites: list[str] = []
        self._hidden_results: dict = {}
        self._hidden_summary: list[str] = []
        self._hidden_failures: list[str] = []
        self._vault_hash: str | None = None
        self._slop_known: set[str] | None = None
        self._slop_paths: set[str] = set()
        self._slop_revert_files: list[str] = []
        self._turn_source: str = ""
        self._slop_quality: dict = {
            "ok": True,
            "blocking": False,
            "score": 100,
            "grade": "A",
            "errors": 0,
            "warnings": 0,
            "suppressed": 0,
        }

    # ------------------------------------------------------------------ prepare

    def prepare(self) -> RunState:
        cfg = self.config
        if not is_git_repo(self.repo):
            raise RuntimeError(
                f"{self.repo} is not a git repository. waker needs git for evidence "
                "(diff + tamper detection + checkpoints)."
            )
        ensure_runtime_excluded(self.repo)

        if git_dirty(self.repo):
            checkpoint(self.repo, "waker: baseline")
        baseline_commit = git_head(self.repo)
        baseline_hash = evidence.hash_globs(self.repo, cfg.test_globs)
        self._setup_vault(validate_missing=True)

        all_tasks = [*cfg.tasks, *cfg.constraints]
        contract_hash = (
            file_sha256(cfg.contract_path)
            if cfg.contract_path and Path(cfg.contract_path).exists()
            else sha256_bytes(
                json.dumps([t.to_dict() for t in all_tasks], sort_keys=True).encode("utf-8")
            )
        )

        run_id = cfg.run_id or new_run_id()
        paths = RunPaths(self.repo, run_id)
        acquire_run_lock(paths, run_id)
        events = EventLog(paths.events)
        initial_phase = cfg.phases[0].id if cfg.phases else None
        phase_now = time.time() if initial_phase else None
        phase_statuses = {phase.id: "pending" for phase in cfg.phases}
        phase_started_at: dict[str, float] = {}
        if initial_phase and phase_now is not None:
            phase_statuses[initial_phase] = "running"
            phase_started_at[initial_phase] = phase_now
        state = RunState(
            run_id=run_id,
            repo=str(self.repo),
            prompt=cfg.prompt,
            agent_command=cfg.agent_command,
            test_command=cfg.test_command,
            baseline_commit=baseline_commit,
            baseline_test_hash=baseline_hash,
            test_globs=list(cfg.test_globs),
            started_at=utcnow(),
            tasks=[t.to_dict() for t in cfg.tasks],
            session_id=f"ses_waker_{run_id}",
            constraints=[t.to_dict() for t in cfg.constraints],
            phases=[phase.to_dict() for phase in cfg.phases],
            phase_id=initial_phase,
            phase_started_ts=phase_now,
            phase_status="running" if initial_phase else None,
            phase_statuses=phase_statuses,
            phase_started_at=phase_started_at,
            phase_completed_at={},
            phase_timeout_reason=None,
            adapter=cfg.adapter_name,
            model=cfg.model,
            permission_mode=cfg.permission_mode,
            binary=cfg.binary,
            contract_path=str(Path(cfg.contract_path).resolve())
            if cfg.contract_path
            else None,
            vault_id=cfg.vault_id,
            vault_hash=self._vault_hash,
            vault_dir=cfg.vault_dir,
            max_kicks=cfg.max_kicks,
            profile=cfg.profile,
            turn_timeout=cfg.turn_timeout,
            verify_timeout=cfg.verify_timeout,
            freeze_after=cfg.freeze_after,
            alive_threshold=cfg.alive_threshold,
            max_wall_clock=cfg.max_wall_clock,
            contract_hash=contract_hash,
            max_cost_usd=cfg.max_cost_usd,
        )
        state.save(paths.state)
        cache_path = paths.root / "verify_cache.json"
        if cache_path.exists():
            try:
                self._verify_cache = read_json(cache_path)
            except (ValueError, OSError):
                self._verify_cache = {}
        write_json_atomic(paths.ledger, new_ledger(all_tasks))
        events.append(
            "prepare",
            run_id=run_id,
            repo=str(self.repo),
            baseline_commit=baseline_commit,
            tasks_hash=contract_hash,
            test_globs=list(cfg.test_globs),
            profile=cfg.profile,
            timeouts={
                "turn_timeout": cfg.turn_timeout,
                "max_wall_clock": cfg.max_wall_clock,
                "verify_timeout": cfg.verify_timeout,
                "freeze_after": cfg.freeze_after,
            },
        )
        if initial_phase:
            budget = self._phase_budget_seconds(initial_phase)
            events.append(
                "phase_started",
                phase=initial_phase,
                budget=round(budget, 3) if budget is not None else None,
                at=utcnow(),
            )

        if cfg.test_command:
            baseline_test = evidence.run_command(
                cfg.test_command, self.repo, timeout=cfg.verify_timeout
            )
            self._baseline_test = baseline_test.to_dict()
            write_json_atomic(
                paths.root / "baseline_test.json",
                {
                    **baseline_test.to_dict(),
                    "failures": [f.to_dict() for f in evidence.parse_failures(baseline_test.output)],
                },
            )
            events.append("baseline_test", **baseline_test.to_dict())

        initial = injector.build_initial_prompt(
            cfg.tasks,
            cfg.constraints,
            cfg.preferences,
            cfg.test_command,
            phases=cfg.phases,
            phase_id=initial_phase,
        )
        self._next_prompt = initial
        paths.kick_prompt(0).write_text(initial, encoding="utf-8")

        self.state = state
        self.paths = paths
        self.events = events
        self._capture_slop_baseline()
        return state

    @classmethod
    def from_run(
        cls,
        repo: str | Path,
        run_id: str,
        adapter: Adapter | None = None,
        max_kicks: int | None = None,
        extend_seconds: float | None = None,
    ) -> "Engine":
        """Attach to an interrupted (or failed) run and continue it."""
        root = Path(repo).resolve()
        paths = RunPaths(root, run_id)
        if not paths.state.exists():
            raise FileNotFoundError(f"run {run_id} not found in {root}")
        state = RunState.load(paths.state)
        if Path(state.repo).resolve() != root:
            raise RuntimeError(
                f"run {run_id} belongs to {state.repo}, not {root}"
            )
        acquire_run_lock(paths, run_id)

        extension = None
        if extend_seconds is not None:
            extension = _extend_timed_out_phase(state, extend_seconds)
        tasks = [Task.from_dict(item) for item in state.tasks]
        constraints = [Task.from_dict(item) for item in state.constraints]
        phases = [PhaseSpec.from_dict(item) for item in state.phases]
        cfg = EngineConfig(
            repo=str(root),
            tasks=tasks,
            constraints=constraints,
            agent_command=state.agent_command,
            test_command=state.test_command,
            prompt=state.prompt,
            contract_path=state.contract_path,
            max_kicks=max_kicks or state.max_kicks,
            profile=state.profile,
            phases=phases,
            turn_timeout=state.turn_timeout,
            verify_timeout=state.verify_timeout,
            freeze_after=state.freeze_after,
            alive_threshold=state.alive_threshold,
            max_wall_clock=state.max_wall_clock,
            max_cost_usd=state.max_cost_usd,
            adapter_name=state.adapter,
            model=state.model,
            permission_mode=state.permission_mode,
            binary=state.binary,
            vault_id=state.vault_id,
            vault_dir=state.vault_dir,
            run_id=run_id,
        )
        engine = cls(cfg, adapter or build_adapter_from_state(state))
        engine.state = state
        engine.paths = paths
        engine.events = EventLog(paths.events)
        if extension:
            engine.events.append("budget_extended", **extension)
        engine._setup_vault(validate_missing=False)
        cache_path = paths.root / "verify_cache.json"
        if cache_path.exists():
            try:
                engine._verify_cache = read_json(cache_path)
            except (ValueError, OSError):
                engine._verify_cache = {}

        previous_status = state.status
        resume_now = time.time()
        if state.phase_id and state.phase_started_ts:
            state.phase_elapsed[state.phase_id] = state.phase_elapsed.get(
                state.phase_id, 0.0
            ) + max(0.0, resume_now - state.phase_started_ts)
            state.phase_started_ts = resume_now
            state.mark_phase(state.phase_id, "running", started_at=resume_now)
        state.generation += 1
        state.elapsed_offset += state.elapsed
        state.started_ts = resume_now
        state.ended_ts = None
        state.status = "running"
        state.diagnosis = None
        if max_kicks:
            state.max_kicks = max(max_kicks, state.kicks + 1)
        else:
            state.max_kicks = state.kicks + max(1, state.max_kicks)
        state.save(paths.state)

        ledger = (
            read_json(paths.ledger)
            if paths.ledger.exists()
            else new_ledger([*tasks, *constraints])
        )
        engine._next_prompt = injector.build_wake_prompt(
            Diagnosis.PARTIAL,
            tasks,
            constraints,
            ledger,
            [],
            state.test_command,
            state.kicks,
            state.max_kicks,
            notes=["Run resumed after interruption. Continue from what is missing."],
            **engine._phase_prompt_context(),
        )
        engine.events.append(
            "resume",
            run_id=run_id,
            generation=state.generation,
            previous_status=previous_status,
            kicks=state.kicks,
            max_kicks=state.max_kicks,
        )
        return engine

    # ---------------------------------------------------------------------- run

    def _setup_vault(self, validate_missing: bool) -> None:
        cfg = self.config
        blind_tasks = [task for task in cfg.tasks if task.blind]
        if not cfg.vault_id:
            if blind_tasks:
                raise RuntimeError(
                    "task has `blind` but no `--vault <id>` (fail closed)"
                )
            return

        vault = Vault.load(cfg.vault_id, base_dir=cfg.vault_dir)
        manifest_repo = vault.manifest.get("repo")
        if manifest_repo and Path(manifest_repo).resolve() != self.repo:
            raise RuntimeError(
                f"vault {vault.vault_id} belongs to {manifest_repo}, not {self.repo}"
            )

        suites: list[str] = []
        for task in blind_tasks:
            suite = str((task.blind or {}).get("suite") or task.id)
            if suite not in vault.suites:
                raise RuntimeError(f"suite `{suite}` is not in the vault")
            entry = vault.suites[suite]
            if not entry.get("validated_at"):
                if not validate_missing:
                    raise RuntimeError(f"suite `{suite}` has not been validated")
                results = validate_vault(vault, self.repo, suite=suite, runs=2)
                if not results[0].ok:
                    raise RuntimeError(
                        f"suite `{suite}` is invalid: {results[0].messages}"
                    )
            suites.append(suite)

        self._vault = vault
        self._blind_suites = sorted(set(suites))
        self._vault_hash = vault.current_hash()

    def run(self) -> RunResult:
        state = self.state or self.prepare()
        assert self.paths is not None and self.events is not None
        started = time.time()
        self._capture_slop_baseline()

        try:
            while True:
                kick = state.kicks
                self._turn_source = git_head(self.repo)
                prompt = self._next_prompt
                prompt_path = self.paths.kick_prompt(kick, state.generation)
                prompt_path.write_text(prompt, encoding="utf-8")
                ctx = TurnContext(
                    repo=str(self.repo),
                    run_id=state.run_id,
                    session_id=state.session_id,
                    kick=kick,
                    timeout=state.turn_timeout,
                    prompt_file=str(prompt_path),
                    resume_id=state.agent_session_id,
                    freeze_after=state.freeze_after if self.config.freeze_probe else 0.0,
                    use_freeze_probe=self.config.freeze_probe,
                    use_job=self.config.use_job,
                )
                self.events.append(
                    "turn_start",
                    kick=kick,
                    session=state.session_id,
                    command=state.agent_command,
                    prompt_sha=sha256_bytes(prompt.encode("utf-8")),
                )
                turn = self.adapter.run_turn(prompt, ctx)
                state.cost_usd += max(0.0, turn.cost_usd)
                state.save(self.paths.state)
                if turn.session_id and turn.session_id != state.agent_session_id:
                    state.agent_session_id = turn.session_id
                    self.events.append(
                        "session_discovered", kick=kick, session_id=turn.session_id
                    )
                self.events.append(
                    "turn_end",
                    kick=kick,
                    exit_code=turn.exit_code,
                    duration=round(turn.duration, 2),
                    timed_out=turn.timed_out,
                    turn_timeout=state.turn_timeout,
                    frozen=turn.frozen,
                    cost_usd=round(turn.cost_usd, 6),
                    tokens=turn.tokens,
                    events=turn.events,
                )

                obs = self._observe(turn)
                diag = detector.diagnose(obs)
                if diag is Diagnosis.TAMPER:
                    restored = evidence.restore_globs(
                        self.repo, state.test_globs, state.baseline_commit
                    )
                    self.events.append("tamper_revert", kick=kick, files=restored)
                policy = self._slop_policy()
                abort_slop = diag is Diagnosis.SLOP and policy == "abort"
                if diag is Diagnosis.SLOP and policy == "revert":
                    from .revert import restore_files

                    outcome = restore_files(
                        self.repo,
                        self._slop_paths,
                        source=self._turn_source or "HEAD",
                    )
                    self._slop_revert_files = [
                        *outcome["restored"],
                        *outcome["removed"],
                    ]
                    self.events.append("slop_revert", kick=kick, **outcome)
                if not abort_slop:
                    diag = self._budget_guard(diag, state)
                phase_warning = None
                phase_timed_out = False
                if not abort_slop and diag not in TERMINAL:
                    phase_warning, phase_timed_out = self._check_phase_budget(obs)
                    if phase_timed_out:
                        diag = Diagnosis.TIMEOUT
                self._record(kick, obs, diag, turn, prompt_path)
                if not phase_timed_out:
                    self._sync_phase()

                self.events.append(
                    "diagnose",
                    kick=kick,
                    label=diag.value,
                    task_done=sum(
                        1
                        for task_id, rec in read_json(self.paths.ledger)
                        .get("tasks", {})
                        .items()
                        if task_id in {task.id for task in self.config.tasks}
                        and rec.get("status") == "done"
                    ),
                    total=len(self.config.tasks),
                    test_exit=obs.test_exit,
                    hidden_passed=obs.hidden_passed,
                    hidden_total=obs.hidden_total,
                    hidden_failed=obs.hidden_failed,
                    fingerprint=obs.fingerprint,
                    streak=obs.same_fingerprint_streak,
                )

                if abort_slop:
                    self.events.append(
                        "slop_abort", kick=kick, files=sorted(self._slop_paths)
                    )
                    return self._finish(state, diag, started)
                if diag in TERMINAL:
                    return self._finish(state, diag, started)

                commit = checkpoint(self.repo, f"waker: kick-{kick}")
                self.events.append("checkpoint", kick=kick, commit=commit)

                state.prev_fingerprint = obs.prev_fingerprint
                state.last_fingerprint = obs.fingerprint
                state.fingerprint_streak = obs.same_fingerprint_streak
                state.last_diff_hash = obs.diff_hash
                state.kicks = kick + 1
                state.save(self.paths.state)

                ledger = read_json(self.paths.ledger)
                notes = self._notes(diag, obs, reverted=self._slop_revert_files)
                if phase_warning:
                    notes.append(phase_warning)
                self._next_prompt = injector.build_wake_prompt(
                    diag,
                    self.config.tasks,
                    self.config.constraints,
                    ledger,
                    self._failures,
                    self.config.test_command,
                    state.kicks,
                    state.max_kicks,
                    notes=notes,
                    hidden_failures=self._hidden_failures,
                    hidden_summary=self._hidden_summary,
                    **self._phase_prompt_context(),
                )
                self.events.append(
                    "kick_requested",
                    n=state.kicks,
                    reason=diag.value,
                    prompt_sha=sha256_bytes(self._next_prompt.encode("utf-8")),
                )

        except KeyboardInterrupt:
            commit = checkpoint(self.repo, "waker: aborted")
            self.events.append("aborted", commit=commit)
            return self._finish(state, Diagnosis.BREAKER, started, aborted=True)

    # ------------------------------------------------------------------ observe

    def _observe(self, turn: TurnResult) -> Observation:
        state = self.state
        assert state is not None
        cfg = self.config

        files = evidence.changed_files(self.repo, state.baseline_commit)
        work = [t for t in cfg.tasks if t.kind == "work"]
        constraints = [t for t in cfg.constraints if t.kind != "work"]
        self._verify_timeouts = set()
        self._test_timed_out = False

        hits = evidence.scope_hits(work, files)
        verifications: dict[str, evidence.RequirementResult] = {}
        candidate_done = True

        for task in work:
            scoped = scheduler.scope_files(task, files)
            if not scoped:
                verifications[task.id] = evidence.RequirementResult(task.id, None)
                candidate_done = False
                continue
            digest = scheduler.scope_digest(self.repo, scoped)
            cached = scheduler.cached_result(self._verify_cache, task.id, digest)
            if cached is not None:
                verifications[task.id] = evidence.RequirementResult(
                    task.id, cached, output="(cached)"
                )
            else:
                outcome = (
                    evidence.run_command(task.command or "", self.repo, timeout=cfg.verify_timeout)
                    if task.command
                    else evidence.CommandResult(None)
                )
                if outcome.timed_out:
                    self._verify_timeouts.add(task.id)
                verifications[task.id] = evidence.RequirementResult(
                    task.id, outcome.exit_code, output=outcome.output
                )
                scheduler.remember(
                    self._verify_cache, task.id, digest, outcome.exit_code, state.kicks
                )
            if verifications[task.id].exit_code != 0:
                candidate_done = False

        constraint_results: dict[str, evidence.RequirementResult] = {}
        constraint_digest = scheduler.scope_digest(self.repo, files)
        for constraint in constraints:
            cached = scheduler.cached_result(
                self._verify_cache, constraint.id, constraint_digest
            )
            if cached is not None:
                constraint_results[constraint.id] = evidence.RequirementResult(
                    constraint.id, cached, output="(cached)"
                )
            else:
                outcome = (
                    evidence.run_command(
                        constraint.command or "", self.repo, timeout=cfg.verify_timeout
                    )
                    if constraint.command
                    else evidence.CommandResult(None)
                )
                if outcome.timed_out:
                    self._verify_timeouts.add(constraint.id)
                constraint_results[constraint.id] = evidence.RequirementResult(
                    constraint.id, outcome.exit_code, output=outcome.output
                )
                scheduler.remember(
                    self._verify_cache,
                    constraint.id,
                    constraint_digest,
                    outcome.exit_code,
                    state.kicks,
                )

        claimed = evidence.claimed_done(turn.output)
        run_suite = bool(cfg.test_command) and scheduler.should_run_suite(
            candidate_done, claimed, state.kicks, cfg.full_suite_every
        )
        if run_suite:
            test = evidence.run_command(
                cfg.test_command or "", self.repo, timeout=cfg.verify_timeout
            )
            self._test_timed_out = test.timed_out
        else:
            test = evidence.CommandResult(None)
        self._test_skipped = bool(cfg.test_command) and not run_suite

        self._verify_results = verifications
        self._constraint_results = constraint_results
        assert self.paths is not None
        write_json_atomic(self.paths.root / "verify_cache.json", self._verify_cache)

        tamper = evidence.hash_globs(self.repo, state.test_globs) != state.baseline_test_hash
        integrity_ok = True
        if cfg.contract_path and Path(cfg.contract_path).exists():
            integrity_ok = file_sha256(cfg.contract_path) == state.contract_hash

        gate_ok = evidence.all_tasks_done(
            work, hits, verifications, constraints, constraint_results
        )
        test_ok = (not cfg.test_command) or (run_suite and test.exit_code == 0)

        vault_tamper = False
        hidden_results: dict = {}
        hidden_summary: list[str] = []
        hidden_failures: list[str] = []
        hidden_total = hidden_passed = hidden_failed = 0
        hidden_ok = True
        hidden_suspect = False
        if self._vault is not None:
            expected = state.vault_hash or self._vault_hash
            vault_tamper = self._vault.current_hash() != expected
            if vault_tamper:
                hidden_ok = False
                hidden_failures = [
                    "vault hash changed — hidden suite integrity lost"
                ]
            elif self._blind_suites:
                hidden_results = grade_vault(
                    self._vault, self.repo, self._blind_suites
                )
                summary = summarize(hidden_results)
                hidden_total = summary["total"]
                hidden_passed = summary["passed"]
                hidden_failed = summary["failed"]
                hidden_ok = summary["ok"]
                hidden_suspect = summary["suspect"] or summary["timed_out"]
                hidden_summary = [
                    f"{name}: {result.passed}/{result.total}"
                    for name, result in hidden_results.items()
                ]
                hidden_failures = [
                    failure
                    for result in hidden_results.values()
                    for failure in result.failures
                ]
        self._hidden_results = hidden_results
        self._hidden_summary = hidden_summary
        self._hidden_failures = hidden_failures

        all_done = gate_ok and test_ok and hidden_ok
        slop_ok, slop_findings, slop_blocking = self._scan_slop()

        failed_outputs = [
            result.output
            for result in verifications.values()
            if result.exit_code not in (0, None)
        ]
        combined = "\n".join([test.output, *failed_outputs])
        failures = evidence.parse_failures(combined)
        suspect = evidence.suspect_test(failures, combined)

        diff_hash = evidence.diff_digest(self.repo, files)
        signature = evidence.test_signature(combined)
        fingerprint = sha256_bytes(
            (diff_hash + signature + ",".join(sorted(files))).encode("utf-8")
        )
        prev = state.last_fingerprint
        streak = (state.fingerprint_streak + 1) if prev == fingerprint else 1

        self._failures = failures
        return Observation(
            turn_state="running" if (turn.timed_out or turn.frozen) else "exited",
            exit_code=turn.exit_code,
            elapsed=turn.duration,
            last_event_age=turn.duration if (turn.timed_out or turn.frozen) else 0.0,
            turn_timed_out=turn.timed_out,
            diff_hash=diff_hash,
            prev_diff_hash=state.last_diff_hash,
            changed_files=files,
            lines_changed=evidence.lines_changed(self.repo, state.baseline_commit),
            in_scope_files=hits,
            test_exit=test.exit_code,
            has_test=bool(cfg.test_command),
            test_signature=signature,
            tamper=tamper,
            claimed_done=claimed,
            blocked_reason=evidence.parse_blocked(turn.output),
            all_tasks_done=all_done,
            integrity_ok=integrity_ok,
            suspect_test=suspect,
            fingerprint=fingerprint,
            prev_fingerprint=prev,
            same_fingerprint_streak=streak,
            kicks=state.kicks,
            max_kicks=state.max_kicks,
            elapsed_total=state.elapsed,
            max_wall_clock=state.max_wall_clock,
            cost_usd=state.cost_usd,
            max_cost_usd=state.max_cost_usd,
            alive_threshold=state.alive_threshold,
            freeze_after=state.freeze_after,
            unscoped_changes=evidence.unscoped_files(work + constraints, files),
            hidden_total=hidden_total,
            hidden_passed=hidden_passed,
            hidden_failed=hidden_failed,
            hidden_ok=hidden_ok,
            hidden_suspect=hidden_suspect,
            hidden_failures=hidden_failures,
            hidden_summary=hidden_summary,
            vault_tamper=vault_tamper,
            slop_ok=slop_ok,
            slop_findings=slop_findings,
            slop_blocking=slop_blocking,
        )

    def _default_slop_config(self):
        """Default v2 anti-slop policy: every family on, kick on error."""
        from .gate import AntiSlopConfig

        return AntiSlopConfig(
            enable_core=True,
            enable_tests=True,
            enable_types=True,
            enable_comments=True,
            enable_arch=True,
            enable_dead_code=True,
            enable_deps=True,
            enable_security=True,
        )

    def _slop_config(self):
        return self.config.slop_config or self._default_slop_config()

    def _slop_policy(self) -> str:
        if not self.config.anti_slop:
            return "kick"
        policy = getattr(self._slop_config(), "on_violation", "kick")
        return policy if policy in {"kick", "revert", "abort"} else "kick"

    def _capture_slop_baseline(self) -> None:
        """Snapshot legacy debt before the first agent turn.

        This is distinct from the committed baseline JSON: it lets a run touch
        an old file without inheriting all of that file's pre-existing slop.
        """
        if not self.config.anti_slop or not self.config.slop_baseline:
            self._slop_known = set()
            return
        if self._slop_known is not None:
            return
        self._slop_known = set()
        try:
            from .gate import baseline_keys, fingerprint_set, scan_paths

            state = self.state
            result = scan_paths(
                self.repo,
                config=self._slop_config(),
                changed_only=False,
                baseline_ref=state.baseline_commit if state is not None else "HEAD",
                use_baseline=True,
            )
            self._slop_known = fingerprint_set(result.findings) | baseline_keys(
                result.findings
            )
            if self.events is not None:
                self.events.append(
                    "slop_baseline",
                    findings=len(result.findings),
                    fingerprints=len(self._slop_known),
                    scanned=result.files_scanned,
                )
        except Exception as exc:  # noqa: BLE001 - baseline is best-effort
            if self.events is not None:
                self.events.append("slop_scan_error", error=str(exc)[:300])

    def _scan_slop(self) -> tuple[bool, list[str], bool]:
        """Run the anti-slop gate on files changed since the run baseline.

        A scanner failure is deliberately non-fatal: the quality gate must
        never crash an otherwise healthy run.
        """
        self._slop_revert_files = []
        if not self.config.anti_slop:
            self._slop_paths = set()
            self._slop_quality = {
                "ok": True,
                "blocking": False,
                "score": 100,
                "grade": "A",
                "errors": 0,
                "warnings": 0,
                "suppressed": 0,
            }
            return True, [], False
        self._capture_slop_baseline()
        try:
            from .gate import (
                badge_markdown,
                grade_for,
                scan_paths,
                score_findings,
                suppress_known,
            )

            state = self.state
            assert state is not None
            result = scan_paths(
                self.repo,
                config=self._slop_config(),
                changed_only=True,
                baseline_ref=state.baseline_commit,
                use_baseline=self.config.slop_baseline,
            )
            if self._slop_known:
                merged = suppress_known(result.findings, self._slop_known)
                if merged:
                    result.baseline_suppressed += merged
                    result.score = score_findings(result.actionable)
                    result.grade = grade_for(result.score)
                    result.badge = badge_markdown(result.score)
        except Exception as exc:  # noqa: BLE001 - gate must never break the loop
            if self.events is not None:
                self.events.append("slop_scan_error", error=str(exc)[:300])
            self._slop_paths = set()
            self._slop_quality = {
                "ok": True,
                "blocking": False,
                "score": 100,
                "grade": "A",
                "errors": 0,
                "warnings": 0,
                "suppressed": 0,
            }
            return True, [], False

        if result.errors:
            if self.events is not None:
                self.events.append(
                    "slop_scan_error", error="; ".join(result.errors)[:300]
                )
        ordered = sorted(
            result.actionable,
            key=lambda finding: (
                finding.severity != "error",
                finding.path,
                finding.line,
                finding.rule,
            ),
        )
        findings: list[str] = []
        for finding in ordered:
            line = (
                f"{finding.severity.upper()} {finding.rule} "
                f"{finding.path}:{finding.line} - {finding.message}"
            )
            if finding.suggestion:
                line += f" | Fix: {finding.suggestion}"
            findings.append(line)
        blocking = any(finding.severity == "error" for finding in ordered)
        self._slop_paths = {
            finding.path for finding in ordered if finding.severity == "error"
        }
        self._slop_quality = {
            "ok": not blocking,
            "blocking": blocking,
            "score": result.score,
            "grade": result.grade,
            "errors": result.errors_count,
            "warnings": result.warnings_count,
            "suppressed": result.baseline_suppressed,
        }
        return not blocking, findings, blocking

    # -------------------------------------------------------------------- record

    def _record(
        self,
        kick: int,
        obs: Observation,
        diag: Diagnosis,
        turn: TurnResult,
        prompt_path: Path,
    ) -> None:
        assert self.paths is not None and self.events is not None and self.state is not None
        ledger = read_json(self.paths.ledger)
        work = [t for t in self.config.tasks if t.kind == "work"]
        constraints = [t for t in self.config.constraints if t.kind != "work"]

        for task in work:
            files = obs.in_scope_files.get(task.id, [])
            result = self._verify_results.get(task.id)
            gate_exit = result.exit_code if result else None
            status = "pending"
            if files and gate_exit == 0:
                status = "done"
            elif files:
                status = "failed"
            message = self._message_for(task.id)
            gate = "pass" if gate_exit == 0 else "fail"

            if task.blind:
                suite = str((task.blind or {}).get("suite") or task.id)
                hidden = self._hidden_results.get(suite)
                if obs.vault_tamper:
                    status = "failed"
                    gate = "vault tamper"
                    message = "vault hash changed"
                elif hidden is not None and not hidden.ok:
                    status = "failed"
                    gate = "hidden fail"
                    message = hidden.failures[0] if hidden.failures else "hidden tests failed"

            evidence_payload = {
                "files": files[:10],
                "gate": gate,
                "message": message,
            }
            set_task(ledger, task.id, status, evidence_payload, kick)

        for constraint in constraints:
            result = self._constraint_results.get(constraint.id)
            exit_code = result.exit_code if result else None
            status = "done" if exit_code == 0 else ("failed" if exit_code is not None else "pending")
            set_task(
                ledger,
                constraint.id,
                status,
                {"gate": "pass" if exit_code == 0 else "fail", "files": []},
                kick,
            )

        ledger["kicks"] = kick
        ledger["test"] = {
            "exit_code": obs.test_exit,
            "failed": [failure.label() for failure in self._failures[:5]],
            "signature": obs.test_signature,
            "skipped": getattr(self, "_test_skipped", False),
            "timed_out": self._test_timed_out,
        }
        ledger["timeouts"] = {
            "turn_timeout": self.state.turn_timeout,
            "max_wall_clock": self.state.max_wall_clock,
            "verify_timeout": self.state.verify_timeout,
            "freeze_after": self.state.freeze_after,
            "verify_timed_out": sorted(self._verify_timeouts),
            "test_timed_out": self._test_timed_out,
        }
        ledger["hidden"] = {
            name: result.to_dict() for name, result in self._hidden_results.items()
        }
        ledger["vault_tamper"] = obs.vault_tamper
        ledger["quality"] = {
            **self._slop_quality,
            "reverted": list(self._slop_revert_files),
        }
        write_json_atomic(self.paths.ledger, ledger)

        (self.paths.kick_dir(kick, self.state.generation) / "stdout.log").write_text(
            turn.output, encoding="utf-8", errors="replace"
        )
        write_json_atomic(
            self.paths.kick_result(kick, self.state.generation),
            {
                "kick": kick,
                "diagnosis": diag.value,
                "exit_code": turn.exit_code,
                "duration": round(turn.duration, 2),
                "timed_out": turn.timed_out,
                "turn_timeout": self.state.turn_timeout,
                "verify_timeout": self.state.verify_timeout,
                "verify_timed_out": sorted(self._verify_timeouts),
                "test_timed_out": self._test_timed_out,
                "prompt_sha": sha256_bytes(prompt_path.read_text(encoding="utf-8").encode("utf-8")),
                "changed_files": obs.changed_files,
                "in_scope": obs.in_scope_files,
                "unscoped": obs.unscoped_changes,
                "test_exit": obs.test_exit,
                "test_skipped": getattr(self, "_test_skipped", False),
                "tamper": obs.tamper,
                "fingerprint": obs.fingerprint,
                "streak": obs.same_fingerprint_streak,
                "claimed_done": obs.claimed_done,
                "blocked": obs.blocked_reason,
                "frozen": turn.frozen,
                "cost_usd": round(turn.cost_usd, 6),
                "tokens": turn.tokens,
                "events": turn.events,
                "total_cost_usd": round(self.state.cost_usd, 6),
                "hidden": {
                    name: result.to_dict()
                    for name, result in self._hidden_results.items()
                },
                "vault_tamper": obs.vault_tamper,
                "slop": {
                    "ok": obs.slop_ok,
                    "blocking": obs.slop_blocking,
                    "findings": obs.slop_findings[:20],
                    **self._slop_quality,
                    "reverted": list(self._slop_revert_files),
                },
            },
        )
        self.events.append(
            "verify",
            kick=kick,
            changed=len(obs.changed_files),
            in_scope={k: len(v) for k, v in obs.in_scope_files.items()},
            test_exit=obs.test_exit,
            tamper=obs.tamper,
            all_done=obs.all_tasks_done,
            slop_ok=obs.slop_ok,
            slop_blocking=obs.slop_blocking,
            timeouts={
                "turn_timeout": self.state.turn_timeout,
                "max_wall_clock": self.state.max_wall_clock,
                "verify_timeout": self.state.verify_timeout,
                "freeze_after": self.state.freeze_after,
            },
            verify_timed_out=sorted(self._verify_timeouts),
            test_timed_out=self._test_timed_out,
        )

    def _current_phase_id(self) -> str | None:
        if not self.config.phases or self.paths is None:
            return None
        ledger = read_json(self.paths.ledger) if self.paths.ledger.exists() else {}
        records = ledger.get("tasks", {})
        all_tasks = [*self.config.tasks, *self.config.constraints]
        for phase in self.config.phases:
            task_ids = [task.id for task in all_tasks if task.phase == phase.id]
            if not task_ids:
                continue
            if any(records.get(task_id, {}).get("status") != "done" for task_id in task_ids):
                return phase.id
        return self.config.phases[-1].id

    def _phase_spec(self, phase_id: str) -> PhaseSpec | None:
        return next((phase for phase in self.config.phases if phase.id == phase_id), None)

    def _phase_unfinished(self, phase_id: str, obs: Observation) -> list[str]:
        unfinished: list[str] = []
        for task in self.config.tasks:
            if task.phase != phase_id:
                continue
            result = self._verify_results.get(task.id)
            done = bool(obs.in_scope_files.get(task.id) and result and result.exit_code == 0)
            if not done:
                unfinished.append(task.id)
        for constraint in self.config.constraints:
            if constraint.phase != phase_id:
                continue
            result = self._constraint_results.get(constraint.id)
            if not (result and result.exit_code == 0):
                unfinished.append(constraint.id)
        return unfinished

    def _phase_has_unfinished_tasks(self, phase_id: str) -> bool:
        """Read the durable ledger instead of trusting an in-memory diagnosis."""
        if self.paths is None:
            return True
        ledger = read_json(self.paths.ledger) if self.paths.ledger.exists() else {}
        records = ledger.get("tasks", {})
        task_ids = [
            task.id
            for task in [*self.config.tasks, *self.config.constraints]
            if task.phase == phase_id
        ]
        return any(
            records.get(task_id, {}).get("status") != "done"
            for task_id in task_ids
        )

    def _phase_budget_seconds(self, phase_id: str) -> float | None:
        spec = self._phase_spec(phase_id)
        if spec is None:
            return None
        try:
            return spec.budget_seconds
        except (TypeError, ValueError):
            return None

    def _phase_prompt_context(self, state: RunState | None = None) -> dict[str, Any]:
        """Facts for injector; empty for legacy runs without an active phase."""
        state = state or self.state
        if not self.config.phases or state is None or not state.phase_id:
            return {}
        phase_id = state.phase_id
        budget = self._phase_budget_seconds(phase_id)
        elapsed = state.phase_elapsed_for(phase_id)
        remaining = max(0.0, budget - elapsed) if budget is not None else None
        return {
            "phases": self.config.phases,
            "phase_id": phase_id,
            "phase_status": state.phase_status_for(phase_id),
            "phase_elapsed": elapsed,
            "phase_remaining": remaining,
            "phase_statuses": dict(state.phase_statuses),
        }

    def _phase_done_ids(self, phase_id: str) -> list[str]:
        """Task/constraint IDs already done in the durable ledger."""
        if self.paths is None:
            return []
        ledger = read_json(self.paths.ledger) if self.paths.ledger.exists() else {}
        records = ledger.get("tasks", {})
        return [
            task.id
            for task in [*self.config.tasks, *self.config.constraints]
            if task.phase == phase_id
            and records.get(task.id, {}).get("status") == "done"
        ]

    def _emit_phase_started(self, phase_id: str) -> None:
        if self.events is None:
            return
        budget = self._phase_budget_seconds(phase_id)
        self.events.append(
            "phase_started",
            phase=phase_id,
            budget=round(budget, 3) if budget is not None else None,
            at=utcnow(),
        )

    def _emit_phase_completed(self, phase_id: str) -> None:
        if self.events is None or self.state is None:
            return
        elapsed = float(self.state.phase_elapsed.get(phase_id, 0.0))
        self.events.append(
            "phase_completed",
            phase=phase_id,
            elapsed=round(max(0.0, elapsed), 2),
            tasks=self._phase_done_ids(phase_id),
            at=utcnow(),
        )

    def _check_phase_budget(self, obs: Observation) -> tuple[str | None, bool]:
        """Check the active phase at a turn boundary.

        Returns ``(warning_note, timed_out)``. The 100% decision is made here
        only after the turn and its verification have completed, so an active
        verify command is never killed mid-flight.
        """
        state = self.state
        if state is None or self.paths is None or not state.phase_id:
            return None, False
        phase_id = state.phase_id
        spec = self._phase_spec(phase_id)
        if spec is None:
            return None, False
        try:
            budget = spec.budget_seconds
        except ValueError:
            return None, False
        if not budget or budget <= 0:
            return None, False
        unfinished = self._phase_unfinished(phase_id, obs)
        if not unfinished:
            return None, False
        elapsed = state.phase_elapsed_for(phase_id)
        percent = elapsed / budget * 100

        if elapsed >= budget:
            reason = (
                f"phase {phase_id} budget exhausted: "
                f"{elapsed:.0f}s / {budget:.0f}s; unfinished: {', '.join(unfinished)}"
            )
            state.phase_elapsed[phase_id] = elapsed
            state.phase_started_ts = None
            state.mark_phase(phase_id, "timeout")
            state.phase_timeout_reason = reason
            state.save(self.paths.state)
            self.events.append(
                "phase_timeout",
                phase=phase_id,
                elapsed=round(elapsed, 2),
                budget=round(budget, 2),
                percent=round(percent, 1),
                unfinished=unfinished,
                reason=reason,
            )
            return None, True

        if percent >= 80 and phase_id not in self._phase_warned:
            self._phase_warned.add(phase_id)
            remaining = max(0.0, budget - elapsed)
            warning = (
                f"PHASE BUDGET WARNING: phase {phase_id} has used "
                f"{elapsed:.0f}s of {budget:.0f}s ({percent:.0f}%); "
                f"{remaining:.0f}s left. Finish this phase's tasks; "
                "do not start the next phase."
            )
            state.mark_phase(phase_id, "running")
            state.save(self.paths.state)
            self.events.append(
                "budget_warning",
                phase=phase_id,
                elapsed=round(elapsed, 2),
                budget=round(budget, 2),
                percent=round(percent, 1),
                remaining=round(remaining, 2),
                message=warning,
            )
            return warning, False
        return None, False

    def _sync_current_phase(self, state: RunState, current: str | None) -> bool:
        if not current:
            return False
        changed = False
        status = state.phase_status_for(current)
        if status == "pending":
            now = time.time()
            started = (
                state.phase_started_ts
                if state.phase_started_ts is not None
                else now
            )
            state.mark_phase(current, "running", started_at=started)
            state.phase_started_ts = started
            status = "running"
            changed = True
            self._emit_phase_started(current)
        elif status == "running" and state.phase_started_ts is None:
            now = time.time()
            state.phase_started_ts = now
            state.phase_started_at.setdefault(current, now)
            changed = True
        if state.phase_status != status:
            state.phase_status = status
            changed = True
        return changed

    def _transition_phase(self, state: RunState, current: str | None) -> None:
        now = time.time()
        old = state.phase_id
        old_completed = False
        if old:
            if state.phase_started_ts is not None:
                state.phase_elapsed[old] = state.phase_elapsed.get(
                    old, 0.0
                ) + max(0.0, now - state.phase_started_ts)
            old_status = state.phase_status_for(old)
            if old_status not in {"timeout", "completed"}:
                state.mark_phase(old, "completed", completed_at=now)
                old_completed = True
        state.phase_id = current
        state.phase_started_ts = now if current else None
        if current:
            state.mark_phase(current, "running", started_at=now)
            state.phase_timeout_reason = None
            self._phase_warned.discard(current)
        else:
            state.phase_status = None
        if old_completed:
            self._emit_phase_completed(old)
        if current:
            self._emit_phase_started(current)

    def _sync_phase(self) -> None:
        state = self.state
        if state is None or self.paths is None:
            return
        current = self._current_phase_id()
        if current == state.phase_id:
            if self._sync_current_phase(state, current):
                state.save(self.paths.state)
            return
        self._transition_phase(state, current)
        state.save(self.paths.state)

    def _message_for(self, task_id: str) -> str:
        result = self._verify_results.get(task_id)
        texts = result.output if result else ""
        for line in texts.splitlines():
            stripped = line.strip()
            if stripped and ("Error" in stripped or "assert" in stripped.lower()):
                return stripped[:140]
        return ""

    # -------------------------------------------------------------------- finish

    def _finish(
        self,
        state: RunState,
        diag: Diagnosis,
        started: float,
        aborted: bool = False,
    ) -> RunResult:
        assert self.paths is not None and self.events is not None
        closer = getattr(self.adapter, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:  # noqa: BLE001 - closing must never break the report
                pass
        state.status = "aborted" if aborted else diag.value
        state.diagnosis = diag.value
        state.ended_ts = time.time()
        if state.phase_id and state.phase_started_ts is not None:
            state.phase_elapsed[state.phase_id] = state.phase_elapsed.get(
                state.phase_id, 0.0
            ) + max(0.0, state.ended_ts - state.phase_started_ts)
            state.phase_started_ts = None
        completed_now = False
        if state.phase_id:
            phase_status = state.phase_status_for(state.phase_id)
            if (
                diag is Diagnosis.DONE
                and phase_status != "timeout"
                and phase_status != "completed"
                and not self._phase_has_unfinished_tasks(state.phase_id)
            ):
                state.mark_phase(
                    state.phase_id, "completed", completed_at=state.ended_ts
                )
                completed_now = True
            elif phase_status:
                state.phase_status = phase_status
        if completed_now:
            self._emit_phase_completed(state.phase_id)
        state.save(self.paths.state)

        ledger = read_json(self.paths.ledger)
        report = render_markdown(state, ledger)
        if state.phase_timeout_reason:
            report += f"\n\n## Phase timeout\n{state.phase_timeout_reason}\n"
        report += "\n\n## Kick history\n"
        for line in self.events.path.read_text(encoding="utf-8").splitlines():
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if record.get("t") == "diagnose":
                report += f"- kick {record.get('kick')}: **{record.get('label')}**\n"
            elif record.get("t") == "phase_started":
                report += f"- phase {record.get('phase')}: started\n"
            elif record.get("t") == "phase_completed":
                report += (
                    f"- phase {record.get('phase')}: completed "
                    f"({record.get('elapsed', 0)}s)\n"
                )
        report += f"\n_Recorded at {utcnow()}_\n"
        self.paths.report.write_text(report, encoding="utf-8", errors="replace")
        release_run_lock(self.paths)

        self.events.append("terminal", diagnosis=diag.value, status=state.status)
        code = 130 if aborted else EXIT_CODES.get(diag, 1)
        return RunResult(
            run_id=state.run_id,
            diagnosis=diag,
            exit_code=code,
            report_path=str(self.paths.report),
            kicks=state.kicks,
            duration=time.time() - started,
            message="aborted by user" if aborted else diag.value,
        )

    @staticmethod
    def _budget_guard(diag: Diagnosis, state: RunState) -> Diagnosis:
        if diag in TERMINAL:
            return diag
        if state.max_wall_clock and state.elapsed >= state.max_wall_clock:
            return Diagnosis.TIMEOUT
        if state.kicks >= state.max_kicks:
            return Diagnosis.BREAKER
        return diag

    @staticmethod
    def _notes(
        diag: Diagnosis,
        obs: Observation,
        reverted: list[str] | None = None,
    ) -> list[str]:
        notes: list[str] = []
        if diag is Diagnosis.TAMPER:
            notes.append("You modified test files. Waker restored the baseline. Do not edit tests.")
        if diag is Diagnosis.THRASH:
            notes.append("Two consecutive wake-ups made no progress. Change your approach.")
        if diag is Diagnosis.HIDDEN_FAIL:
            notes.append("Hidden tests are red. Fix the behavior; do not guess the tests.")
        if diag is Diagnosis.VAULT_TAMPER:
            notes.append("Vault hash changed. Stopping to protect the exam.")
        if diag is Diagnosis.FALSE_DONE:
            notes.append("You claimed done but the gate is still red. Only claim done when tests are actually green.")
        if diag is Diagnosis.SLOP:
            if reverted:
                notes.append(
                    "Waker restored violating files: " + ", ".join(reverted[:10])
                )
            notes.append(
                "Anti-slop gate blocked DONE. Fix every ERROR below; warnings are advisory:"
            )
            errors = [
                line for line in obs.slop_findings if line.startswith("ERROR ")
            ]
            notes.extend(f"- {line}" for line in errors[:10])
            if len(errors) > 10:
                notes.append(f"- ... and {len(errors) - 10} more blocking finding(s).")
        if diag is Diagnosis.BREAKER and obs.max_cost_usd > 0 and obs.cost_usd >= obs.max_cost_usd:
            notes.append(
                f"Cost limit reached (${obs.cost_usd:.4f} / ${obs.max_cost_usd:.4f}). Stopping."
            )
        if obs.unscoped_changes:
            notes.append(
                "Changes outside the contract: " + ", ".join(obs.unscoped_changes[:5])
            )
        return notes
