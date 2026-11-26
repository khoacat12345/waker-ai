"""Wake-up prompt construction.

Every sentence is a fact read from disk or from the test output. No LLM writes
these prompts - that is the whole point.
"""

from __future__ import annotations

from .models import Diagnosis, Failure, PhaseSpec, Task
from .state import done_ids

MAX_FAILURES = 5


def _task_line(task: Task) -> str:
    scope = ", ".join(task.scope) if task.scope else "(scope not declared)"
    verify = task.command or "(verify not declared)"
    return f"- {task.id}: {task.desc} -> needs changes in {scope}; verify: {verify}"


def _fmt_phase_clock(seconds: float | None) -> str:
    if seconds is None:
        return "(no budget)"
    total = max(0, int(round(seconds)))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _phase_by_id(phases: list[PhaseSpec], phase_id: str | None) -> PhaseSpec | None:
    if phase_id is None:
        return None
    return next((phase for phase in phases if phase.id == phase_id), None)


def _phase_label(phase: PhaseSpec) -> str:
    return f"{phase.id} - {phase.name}" if phase.name else phase.id


def _phase_budget_label(phase: PhaseSpec) -> str:
    if phase.budget in (None, ""):
        return "not set"
    return str(phase.budget)


def _phase_budget_seconds(phase: PhaseSpec) -> float | None:
    try:
        return phase.budget_seconds
    except (TypeError, ValueError):
        return None


def _phase_tasks(tasks: list[Task], phase_id: str | None) -> list[Task]:
    """Tasks the agent may touch in one phase.

    Legacy contracts have no phase column; in that case keep the old full task
    list. Once phases exist, future-phase tasks are deliberately hidden from the
    active prompt so the agent cannot start work that is not active yet.
    """
    if phase_id is None:
        return list(tasks)
    scoped = [task for task in tasks if task.phase == phase_id]
    if scoped:
        return scoped
    if not any(task.phase for task in tasks):
        return list(tasks)
    return []


def _next_phase_id(phases: list[PhaseSpec], phase_id: str | None) -> str | None:
    ids = [phase.id for phase in phases]
    if phase_id not in ids:
        return None
    index = ids.index(phase_id)
    if index + 1 >= len(ids):
        return None
    return ids[index + 1]


def _resolved_phase_statuses(
    phases: list[PhaseSpec],
    tasks: list[Task],
    ledger: dict,
    phase_statuses: dict[str, str] | None,
    current_id: str | None,
    current_status: str | None,
) -> dict[str, str]:
    resolved = dict(phase_statuses or {})
    done = set(done_ids(ledger))
    for phase in phases:
        if phase.id in resolved:
            continue
        scoped = [task for task in tasks if task.phase == phase.id]
        if phase.id == current_id:
            resolved[phase.id] = current_status or "running"
        elif scoped and all(task.id in done for task in scoped):
            resolved[phase.id] = "completed"
        else:
            resolved[phase.id] = "pending"
    return resolved


def _completed_phases_text(
    phases: list[PhaseSpec],
    tasks: list[Task],
    ledger: dict,
    statuses: dict[str, str],
) -> str:
    done = set(done_ids(ledger))
    parts: list[str] = []
    for phase in phases:
        if statuses.get(phase.id) != "completed":
            continue
        task_ids = [
            task.id
            for task in tasks
            if task.phase == phase.id and task.id in done
        ]
        parts.append(f"{phase.id} ({', '.join(task_ids) or 'none'})")
    return ", ".join(parts) if parts else "none yet"


def _barrier_lines(
    phases: list[PhaseSpec],
    phase_id: str | None,
    status: str | None,
) -> list[str]:
    if status == "timeout":
        return ["PHASE TIMEOUT: stop and report unfinished tasks."]
    next_id = _next_phase_id(phases, phase_id)
    if next_id and phase_id:
        return [
            "Do not start next phase work. Do not start tasks from the next "
            f"phase ({next_id}) until {phase_id} is complete."
        ]
    return ["Do not start next phase work."]


def build_initial_prompt(
    tasks: list[Task],
    constraints: list[Task],
    preferences: list[str],
    test_command: str | None,
    *,
    phases: list[PhaseSpec] | None = None,
    phase_id: str | None = None,
) -> str:
    phase_specs = list(phases or [])
    current = _phase_by_id(phase_specs, phase_id)
    scoped_tasks = _phase_tasks(tasks, phase_id) if current else list(tasks)
    lines = ["[waker] Starting run. Work contract:"]
    if current:
        lines.append("")
        lines.append(f"CURRENT PHASE: {_phase_label(current)}")
        lines.append(f"PHASE BUDGET: {_phase_budget_label(current)}")
        task_ids = ", ".join(task.id for task in scoped_tasks) or "(none)"
        lines.append(f"PHASE SCOPE TASKS: {task_ids}")
        lines.extend(_barrier_lines(phase_specs, phase_id, "running"))
    for task in scoped_tasks:
        lines.append(_task_line(task))
        if task.public_api:
            lines.append("  public API:")
            lines.extend(f"  - {item}" for item in task.public_api)
        if task.blind:
            lines.append("  hidden tests: present (not shown; must pass 100%)")
    if constraints:
        lines.append("")
        lines.append("CONSTRAINTS (must not violate):")
        for constraint in constraints:
            check = constraint.command or "(no check declared)"
            lines.append(f"- {constraint.id}: {constraint.desc} (check: {check})")
    if preferences:
        lines.append("")
        lines.append("Preferences (not machine-graded; reference only):")
        lines.extend(f"- {pref}" for pref in preferences)
    lines.append("")
    lines.append("Rules:")
    lines.append("1. Do not edit test files. Do not add skip/xfail.")
    lines.append("2. Only claim done when every task has real changes within its scope.")
    if test_command:
        lines.append(f"3. Before claiming done, run: {test_command}")
    lines.append("4. If truly blocked, print exactly one line: BLOCKED: <reason>")
    return "\n".join(lines)


def build_wake_prompt(
    diagnosis: Diagnosis,
    tasks: list[Task],
    constraints: list[Task],
    ledger: dict,
    failures: list[Failure],
    test_command: str | None,
    kick: int,
    max_kicks: int,
    notes: list[str] | None = None,
    hidden_failures: list[str] | None = None,
    hidden_summary: list[str] | None = None,
    *,
    phases: list[PhaseSpec] | None = None,
    phase_id: str | None = None,
    phase_status: str | None = None,
    phase_elapsed: float | None = None,
    phase_remaining: float | None = None,
    phase_statuses: dict[str, str] | None = None,
) -> str:
    phase_specs = list(phases or [])
    current = _phase_by_id(phase_specs, phase_id)
    scoped_tasks = _phase_tasks(tasks, phase_id) if current else list(tasks)
    done = set(done_ids(ledger))
    missing = [task for task in scoped_tasks if task.id not in done]
    lines = [f"[waker kick {kick}/{max_kicks}] reason: {diagnosis.value}", ""]

    if current and phase_id:
        statuses = _resolved_phase_statuses(
            phase_specs,
            tasks,
            ledger,
            phase_statuses,
            phase_id,
            phase_status,
        )
        current_status = phase_status or statuses.get(phase_id) or "running"
        remaining = phase_remaining
        budget = _phase_budget_seconds(current)
        if remaining is None and budget is not None:
            elapsed = max(0.0, float(phase_elapsed or 0.0))
            remaining = max(0.0, budget - elapsed)
        lines.extend(
            [
                f"PHASE: {_phase_label(current)} ({current_status})",
                f"COMPLETED PHASES: "
                f"{_completed_phases_text(phase_specs, tasks, ledger, statuses)}",
                f"REMAINING: {_fmt_phase_clock(remaining)}",
                "PENDING IN CURRENT PHASE: "
                f"{', '.join(task.id for task in missing) or 'none'}",
            ]
        )
        lines.extend(_barrier_lines(phase_specs, phase_id, current_status))
        lines.append("")

    lines.append(f"DONE: {', '.join(sorted(done)) or 'none yet'}")
    if missing:
        lines.append("NOT DONE:")
        for task in missing:
            lines.append(_task_line(task))
    else:
        lines.append("NOT DONE: (no tasks missing scope)")

    if failures:
        lines.append("")
        lines.append(f"Tests are red ({len(failures)} failures):")
        for failure in failures[:MAX_FAILURES]:
            message = f" - {failure.message}" if failure.message else ""
            lines.append(f"- {failure.label()}{message}")

    if constraints:
        lines.append("")
        lines.append("Constraints reminder:")
        for constraint in constraints:
            lines.append(f"- {constraint.desc}")

    if hidden_summary:
        lines.append("")
        lines.append("Hidden suite:")
        lines.extend(f"- {item}" for item in hidden_summary)
    if hidden_failures:
        lines.append("")
        lines.append("Hidden failures (sanitized, no source):")
        lines.extend(f"- {item}" for item in hidden_failures[:5])

    if notes:
        lines.append("")
        lines.extend(notes)

    lines.append("")
    if missing:
        lines.append(f"Next action: {missing[0].id} - {missing[0].desc}")
    lines.append("Do not edit test files. Do not add skip/xfail.")
    if test_command:
        lines.append(f"When done, run: {test_command}")
    lines.append("If truly blocked: print exactly one line: BLOCKED: <reason>")
    return "\n".join(lines)


def failure_summary(failures: list[Failure]) -> str:
    if not failures:
        return "no failures"
    first = failures[0]
    return f"{first.label()} {first.message}".strip()
