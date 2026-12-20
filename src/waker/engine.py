"""The loop: spawn a turn, observe the disk, verify, diagnose, wake, repeat."""

from __future__ import annotations

import json
import os
import time
from contextlib import suppress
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
    REPO_LOCK_TOKEN_ENV,
    CheckpointError,
    EventLog,
    RepoLockError,
    RunPaths,
    RunState,
    acquire_repo_lock,
    acquire_run_lock,
    adopt_repo_lock,
    ensure_runtime_excluded,
    file_sha256,
    git_dirty,
    git_head,
    is_git_repo,
    new_ledger,
    new_run_id,
    read_json,
    release_repo_lock,
    release_run_lock,
    set_task,
    sha256_bytes,
    utcnow,
    write_json_atomic,
)
from .engine_finish import EngineFinishMixin
from .engine_observe import EngineObserveMixin
from .engine_phase import EnginePhaseMixin
from .engine_support import (
    DEFAULT_TEST_GLOBS,
    EngineConfig,
    _extend_timed_out_phase,
    build_adapter_from_state,
    checkpoint_for_engine,
    resume_phase_clock,
    write_prepare_events,
)

@dataclass(frozen=True)
class PhaseSeed:
    initial_phase: str | None
    now: float | None
    statuses: dict[str, str]
    started_at: dict[str, float]


class Engine(EnginePhaseMixin, EngineObserveMixin, EngineFinishMixin):
    def __init__(self, config: EngineConfig, adapter: Adapter | None = None) -> None:
        if config.checkpoint_mode not in {"auto", "off", "required"}:
            raise ValueError(
                f"invalid checkpoint mode: {config.checkpoint_mode!r}"
            )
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

    def _prepare_baseline(self, events: EventLog) -> tuple[str, str, str]:
        cfg = self.config
        if not is_git_repo(self.repo):
            raise RuntimeError(
                f"{self.repo} is not a git repository. waker needs git for evidence "
                "(diff + tamper detection + checkpoints)."
            )
        ensure_runtime_excluded(self.repo)
        if git_dirty(self.repo):
            if self.config.checkpoint_mode == "off":
                events.append(
                    "checkpoint_skipped",
                    context="prepare",
                    message="waker: baseline",
                )
            else:
                checkpoint_for_engine(
                    str(self.repo),
                    self.config.checkpoint_mode,
                    "waker: baseline",
                    events=events,
                    context="prepare",
                )
        baseline_commit = git_head(self.repo)
        baseline_hash = evidence.hash_globs(self.repo, cfg.test_globs)
        baseline_config_hash = evidence.hash_globs(
            self.repo, cfg.test_config_globs
        )
        self._setup_vault(validate_missing=True)
        return baseline_commit, baseline_hash, baseline_config_hash

    @staticmethod
    def _contract_hash(cfg: EngineConfig) -> str:
        all_tasks = [*cfg.tasks, *cfg.constraints]
        if cfg.contract_path and Path(cfg.contract_path).exists():
            return file_sha256(cfg.contract_path)
        payload = json.dumps(
            [task.to_dict() for task in all_tasks], sort_keys=True
        )
        return sha256_bytes(payload.encode("utf-8"))

    def _build_state(
        self,
        cfg: EngineConfig,
        run_id: str,
        baseline_commit: str,
        baseline_hash: str,
        baseline_config_hash: str,
        contract_hash: str,
        seed: PhaseSeed,
    ) -> RunState:
        return RunState(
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
            test_config_globs=list(cfg.test_config_globs),
            baseline_test_config_hash=baseline_config_hash,
            constraints=[t.to_dict() for t in cfg.constraints],
            phases=[phase.to_dict() for phase in cfg.phases],
            phase_id=seed.initial_phase,
            phase_started_ts=seed.now,
            phase_status="running" if seed.initial_phase else None,
            phase_statuses=seed.statuses,
            phase_started_at=seed.started_at,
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
    def _load_verify_cache(self, paths: RunPaths) -> None:
        cache_path = paths.root / "verify_cache.json"
        if cache_path.exists():
            try:
                self._verify_cache = read_json(cache_path)
            except (ValueError, OSError):
                self._verify_cache = {}

    def _run_baseline_test(
        self,
        paths: RunPaths,
        cfg: EngineConfig,
        events: EventLog,
    ) -> None:
        baseline_test = evidence.run_command(
            cfg.test_command or "", self.repo, timeout=cfg.verify_timeout
        )
        self._baseline_test = baseline_test.to_dict()
        write_json_atomic(
            paths.root / "baseline_test.json",
            {
                **baseline_test.to_dict(),
                "failures": [
                    failure.to_dict()
                    for failure in evidence.parse_failures(baseline_test.output)
                ],
            },
        )
        events.append("baseline_test", **baseline_test.to_dict())

    def prepare(self) -> RunState:
        cfg = self.config
        run_id = cfg.run_id or new_run_id()
        paths = RunPaths(self.repo, run_id)
        events = EventLog(paths.events)
        baseline_commit, baseline_hash, baseline_config_hash = (
            self._prepare_baseline(events)
        )
        contract_hash = self._contract_hash(cfg)
        all_tasks = [*cfg.tasks, *cfg.constraints]
        acquire_run_lock(paths, run_id)
        initial_phase = cfg.phases[0].id if cfg.phases else None
        phase_now = time.time() if initial_phase else None
        phase_statuses = {phase.id: "pending" for phase in cfg.phases}
        phase_started_at: dict[str, float] = {}
        if initial_phase and phase_now is not None:
            phase_statuses[initial_phase] = "running"
            phase_started_at[initial_phase] = phase_now
        state = self._build_state(
            cfg,
            run_id,
            baseline_commit,
            baseline_hash,
            baseline_config_hash,
            contract_hash,
            PhaseSeed(
                initial_phase,
                phase_now,
                phase_statuses,
                phase_started_at,
            ),
        )
        state.save(paths.state)
        self._load_verify_cache(paths)
        write_json_atomic(paths.ledger, new_ledger(all_tasks))
        write_prepare_events(
            events,
            cfg,
            run_id,
            str(self.repo),
            baseline_commit,
            contract_hash,
            initial_phase,
        )
        if cfg.test_command:
            self._run_baseline_test(paths, cfg, events)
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
            test_globs=list(state.test_globs),
            test_config_globs=list(state.test_config_globs),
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
        resume_phase_clock(state, resume_now)
        state.generation += 1
        state.elapsed_offset += state.elapsed
        state.started_ts = resume_now
        state.ended_ts = None
        state.status = "running"
        state.diagnosis = None
        if max_kicks:
            state.max_kicks = max(max_kicks, state.kicks + 1)
        # Without an explicit --max-kicks, resume preserves the original cap:
        # extra generations must never accumulate more kicks silently.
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

    def _prepare_turn(self, state: RunState, kick: int):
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
        return prompt, prompt_path, ctx

    def _execute_turn(
        self,
        state: RunState,
        kick: int,
        prompt: str,
        ctx: TurnContext,
    ) -> TurnResult:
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
        return turn

    def _recover_turn(self, diag: Diagnosis, kick: int, state: RunState) -> bool:
        if diag is Diagnosis.TAMPER:
            restored = evidence.restore_globs(
                self.repo, state.test_globs, state.baseline_commit
            )
            restored.extend(
                evidence.restore_globs(
                    self.repo,
                    state.test_config_globs,
                    state.baseline_commit,
                )
            )
            self.events.append(
                "tamper_revert",
                kick=kick,
                files=list(dict.fromkeys(restored)),
            )
        policy = self._slop_policy()
        if diag is Diagnosis.SLOP and policy == "revert":
            from .revert import restore_files

            outcome = restore_files(
                self.repo,
                self._slop_paths,
                source=self._turn_source or "HEAD",
            )
            self._slop_revert_files = [*outcome["restored"], *outcome["removed"]]
            self.events.append("slop_revert", kick=kick, **outcome)
        return diag is Diagnosis.SLOP and policy == "abort"

    def _phase_gate(
        self,
        diag: Diagnosis,
        obs: Observation,
        abort_slop: bool,
    ) -> tuple[Diagnosis, str | None, bool]:
        if abort_slop:
            return diag, None, False
        diag = self._budget_guard(diag, self.state)
        if diag in TERMINAL:
            return diag, None, False
        warning, timed_out = self._check_phase_budget(obs)
        return (Diagnosis.TIMEOUT if timed_out else diag, warning, timed_out)

    def _emit_diagnose(
        self,
        kick: int,
        obs: Observation,
        diag: Diagnosis,
    ) -> None:
        task_ids = {task.id for task in self.config.tasks}
        records = read_json(self.paths.ledger).get("tasks", {})
        self.events.append(
            "diagnose",
            kick=kick,
            label=diag.value,
            task_done=sum(
                1
                for task_id, record in records.items()
                if task_id in task_ids and record.get("status") == "done"
            ),
            total=len(self.config.tasks),
            test_exit=obs.test_exit,
            hidden_passed=obs.hidden_passed,
            hidden_total=obs.hidden_total,
            hidden_failed=obs.hidden_failed,
            fingerprint=obs.fingerprint,
            streak=obs.same_fingerprint_streak,
        )

    def _advance_kick(
        self,
        state: RunState,
        kick: int,
        obs: Observation,
    ) -> None:
        checkpoint_for_engine(
            str(self.repo),
            self.config.checkpoint_mode,
            f"waker: kick-{kick}",
            events=self.events,
            context="kick",
        )
        state.prev_fingerprint = obs.prev_fingerprint
        state.last_fingerprint = obs.fingerprint
        state.fingerprint_streak = obs.same_fingerprint_streak
        state.last_diff_hash = obs.diff_hash
        state.kicks = kick + 1
        state.save(self.paths.state)

    def _build_next_prompt(
        self,
        state: RunState,
        diag: Diagnosis,
        obs: Observation,
        phase_warning: str | None,
    ) -> None:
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

    def _acquire_run_repo_lock(self, run_id: str) -> str:
        token_env = os.environ.get(REPO_LOCK_TOKEN_ENV, "").strip()
        try:
            if token_env:
                adopt_repo_lock(self.repo, token_env)
                return token_env
            token, _record = acquire_repo_lock(
                self.repo,
                kind="manual",
                owner_id=run_id,
                run_id=run_id,
            )
            return token
        except RepoLockError:
            if self.paths is not None and self.state is not None:
                release_run_lock(self.paths)
            raise

    def run(self) -> RunResult:
        if self.state is None and not self.config.run_id:
            self.config.run_id = new_run_id()
        run_id = (
            self.state.run_id if self.state is not None else self.config.run_id
        )
        assert run_id is not None
        repo_token = self._acquire_run_repo_lock(run_id)
        try:
            state = self.state or self.prepare()
            assert self.paths is not None and self.events is not None
            started = time.time()
            self._capture_slop_baseline()
            try:
                while True:
                    kick = state.kicks
                    prompt, prompt_path, ctx = self._prepare_turn(state, kick)
                    turn = self._execute_turn(state, kick, prompt, ctx)
                    obs = self._observe(turn)
                    diag = detector.diagnose(obs)
                    abort_slop = self._recover_turn(diag, kick, state)
                    diag, phase_warning, phase_timed_out = self._phase_gate(
                        diag, obs, abort_slop
                    )
                    self._record(kick, obs, diag, turn, prompt_path)
                    if not phase_timed_out:
                        self._sync_phase()
                    self._emit_diagnose(kick, obs, diag)
                    if abort_slop:
                        self.events.append(
                            "slop_abort",
                            kick=kick,
                            files=sorted(self._slop_paths),
                        )
                        return self._finish(state, diag, started)
                    if diag in TERMINAL:
                        return self._finish(state, diag, started)
                    self._advance_kick(state, kick, obs)
                    self._build_next_prompt(state, diag, obs, phase_warning)
            except CheckpointError:
                return self._finish(state, Diagnosis.BREAKER, started)
            except KeyboardInterrupt:
                if self.config.checkpoint_mode != "off":
                    try:
                        checkpoint_for_engine(
                            str(self.repo),
                            self.config.checkpoint_mode,
                            "waker: aborted",
                            events=self.events,
                            context="abort",
                        )
                    except CheckpointError:
                        pass
                self.events.append("aborted")
                return self._finish(
                    state, Diagnosis.BREAKER, started, aborted=True
                )
        finally:
            release_repo_lock(self.repo, repo_token)

    # ------------------------------------------------------------------ observe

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

    def _blind_status(
        self,
        task,
        obs: Observation,
        status: str,
        gate: str,
        message: str,
    ) -> tuple[str, str, str]:
        if not task.blind:
            return status, gate, message
        suite = str((task.blind or {}).get("suite") or task.id)
        hidden = self._hidden_results.get(suite)
        if obs.vault_tamper:
            return "failed", "vault tamper", "vault hash changed"
        if hidden is not None and not hidden.ok:
            return (
                "failed",
                "hidden fail",
                hidden.failures[0] if hidden.failures else "hidden tests failed",
            )
        return status, gate, message

    def _record_work_task(
        self,
        ledger: dict,
        task,
        obs: Observation,
        kick: int,
    ) -> None:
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
        status, gate, message = self._blind_status(
            task, obs, status, gate, message
        )
        set_task(
            ledger,
            task.id,
            status,
            {
                "files": files[:10],
                "gate": gate,
                "message": message,
            },
            kick,
        )

    @staticmethod
    def _record_constraint_task(
        ledger: dict,
        task,
        result,
        kick: int,
    ) -> None:
        exit_code = result.exit_code if result else None
        status = (
            "done"
            if exit_code == 0
            else "failed"
            if exit_code is not None
            else "pending"
        )
        set_task(
            ledger,
            task.id,
            status,
            {"gate": "pass" if exit_code == 0 else "fail", "files": []},
            kick,
        )

    def _write_ledger_meta(
        self,
        ledger: dict,
        obs: Observation,
        kick: int,
    ) -> None:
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
            name: result.to_dict()
            for name, result in self._hidden_results.items()
        }
        ledger["vault_tamper"] = obs.vault_tamper
        ledger["quality"] = {
            **self._slop_quality,
            "reverted": list(self._slop_revert_files),
        }

    def _write_kick_result(
        self,
        kick: int,
        obs: Observation,
        diag: Diagnosis,
        turn: TurnResult,
        prompt_path: Path,
    ) -> None:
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
                "prompt_sha": sha256_bytes(
                    prompt_path.read_text(encoding="utf-8").encode("utf-8")
                ),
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

    def _emit_verify(self, kick: int, obs: Observation) -> None:
        self.events.append(
            "verify",
            kick=kick,
            changed=len(obs.changed_files),
            in_scope={key: len(value) for key, value in obs.in_scope_files.items()},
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
        work = [task for task in self.config.tasks if task.kind == "work"]
        constraints = [
            task for task in self.config.constraints if task.kind != "work"
        ]
        for task in work:
            self._record_work_task(ledger, task, obs, kick)
        for constraint in constraints:
            self._record_constraint_task(
                ledger,
                constraint,
                self._constraint_results.get(constraint.id),
                kick,
            )
        self._write_ledger_meta(ledger, obs, kick)
        write_json_atomic(self.paths.ledger, ledger)
        kick_dir = self.paths.kick_dir(kick, self.state.generation)
        (kick_dir / "stdout.log").write_text(
            turn.output, encoding="utf-8", errors="replace"
        )
        self._write_kick_result(kick, obs, diag, turn, prompt_path)
        self._emit_verify(kick, obs)

    def _message_for(self, task_id: str) -> str:
        result = self._verify_results.get(task_id)
        texts = result.output if result else ""
        for line in texts.splitlines():
            stripped = line.strip()
            if stripped and ("Error" in stripped or "assert" in stripped.lower()):
                return stripped[:140]
        return ""


