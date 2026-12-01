from __future__ import annotations

import json
from pathlib import Path

from conftest import fake_agent

from waker.cli import main
from waker.engine import Engine, EngineConfig
from waker.models import Diagnosis, PhaseSpec, Task
from waker.state import RunPaths, RunState
from waker.ui import (
    WakerViewModel,
    build_cyber_deck,
    phase_snapshot,
    render_markdown,
)


def _config(
    repo: Path,
    tasks: list[Task],
    *,
    max_kicks: int = 0,
) -> EngineConfig:
    return EngineConfig(
        repo=str(repo),
        tasks=tasks,
        agent_command=fake_agent("lazy"),
        test_command=None,
        phases=[PhaseSpec("P1", "Core", "1h"), PhaseSpec("P2", "Docs", "2h")],
        max_kicks=max_kicks,
        turn_timeout=30.0,
        verify_timeout=30.0,
        freeze_probe=False,
    )


def _phase_log(repo: Path, run_id: str) -> list[dict]:
    path = RunPaths(repo, run_id).events
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if json.loads(line).get("t") in {"phase_started", "phase_completed"}
    ]


def test_two_phase_handoff_is_reported_everywhere(
    repo: Path, tasks: list[Task], capsys
):
    tasks[0].phase = "P1"
    tasks[1].phase = "P2"
    result = Engine(_config(repo, tasks)).run()

    assert result.diagnosis is Diagnosis.BREAKER
    paths = RunPaths(repo, result.run_id)
    state = RunState.load(paths.state)
    ledger = json.loads(paths.ledger.read_text(encoding="utf-8"))

    assert state.phase_statuses == {"P1": "completed", "P2": "running"}
    assert state.phase_id == "P2"
    assert state.phase_status == "running"

    assert [
        (event["t"], event["phase"]) for event in _phase_log(repo, result.run_id)
    ] == [
        ("phase_started", "P1"),
        ("phase_completed", "P1"),
        ("phase_started", "P2"),
    ]

    snapshot = phase_snapshot(state, ledger)
    assert snapshot is not None
    assert [phase["status"] for phase in snapshot["phases"]] == [
        "completed",
        "running",
    ]

    code = main(
        ["status", "--repo", str(repo), "--run", result.run_id, "--format", "json"]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert [phase["id"] for phase in payload["phases"]] == ["P1", "P2"]
    assert [phase["status"] for phase in payload["phases"]] == [
        "completed",
        "running",
    ]
    assert payload["phase"]["id"] == "P2"

    markdown = render_markdown(state, ledger)
    assert "| P1 Core | completed |" in markdown
    assert "| P2 Docs | running |" in markdown

    report = paths.report.read_text(encoding="utf-8")
    assert "| P1 Core | completed |" in report
    assert "| P2 Docs | running |" in report
    assert "- phase P1: completed" in report
    assert "- phase P2: started" in report

    view = WakerViewModel.from_paths(paths)
    assert view.phase_id == "P2"
    assert view.phase_completed == ["P1"]
    from rich.console import Console

    console = Console(width=120, record=True, force_terminal=True)
    console.print(build_cyber_deck(view, compact=False, frame=0, fx=False))
    deck = console.export_text()
    assert "PHASE 2/2" in deck
    assert "Docs" in deck
    assert "DONE: P1" in deck
