"""Support types and adapters for the engine."""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field
from typing import Any

from .adapters.generic import GenericProcessAdapter
from .budget import parse_duration
from .models import PhaseSpec, Task
from .state import (
    CheckpointError,
    CheckpointResult,
    EventLog,
    RunState,
    checkpoint_result,
    utcnow,
)


DEFAULT_TEST_GLOBS = [
    "tests/**",
    "test/**",
    "**/test_*.py",
    "**/*_test.py",
]

DEFAULT_TEST_CONFIG_GLOBS = [
    "pyproject.toml",
    "pytest.ini",
    "tox.ini",
    "setup.cfg",
    "**/conftest.py",
    "**/sitecustomize.py",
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
    test_config_globs: list[str] = field(
        default_factory=lambda: list(DEFAULT_TEST_CONFIG_GLOBS)
    )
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
    checkpoint_mode: str = "auto"  # auto | off | required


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


def write_prepare_events(
    events: EventLog,
    cfg: EngineConfig,
    run_id: str,
    repo: str,
    baseline_commit: str,
    contract_hash: str,
    initial_phase: str | None,
) -> None:
    events.append(
        "prepare",
        run_id=run_id,
        repo=repo,
        baseline_commit=baseline_commit,
        tasks_hash=contract_hash,
        test_globs=list(cfg.test_globs),
        test_config_globs=list(cfg.test_config_globs),
        profile=cfg.profile,
        timeouts={
            "turn_timeout": cfg.turn_timeout,
            "max_wall_clock": cfg.max_wall_clock,
            "verify_timeout": cfg.verify_timeout,
            "freeze_after": cfg.freeze_after,
        },
    )
    if not initial_phase:
        return
    try:
        budget = next(
            (
                phase.budget_seconds
                for phase in cfg.phases
                if phase.id == initial_phase
            ),
            None,
        )
    except (TypeError, ValueError):
        budget = None
    events.append(
        "phase_started",
        phase=initial_phase,
        budget=round(budget, 3) if budget is not None else None,
        at=utcnow(),
    )


def resume_phase_clock(state: RunState, now: float) -> None:
    if not state.phase_id or not state.phase_started_ts:
        return
    state.phase_elapsed[state.phase_id] = state.phase_elapsed.get(
        state.phase_id, 0.0
    ) + max(0.0, now - state.phase_started_ts)
    state.phase_started_ts = now
    state.mark_phase(state.phase_id, "running", started_at=now)


def checkpoint_for_engine(
    repo: str,
    mode: str,
    message: str,
    *,
    events: EventLog | None = None,
    context: str = "kick",
) -> CheckpointResult:
    if mode == "off":
        if events is not None:
            events.append(
                "checkpoint_skipped",
                context=context,
                message=message,
            )
        return CheckpointResult(None, False, "")
    result = checkpoint_result(repo, message)
    if result.error:
        if events is not None:
            events.append(
                "checkpoint_error",
                context=context,
                message=message,
                error=result.error,
            )
        print(
            f"warning: checkpoint failed ({context}): {result.error}",
            file=sys.stderr,
        )
        if mode == "required":
            raise CheckpointError(result.error)
        return result
    if events is not None:
        events.append(
            "checkpoint",
            context=context,
            message=message,
            commit=result.commit,
            changed=result.changed,
        )
    return result
