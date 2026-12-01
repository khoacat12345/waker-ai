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


def _task_detail_lines(task: Task) -> list[str]:
    lines = [_task_line(task)]
    if task.public_api:
        lines.append("  public API:")
        lines.extend(f"  - {item}" for item in task.public_api)
    if task.blind:
        lines.append("  hidden tests: present (not shown; must pass 100%)")
    return lines


def _initial_phase_lines(
    current: PhaseSpec | None,
    phases: list[PhaseSpec],
    phase_id: str | None,
    scoped_tasks: list[Task],
) -> list[str]:
    if current is None:
        return []
    task_ids = ", ".join(task.id for task in scoped_tasks) or "(none)"
    return [
        "",
        f"CURRENT PHASE: {_phase_label(current)}",
        f"PHASE BUDGET: {_phase_budget_label(current)}",
        f"PHASE SCOPE TASKS: {task_ids}",
        *_barrier_lines(phases, phase_id, "running"),
    ]


def _initial_constraint_lines(constraints: list[Task]) -> list[str]:
    if not constraints:
        return []
    lines = ["", "CONSTRAINTS (must not violate):"]
    for constraint in constraints:
        check = constraint.command or "(no check declared)"
        lines.append(f"- {constraint.id}: {constraint.desc} (check: {check})")
    return lines


def _initial_rule_lines(test_command: str | None) -> list[str]:
    lines = [
        "",
        "Rules:",
        "1. Do not edit test files. Do not add skip/xfail.",
        "2. Only claim done when every task has real changes within its scope.",
    ]
    if test_command:
        lines.append(f"3. Before claiming done, run: {test_command}")
    lines.append("4. If truly blocked, print exactly one line: BLOCKED: <reason>")
    return lines


def _wake_phase_lines(
    phases: list[PhaseSpec],
    tasks: list[Task],
    ledger: dict,
    phase_id: str | None,
    phase_status: str | None,
    phase_elapsed: float | None,
    phase_remaining: float | None,
    phase_statuses: dict[str, str] | None,
) -> list[str]:
    current = _phase_by_id(phases, phase_id)
    if current is None or phase_id is None:
        return []
    done = set(done_ids(ledger))
    scoped = _phase_tasks(tasks, phase_id)
    missing = [task for task in scoped if task.id not in done]
    statuses = _resolved_phase_statuses(
        phases,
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
    lines = [
        f"PHASE: {_phase_label(current)} ({current_status})",
        f"COMPLETED PHASES: "
        f"{_completed_phases_text(phases, tasks, ledger, statuses)}",
        f"REMAINING: {_fmt_phase_clock(remaining)}",
        "PENDING IN CURRENT PHASE: "
        f"{', '.join(task.id for task in missing) or 'none'}",
        *_barrier_lines(phases, phase_id, current_status),
        "",
    ]
    return lines


def _wake_missing_lines(missing: list[Task]) -> list[str]:
    if not missing:
        return ["NOT DONE: (no tasks missing scope)"]
    return ["NOT DONE:", *(_task_line(task) for task in missing)]


def _wake_failure_lines(failures: list[Failure]) -> list[str]:
    if not failures:
        return []
    lines = ["", f"Tests are red ({len(failures)} failures):"]
    for failure in failures[:MAX_FAILURES]:
        message = f" - {failure.message}" if failure.message else ""
        lines.append(f"- {failure.label()}{message}")
    return lines


def _constraint_reminder_lines(constraints: list[Task]) -> list[str]:
    if not constraints:
        return []
    return ["", "Constraints reminder:", *(f"- {constraint.desc}" for constraint in constraints)]


def _hidden_lines(
    hidden_summary: list[str] | None,
    hidden_failures: list[str] | None,
) -> list[str]:
    lines: list[str] = []
    if hidden_summary:
        lines.extend(["", "Hidden suite:", *(f"- {item}" for item in hidden_summary)])
    if hidden_failures:
        lines.extend(
            [
                "",
                "Hidden failures (sanitized, no source):",
                *(f"- {item}" for item in hidden_failures[:5]),
            ]
        )
    return lines


def _wake_rule_lines(missing: list[Task], test_command: str | None) -> list[str]:
    lines = [""]
    if missing:
        lines.append(f"Next action: {missing[0].id} - {missing[0].desc}")
    lines.append("Do not edit test files. Do not add skip/xfail.")
    if test_command:
        lines.append(f"When done, run: {test_command}")
    lines.append("If truly blocked: print exactly one line: BLOCKED: <reason>")
    return lines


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
    lines.extend(_initial_phase_lines(current, phase_specs, phase_id, scoped_tasks))
    for task in scoped_tasks:
        lines.extend(_task_detail_lines(task))
    lines.extend(_initial_constraint_lines(constraints))
    if preferences:
        lines.extend(
            ["", "Preferences (not machine-graded; reference only):"]
            + [f"- {pref}" for pref in preferences]
        )
    lines.extend(_initial_rule_lines(test_command))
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
    lines.extend(
        _wake_phase_lines(
            phase_specs,
            tasks,
            ledger,
            phase_id,
            phase_status,
            phase_elapsed,
            phase_remaining,
            phase_statuses,
        )
    )
    lines.append(f"DONE: {', '.join(sorted(done)) or 'none yet'}")
    lines.extend(_wake_missing_lines(missing))
    lines.extend(_wake_failure_lines(failures))
    lines.extend(_constraint_reminder_lines(constraints))
    lines.extend(_hidden_lines(hidden_summary, hidden_failures))
    if notes:
        lines.extend(["", *notes])
    lines.extend(_wake_rule_lines(missing, test_command))
    return "\n".join(lines)


def failure_summary(failures: list[Failure]) -> str:
    if not failures:
        return "no failures"
    first = failures[0]
    return f"{first.label()} {first.message}".strip()
