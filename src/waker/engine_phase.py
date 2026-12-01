"""Phase state, budget and lifecycle mixin."""

from __future__ import annotations

import time
from typing import Any

from .models import Observation, PhaseSpec
from .state import RunState, read_json, utcnow


class EnginePhaseMixin:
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
