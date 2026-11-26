from __future__ import annotations

from waker.injector import build_initial_prompt, build_wake_prompt
from waker.models import Diagnosis, PhaseSpec, Task


def _tasks() -> list[Task]:
    return [
        Task(
            id="T1",
            desc="auth",
            scope=["src/auth/**"],
            verify="pytest -q",
            phase="P1",
        ),
        Task(
            id="T2",
            desc="payment",
            scope=["src/pay/**"],
            verify="pytest -q",
            phase="P2",
        ),
    ]


def _phases() -> list[PhaseSpec]:
    return [
        PhaseSpec("P1", "Auth & JWT", "45m"),
        PhaseSpec("P2", "Stripe Payment", "2h"),
    ]


def test_initial_prompt_names_current_phase_and_hides_future_tasks():
    prompt = build_initial_prompt(
        _tasks(),
        [],
        [],
        None,
        phases=_phases(),
        phase_id="P1",
    )

    assert "CURRENT PHASE: P1 - Auth & JWT" in prompt
    assert "PHASE BUDGET: 45m" in prompt
    assert "PHASE SCOPE TASKS: T1" in prompt
    assert "Do not start next phase work" in prompt
    assert "Do not start tasks from the next phase (P2)" in prompt
    assert "- T2:" not in prompt
    assert "T2" not in prompt


def test_wake_prompt_has_completed_phase_remaining_budget_and_barrier():
    ledger = {
        "tasks": {
            "T1": {"status": "done"},
            "T2": {"status": "pending"},
        }
    }
    prompt = build_wake_prompt(
        Diagnosis.PARTIAL,
        _tasks(),
        [],
        ledger,
        [],
        None,
        1,
        5,
        notes=["PHASE BUDGET WARNING: phase P2 is near its budget."],
        phases=_phases(),
        phase_id="P2",
        phase_status="running",
        phase_elapsed=3600,
        phase_remaining=4330,
        phase_statuses={"P1": "completed", "P2": "running"},
    )

    assert "PHASE: P2 - Stripe Payment (running)" in prompt
    assert "COMPLETED PHASES: P1 (T1)" in prompt
    assert "REMAINING: 01:12:10" in prompt
    assert "PENDING IN CURRENT PHASE: T2" in prompt
    assert "Do not start next phase work" in prompt
    assert "PHASE BUDGET WARNING: phase P2 is near its budget." in prompt
    assert "- T1:" not in prompt


def test_timeout_phase_prompt_says_stop_and_report_unfinished():
    prompt = build_wake_prompt(
        Diagnosis.TIMEOUT,
        _tasks(),
        [],
        {"tasks": {"T1": {"status": "pending"}, "T2": {"status": "pending"}}},
        [],
        None,
        1,
        5,
        phases=_phases(),
        phase_id="P1",
        phase_status="timeout",
        phase_remaining=0,
    )

    assert "PHASE: P1 - Auth & JWT (timeout)" in prompt
    assert "PHASE TIMEOUT: stop and report unfinished tasks." in prompt
    assert "PENDING IN CURRENT PHASE: T1" in prompt


def test_legacy_prompts_keep_the_old_shape_without_phase_context():
    initial = build_initial_prompt(_tasks(), [], [], None)
    wake = build_wake_prompt(
        Diagnosis.PARTIAL,
        _tasks(),
        [],
        {"tasks": {"T1": {"status": "done"}}},
        [],
        None,
        1,
        5,
    )

    assert "CURRENT PHASE" not in initial
    assert "PHASE BUDGET" not in initial
    assert "- T1:" in initial
    assert "- T2:" in initial
    assert "PHASE:" not in wake
    assert "COMPLETED PHASES" not in wake
    assert "PENDING IN CURRENT PHASE" not in wake
    assert "- T2:" in wake
