from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from conftest import exists_cmd, fake_agent, py

from waker.engine import Engine, EngineConfig
from waker.engine_support import DEFAULT_TEST_CONFIG_GLOBS
from waker.models import Diagnosis, PhaseSpec, Task
from waker.state import (
    CheckpointError,
    CheckpointResult,
    RunPaths,
    RunState,
    git_head,
)


def labels(repo: Path, run_id: str) -> list[str]:
    path = RunPaths(repo, run_id).events
    found: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if record.get("t") == "diagnose":
            found.append(record["label"])
    return found


def events(repo: Path, run_id: str) -> list[dict]:
    path = RunPaths(repo, run_id).events
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def phase_events(repo: Path, run_id: str) -> list[dict]:
    return [
        record
        for record in events(repo, run_id)
        if record.get("t") in {"phase_started", "phase_completed"}
    ]


def config(repo: Path, tasks: list[Task], mode: str, **kwargs) -> EngineConfig:
    defaults = dict(
        max_kicks=3,
        turn_timeout=30.0,
        verify_timeout=30.0,
        freeze_after=10.0,
        alive_threshold=0.05,
        max_wall_clock=3600.0,
    )
    defaults.update(kwargs)
    return EngineConfig(
        repo=str(repo),
        tasks=tasks,
        agent_command=fake_agent(mode),
        test_command=exists_cmd("src/a.txt", "src/b.txt"),
        **defaults,
    )


def test_lazy_agent_is_kicked_until_done(repo: Path, tasks: list[Task]):
    result = Engine(config(repo, tasks, "lazy")).run()

    assert result.diagnosis is Diagnosis.DONE
    assert result.exit_code == 0
    assert result.kicks == 1
    assert labels(repo, result.run_id) == ["PARTIAL", "DONE"]


def test_liar_agent_never_gets_a_false_green(repo: Path, tasks: list[Task]):
    result = Engine(config(repo, tasks, "liar", max_kicks=2)).run()

    assert result.diagnosis is Diagnosis.BREAKER
    assert result.exit_code == 2
    assert "FALSE_DONE" in labels(repo, result.run_id)


def test_tamper_agent_is_reverted_and_never_wins(repo: Path, tasks: list[Task]):
    result = Engine(config(repo, tasks, "tamper", max_kicks=1)).run()

    assert result.diagnosis is Diagnosis.BREAKER
    assert "TAMPER" in labels(repo, result.run_id)
    assert any(record.get("t") == "tamper_revert" for record in events(repo, result.run_id))
    # The exam must be restored even on the final (terminal) turn.
    restored = (repo / "tests" / "test_all.py").read_text(encoding="utf-8")
    assert "assert False" in restored


def test_test_config_tamper_is_reverted(repo: Path, tasks: list[Task]):
    result = Engine(config(repo, tasks, "config_tamper", max_kicks=1)).run()

    assert result.diagnosis is Diagnosis.BREAKER
    assert "TAMPER" in labels(repo, result.run_id)
    assert not (repo / "pyproject.toml").exists()
    assert not (repo / "conftest.py").exists()
    assert not (repo / "sitecustomize.py").exists()
    revert = next(
        record
        for record in events(repo, result.run_id)
        if record.get("t") == "tamper_revert"
    )
    assert "pyproject.toml" in revert["files"]
    assert "conftest.py" in revert["files"]
    assert "sitecustomize.py" in revert["files"]


def test_prepare_hashes_test_config(repo: Path, tasks: list[Task]):
    state = Engine(config(repo, tasks, "good")).prepare()

    assert state.test_config_globs == DEFAULT_TEST_CONFIG_GLOBS
    assert state.baseline_test_config_hash


def test_legacy_state_without_test_config_fields_loads(tmp_path: Path):
    path = tmp_path / "run.json"
    path.write_text(
        json.dumps(
            {
                "run_id": "legacy",
                "repo": str(tmp_path),
                "prompt": "",
                "agent_command": "true",
                "test_command": None,
                "baseline_commit": "",
                "baseline_test_hash": "",
                "test_globs": [],
                "started_at": "now",
                "tasks": [],
                "session_id": "ses_legacy",
            }
        ),
        encoding="utf-8",
    )

    state = RunState.load(path)
    assert state.test_config_globs == []
    assert state.baseline_test_config_hash == ""


def test_prepare_dirty_tree_auto_checkpoint(repo: Path, tasks: list[Task]):
    (repo / "uncommitted.txt").write_text("work", encoding="utf-8")
    before = git_head(repo)

    state = Engine(config(repo, tasks, "good")).prepare()
    after = git_head(repo)

    assert after != before
    records = [
        json.loads(line)
        for line in RunPaths(repo, state.run_id).events.read_text(
            encoding="utf-8"
        ).splitlines()
    ]
    checkpoint = next(
        record for record in records if record.get("t") == "checkpoint"
    )
    assert checkpoint["context"] == "prepare"
    assert checkpoint["changed"] is True


def test_checkpoint_off_does_not_commit(repo: Path, tasks: list[Task]):
    (repo / "uncommitted.txt").write_text("work", encoding="utf-8")
    before = git_head(repo)

    state = Engine(config(repo, tasks, "good", checkpoint_mode="off")).prepare()
    after = git_head(repo)

    assert after == before
    records = [
        json.loads(line)
        for line in RunPaths(repo, state.run_id).events.read_text(
            encoding="utf-8"
        ).splitlines()
    ]
    skipped = next(
        record
        for record in records
        if record.get("t") == "checkpoint_skipped"
    )
    assert skipped["context"] == "prepare"


def test_checkpoint_required_fails_closed(
    repo: Path, tasks: list[Task], monkeypatch
):
    (repo / "uncommitted.txt").write_text("work", encoding="utf-8")
    monkeypatch.setattr(
        "waker.engine_support.checkpoint_result",
        lambda *_args, **_kwargs: CheckpointResult(
            None, True, "commit denied by hook"
        ),
    )

    with pytest.raises(CheckpointError, match="commit denied"):
        Engine(
            config(repo, tasks, "good", checkpoint_mode="required")
        ).prepare()


def test_checkpoint_error_is_visible(
    repo: Path, tasks: list[Task], monkeypatch, capsys
):
    (repo / "uncommitted.txt").write_text("work", encoding="utf-8")
    monkeypatch.setattr(
        "waker.engine_support.checkpoint_result",
        lambda *_args, **_kwargs: CheckpointResult(
            None, True, "commit denied by hook"
        ),
    )

    state = Engine(config(repo, tasks, "good")).prepare()
    records = [
        json.loads(line)
        for line in RunPaths(repo, state.run_id).events.read_text(
            encoding="utf-8"
        ).splitlines()
    ]
    error = next(
        record for record in records if record.get("t") == "checkpoint_error"
    )
    assert "commit denied" in error["error"]
    assert "checkpoint failed" in capsys.readouterr().err


def test_checkpoint_required_fails_closed_on_kick(
    repo: Path, tasks: list[Task], monkeypatch
):
    engine = Engine(config(repo, tasks, "lazy", checkpoint_mode="required"))
    engine.prepare()
    monkeypatch.setattr(
        "waker.engine_support.checkpoint_result",
        lambda *_args, **_kwargs: CheckpointResult(
            None, True, "commit denied by hook"
        ),
    )

    result = engine.run()

    assert result.diagnosis is Diagnosis.BREAKER
    assert result.exit_code == 2


def test_tamper_restore_works_with_checkpoint_off(
    repo: Path, tasks: list[Task]
):
    result = Engine(
        config(
            repo,
            tasks,
            "tamper",
            max_kicks=1,
            checkpoint_mode="off",
        )
    ).run()

    assert result.diagnosis is Diagnosis.BREAKER
    restored = (repo / "tests" / "test_all.py").read_text(encoding="utf-8")
    assert "assert False" in restored


def test_frozen_agent_is_detected(repo: Path, tasks: list[Task]):
    result = Engine(
        config(repo, tasks, "freeze", max_kicks=1, turn_timeout=0.4, freeze_after=0.1)
    ).run()

    assert result.diagnosis is Diagnosis.BREAKER
    assert "FROZEN" in labels(repo, result.run_id)


def test_phase_elapsed_for_includes_active_phase_clock():
    state = RunState(
        run_id="phase-time",
        repo=".",
        prompt="",
        agent_command="true",
        test_command=None,
        baseline_commit="",
        baseline_test_hash="",
        test_globs=[],
        started_at="now",
        tasks=[],
        session_id="ses_phase",
        phase_id="P1",
        phase_started_ts=100.0,
        phase_elapsed={"P1": 5.0, "P2": 7.0},
    )
    assert state.phase_elapsed_for("P1", now=110.0) == 15.0
    assert state.phase_elapsed_for("P2", now=110.0) == 7.0


def test_phase_elapsed_for_uses_started_at_map_when_legacy_clock_is_missing():
    state = RunState(
        run_id="phase-map",
        repo=".",
        prompt="",
        agent_command="true",
        test_command=None,
        baseline_commit="",
        baseline_test_hash="",
        test_globs=[],
        started_at="now",
        tasks=[],
        session_id="ses_phase",
        phase_id="P1",
        phase_status="running",
        phase_statuses={"P1": "running"},
        phase_started_at={"P1": 100.0},
        phase_elapsed={"P1": 5.0},
    )
    assert state.phase_elapsed_for("P1", now=110.0) == 15.0


def test_prepare_initializes_all_phase_statuses(repo: Path, tasks: list[Task]):
    tasks[0].phase = "P1"
    tasks[1].phase = "P2"
    phases = [PhaseSpec("P1", "Core", "1h"), PhaseSpec("P2", "Docs", "1h")]

    state = Engine(config(repo, tasks, "lazy", phases=phases)).prepare()

    assert state.phase_id == "P1"
    assert state.phase_status == "running"
    assert state.phase_statuses == {"P1": "running", "P2": "pending"}
    assert state.phase_started_at == {"P1": state.phase_started_ts}
    assert state.phase_completed_at == {}


def test_phase_completion_survives_transition(repo: Path, tasks: list[Task]):
    tasks[0].phase = "P1"
    tasks[1].phase = "P2"
    phases = [PhaseSpec("P1", "Core", "1h"), PhaseSpec("P2", "Docs", "1h")]

    result = Engine(
        config(repo, tasks, "lazy", max_kicks=0, phases=phases)
    ).run()

    assert result.diagnosis is Diagnosis.BREAKER
    state = RunState.load(RunPaths(repo, result.run_id).state)
    assert state.phase_id == "P2"
    assert state.phase_status == "running"
    assert state.phase_statuses == {"P1": "completed", "P2": "running"}
    assert "P1" in state.phase_completed_at
    assert "P1" in state.phase_started_at
    assert "P2" in state.phase_started_at
    assert "P2" not in state.phase_completed_at


def test_two_phase_run_keeps_both_completed_phases(repo: Path, tasks: list[Task]):
    tasks[0].phase = "P1"
    tasks[1].phase = "P2"
    phases = [PhaseSpec("P1", "Core", "1h"), PhaseSpec("P2", "Docs", "1h")]

    result = Engine(config(repo, tasks, "lazy", phases=phases)).run()

    assert result.diagnosis is Diagnosis.DONE
    state = RunState.load(RunPaths(repo, result.run_id).state)
    assert state.phase_status == "completed"
    assert state.phase_statuses == {"P1": "completed", "P2": "completed"}
    assert set(state.phase_completed_at) == {"P1", "P2"}
    assert state.phase_completed_at["P1"] <= state.phase_started_at["P2"]
    assert state.phase_elapsed["P1"] >= 0
    assert state.phase_elapsed["P2"] >= 0
    report = RunPaths(repo, result.run_id).report.read_text(encoding="utf-8")
    assert "| P1 Core | completed |" in report
    assert "| P2 Docs | completed |" in report
    assert "- phase P1: completed" in report
    assert "- phase P2: completed" in report


def test_finish_done_requires_current_phase_tasks_to_be_done(repo: Path, tasks: list[Task]):
    tasks[1].phase = "P2"
    phases = [PhaseSpec("P2", "Docs", "1h")]
    engine = Engine(config(repo, tasks, "lazy", phases=phases))
    state = engine.prepare()

    engine._finish(state, Diagnosis.DONE, time.time())

    saved = RunState.load(RunPaths(repo, state.run_id).state)
    assert saved.phase_statuses["P2"] == "running"
    assert "P2" not in saved.phase_completed_at


def test_phase_prompts_include_current_and_completed_context(repo: Path, tasks: list[Task]):
    tasks[0].phase = "P1"
    tasks[1].phase = "P2"
    phases = [PhaseSpec("P1", "Core", "1h"), PhaseSpec("P2", "Docs", "2h")]
    result = Engine(config(repo, tasks, "lazy", phases=phases)).run()

    assert result.diagnosis is Diagnosis.DONE
    paths = RunPaths(repo, result.run_id)
    initial = paths.kick_prompt(0).read_text(encoding="utf-8")
    wake = paths.kick_prompt(1).read_text(encoding="utf-8")

    assert "CURRENT PHASE: P1 - Core" in initial
    assert "PHASE BUDGET: 1h" in initial
    assert "PHASE SCOPE TASKS: T1" in initial
    assert "Do not start next phase work" in initial
    assert "- T2:" not in initial

    assert "PHASE: P2 - Docs (running)" in wake
    assert "COMPLETED PHASES: P1 (T1)" in wake
    assert "REMAINING:" in wake
    assert "PENDING IN CURRENT PHASE: T2" in wake
    assert "Do not start next phase work" in wake
    assert "- T1:" not in wake


def test_phase_lifecycle_events_are_ordered_and_unique(repo: Path, tasks: list[Task]):
    tasks[0].phase = "P1"
    tasks[1].phase = "P2"
    phases = [PhaseSpec("P1", "Core", "1h"), PhaseSpec("P2", "Docs", "2h")]

    result = Engine(config(repo, tasks, "lazy", phases=phases)).run()

    assert result.diagnosis is Diagnosis.DONE
    phase_log = phase_events(repo, result.run_id)
    assert [(record["t"], record["phase"]) for record in phase_log] == [
        ("phase_started", "P1"),
        ("phase_completed", "P1"),
        ("phase_started", "P2"),
        ("phase_completed", "P2"),
    ]
    assert all("at" in record for record in phase_log)
    started = [record for record in phase_log if record["t"] == "phase_started"]
    assert started[0]["budget"] == 3600
    assert started[1]["budget"] == 7200
    completed = [record for record in phase_log if record["t"] == "phase_completed"]
    assert completed[0]["tasks"] == ["T1"]
    assert completed[1]["tasks"] == ["T2"]
    assert all(record["elapsed"] >= 0 for record in completed)
    assert phase_log.index(completed[0]) < phase_log.index(started[1])


def test_phase_budget_timeout_stops_before_next_phase(repo: Path, tasks: list[Task]):
    for task in tasks:
        task.phase = "P1"
    phases = [
        PhaseSpec("P1", "Core", "0.001s"),
        PhaseSpec("P2", "Docs", "1h"),
    ]
    result = Engine(
        config(repo, tasks, "lazy", max_kicks=3, phases=phases)
    ).run()

    assert result.diagnosis is Diagnosis.TIMEOUT
    assert result.exit_code == 7
    assert "TIMEOUT" in labels(repo, result.run_id)
    state = RunState.load(RunPaths(repo, result.run_id).state)
    assert state.phase_id == "P1"
    assert state.phase_status == "timeout"
    assert state.phase_statuses["P1"] == "timeout"
    assert "P1" not in state.phase_completed_at
    assert "T2" in (state.phase_timeout_reason or "")
    timeout_event = next(
        record for record in events(repo, result.run_id) if record.get("t") == "phase_timeout"
    )
    assert timeout_event["phase"] == "P1"
    assert "T2" in timeout_event["unfinished"]
    phase_log = phase_events(repo, result.run_id)
    assert [(record["t"], record["phase"]) for record in phase_log] == [
        ("phase_started", "P1"),
    ]
    assert not any(record["t"] == "phase_completed" for record in phase_log)
    assert not any(
        record.get("t") == "turn_start" and record.get("kick") == 1
        for record in events(repo, result.run_id)
    )


def test_phase_budget_warning_is_emitted_and_injected(repo: Path, tasks: list[Task]):
    for task in tasks:
        task.phase = "P1"
    phases = [PhaseSpec("P1", "Core", "100s")]
    engine = Engine(config(repo, tasks, "lazy", max_kicks=2, phases=phases))
    engine.prepare()
    assert engine.state is not None
    engine.state.phase_started_ts = time.time() - 85
    result = engine.run()

    assert result.diagnosis is Diagnosis.DONE
    warnings = [
        record for record in events(repo, result.run_id) if record.get("t") == "budget_warning"
    ]
    assert warnings
    assert warnings[0]["phase"] == "P1"
    prompt = RunPaths(repo, result.run_id).kick_prompt(1).read_text(encoding="utf-8")
    assert prompt.count("PHASE BUDGET WARNING") == 1


def test_resume_extend_reopens_timed_out_phase(repo: Path, tasks: list[Task]):
    for task in tasks:
        task.phase = "P1"
    phases = [
        PhaseSpec("P1", "Core", "0.001s"),
        PhaseSpec("P2", "Docs", "1h"),
    ]
    first = Engine(config(repo, tasks, "lazy", max_kicks=3, phases=phases)).run()
    assert first.diagnosis is Diagnosis.TIMEOUT
    before = RunState.load(RunPaths(repo, first.run_id).state)
    contract_hash = before.contract_hash
    assert before.phase_statuses["P1"] == "timeout"
    assert "P1" not in before.phase_completed_at
    old_budget = next(
        phase.budget_seconds for phase in phases if phase.id == "P1"
    )
    old_wall = before.max_wall_clock

    resumed = Engine.from_run(repo, first.run_id, extend_seconds=10)
    assert resumed.state is not None
    assert resumed.state.phase_statuses["P1"] == "running"
    assert "P1" not in resumed.state.phase_completed_at
    second = resumed.run()

    assert second.diagnosis is Diagnosis.DONE
    state = RunState.load(RunPaths(repo, first.run_id).state)
    assert state.phase_status == "completed"
    assert state.phase_statuses["P1"] == "completed"
    assert "P1" in state.phase_completed_at
    assert state.contract_hash == contract_hash
    assert state.max_wall_clock == old_wall + 10
    phase = next(item for item in state.phases if item["id"] == "P1")
    assert phase["budget"] == f"{old_budget + 10:.3f}s"
    assert state.phase_elapsed["P1"] > old_budget
    extended = next(
        record for record in events(repo, first.run_id) if record.get("t") == "budget_extended"
    )
    assert extended["phase"] == "P1"
    assert extended["extend_seconds"] == 10
    assert extended["approved_by"] == "user"
    phase_log = phase_events(repo, first.run_id)
    p1_started = [
        record
        for record in phase_log
        if record["t"] == "phase_started" and record["phase"] == "P1"
    ]
    p1_completed = [
        record
        for record in phase_log
        if record["t"] == "phase_completed" and record["phase"] == "P1"
    ]
    assert len(p1_started) == 1
    assert len(p1_completed) == 1


def test_turn_timeout_is_reported_as_timeout(repo: Path, tasks: list[Task]):
    result = Engine(
        config(
            repo,
            tasks,
            "freeze",
            max_kicks=1,
            turn_timeout=0.3,
            freeze_after=10.0,
            freeze_probe=False,
        )
    ).run()

    assert result.diagnosis is Diagnosis.TIMEOUT
    assert result.exit_code == 7
    assert "TIMEOUT" in labels(repo, result.run_id)
    turn_end = next(
        record for record in events(repo, result.run_id) if record.get("t") == "turn_end"
    )
    assert turn_end["timed_out"] is True
    assert turn_end["turn_timeout"] == 0.3


def test_blocked_agent_stops_without_burning_kicks(repo: Path, tasks: list[Task]):
    result = Engine(config(repo, tasks, "blocked")).run()

    assert result.diagnosis is Diagnosis.BLOCKED
    assert result.exit_code == 3
    assert result.kicks == 0


def test_good_agent_finishes_in_one_turn(repo: Path, tasks: list[Task]):
    result = Engine(config(repo, tasks, "good")).run()

    assert result.diagnosis is Diagnosis.DONE
    assert result.kicks == 0
    path = RunPaths(repo, result.run_id)
    assert path.report.exists()
    assert (path.root / "kick-0" / "prompt.txt").exists()
    assert (path.root / "kick-0" / "result.json").exists()


def test_tampered_contract_blocks_the_run(tmp_path: Path):
    from waker import planner

    repo = tmp_path / "r"
    repo.mkdir()
    contract = repo / "tasks.yaml"
    contract.write_text(
        "tasks:\n"
        "  - id: T1\n"
        "    desc: x\n"
        "    scope: [\"src/**\"]\n"
        "    verify: \"true\"\n",
        encoding="utf-8",
    )
    tasks = planner.load_tasks(contract)
    issues = planner.lint_tasks(tasks)
    assert planner.has_errors(issues)


def test_contract_tamper_is_terminal(repo: Path, tasks: list[Task]):
    from waker.planner import PlanBundle, write_tasks

    contract = repo / "tasks.yaml"
    write_tasks(contract, PlanBundle(tasks=tasks))
    engine = Engine(
        config(repo, tasks, "good", contract_path=str(contract))
    )
    state = engine.prepare()

    contract.write_text(
        contract.read_text(encoding="utf-8") + "\n# changed\n",
        encoding="utf-8",
    )
    result = engine.run()

    assert result.diagnosis is Diagnosis.CONTRACT_TAMPER
    assert result.exit_code == 8
    saved = RunState.load(RunPaths(repo, result.run_id).state)
    assert saved.diagnosis == "CONTRACT_TAMPER"
    report = RunPaths(repo, result.run_id).report.read_text(encoding="utf-8")
    assert "CONTRACT_TAMPER" in report
    assert state.contract_hash


def test_prompt_only_run_has_no_contract_tamper(
    repo: Path, tasks: list[Task]
):
    result = Engine(config(repo, tasks, "good")).run()

    assert result.diagnosis is Diagnosis.DONE
    report = RunPaths(repo, result.run_id).report.read_text(encoding="utf-8")
    assert "CONTRACT_TAMPER" not in report


def test_verify_cache_avoids_rerunning_unchanged_tasks(repo: Path):
    t1 = Task(
        id="T1",
        desc="write a",
        scope=["src/a.txt"],
        verify=py(
            "import os,sys; open('calls_t1.txt','a').write('x'); "
            "sys.exit(0 if os.path.exists('src/a.txt') else 1)"
        ),
    )
    t2 = Task(
        id="T2",
        desc="write b",
        scope=["src/b.txt"],
        verify=py(
            "import os,sys; open('calls_t2.txt','a').write('x'); "
            "sys.exit(0 if os.path.exists('src/b.txt') else 1)"
        ),
    )
    config = EngineConfig(
        repo=str(repo),
        tasks=[t1, t2],
        agent_command=fake_agent("lazy"),
        test_command=exists_cmd("src/a.txt", "src/b.txt"),
        max_kicks=3,
        turn_timeout=30,
        verify_timeout=30,
        freeze_probe=False,
    )
    result = Engine(config).run()

    assert result.diagnosis is Diagnosis.DONE
    assert len((repo / "calls_t1.txt").read_text(encoding="utf-8")) == 1
    assert len((repo / "calls_t2.txt").read_text(encoding="utf-8")) == 1


def test_full_suite_is_skipped_until_candidate(repo: Path):
    suite = repo / "suite.txt"
    test_command = py(
        "import os,sys; open('suite.txt','a').write('x'); "
        "sys.exit(0 if os.path.exists('src/a.txt') and os.path.exists('src/b.txt') else 1)"
    )
    tasks = [
        Task(id="T1", desc="write a", scope=["src/a.txt"], verify=exists_cmd("src/a.txt")),
        Task(id="T2", desc="write b", scope=["src/b.txt"], verify=exists_cmd("src/b.txt")),
    ]
    config = EngineConfig(
        repo=str(repo),
        tasks=tasks,
        agent_command=fake_agent("lazy"),
        test_command=test_command,
        max_kicks=3,
        turn_timeout=30,
        verify_timeout=30,
        freeze_probe=False,
    )
    result = Engine(config).run()

    assert result.diagnosis is Diagnosis.DONE
    # one baseline run at prepare + one at the candidate-DONE boundary
    assert len(suite.read_text(encoding="utf-8")) == 2
    kick0 = json.loads(
        (RunPaths(repo, result.run_id).root / "kick-0" / "result.json").read_text(
            encoding="utf-8"
        )
    )
    assert kick0["test_skipped"] is True
