"""Terminal reporting and wake-note mixin."""

from __future__ import annotations

import json
import time
from contextlib import suppress

from .models import EXIT_CODES, TERMINAL, Diagnosis, Observation, RunResult
from .state import RunState, read_json, release_run_lock, utcnow
from .ui import render_markdown

_SIMPLE_NOTES = {
    Diagnosis.TAMPER: (
        "You modified test files. Waker restored the baseline. Do not edit tests."
    ),
    Diagnosis.THRASH: (
        "Two consecutive wake-ups made no progress. Change your approach."
    ),
    Diagnosis.HIDDEN_FAIL: (
        "Hidden tests are red. Fix the behavior; do not guess the tests."
    ),
    Diagnosis.VAULT_TAMPER: (
        "Vault hash changed. Stopping to protect the exam."
    ),
    Diagnosis.CONTRACT_TAMPER: (
        "Contract hash changed. Stopping; restart with a frozen contract."
    ),
    Diagnosis.FALSE_DONE: (
        "You claimed done but the gate is still red. Only claim done when "
        "tests are actually green."
    ),
}


class EngineFinishMixin:
    def _close_adapter(self) -> None:
        closer = getattr(self.adapter, "close", None)
        if callable(closer):
            with suppress(Exception):
                closer()

    def _finalize_phase(self, state: RunState, diag: Diagnosis) -> bool:
        if state.phase_id and state.phase_started_ts is not None:
            state.phase_elapsed[state.phase_id] = state.phase_elapsed.get(
                state.phase_id, 0.0
            ) + max(0.0, state.ended_ts - state.phase_started_ts)
            state.phase_started_ts = None
        if not state.phase_id:
            return False
        phase_status = state.phase_status_for(state.phase_id)
        if (
            diag is Diagnosis.DONE
            and phase_status not in {"timeout", "completed"}
            and not self._phase_has_unfinished_tasks(state.phase_id)
        ):
            state.mark_phase(
                state.phase_id, "completed", completed_at=state.ended_ts
            )
            return True
        if phase_status:
            state.phase_status = phase_status
        return False

    def _report_text(self, state: RunState, ledger: dict) -> str:
        report = render_markdown(state, ledger)
        if state.phase_timeout_reason:
            report += f"\n\n## Phase timeout\n{state.phase_timeout_reason}\n"
        report += "\n\n## Kick history\n"
        for line in self.events.path.read_text(encoding="utf-8").splitlines():
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            report += self._report_history_line(record)
        return report + f"\n_Recorded at {utcnow()}_\n"

    @staticmethod
    def _report_history_line(record: dict) -> str:
        kind = record.get("t")
        if kind == "diagnose":
            return f"- kick {record.get('kick')}: **{record.get('label')}**\n"
        if kind == "phase_started":
            return f"- phase {record.get('phase')}: started\n"
        if kind == "phase_completed":
            return (
                f"- phase {record.get('phase')}: completed "
                f"({record.get('elapsed', 0)}s)\n"
            )
        return ""

    def _finish(
        self,
        state: RunState,
        diag: Diagnosis,
        started: float,
        aborted: bool = False,
    ) -> RunResult:
        assert self.paths is not None and self.events is not None
        self._close_adapter()
        state.status = "aborted" if aborted else diag.value
        state.diagnosis = diag.value
        state.ended_ts = time.time()
        completed_now = self._finalize_phase(state, diag)
        if completed_now:
            self._emit_phase_completed(state.phase_id)
        state.save(self.paths.state)
        ledger = read_json(self.paths.ledger)
        report = self._report_text(state, ledger)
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
    def _slop_notes(
        obs: Observation,
        reverted: list[str] | None,
    ) -> list[str]:
        notes: list[str] = []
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
            notes.append(
                f"- ... and {len(errors) - 10} more blocking finding(s)."
            )
        return notes

    @staticmethod
    def _notes(
        diag: Diagnosis,
        obs: Observation,
        reverted: list[str] | None = None,
    ) -> list[str]:
        notes = [
            message
            for diagnosis, message in _SIMPLE_NOTES.items()
            if diag is diagnosis
        ]
        if diag is Diagnosis.SLOP:
            notes.extend(EngineFinishMixin._slop_notes(obs, reverted))
        if (
            diag is Diagnosis.BREAKER
            and obs.max_cost_usd > 0
            and obs.cost_usd >= obs.max_cost_usd
        ):
            notes.append(
                f"Cost limit reached (${obs.cost_usd:.4f} / "
                f"${obs.max_cost_usd:.4f}). Stopping."
            )
        if obs.unscoped_changes:
            notes.append(
                "Changes outside the contract: "
                + ", ".join(obs.unscoped_changes[:5])
            )
        return notes

    @staticmethod
    def _budget_guard(diag: Diagnosis, state: RunState) -> Diagnosis:
        if diag in TERMINAL:
            return diag
        if state.max_wall_clock and state.elapsed >= state.max_wall_clock:
            return Diagnosis.TIMEOUT
        if state.kicks >= state.max_kicks:
            return Diagnosis.BREAKER
        return diag
