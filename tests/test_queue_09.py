from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from waker import queue as queue_store
from waker.cli import main
from waker.queue import (
    QueueJobState,
    acquire_queue_lock,
    load_events,
    load_queue_state,
    queue_paths,
    read_queue_lock,
)
from waker.state import (
    RunPaths,
    RunState,
    acquire_repo_lock,
    repo_lock_info,
    utcnow,
)

GOOD_TASKS = """profile: overnight
phases:
  - id: P1
    name: Plan
    budget: 15m
  - id: P2
    name: Build
    budget: 20m
tasks:
  - id: T1
    desc: first
    phase: P1
    scope: ["src/a.txt"]
    verify: "pytest tests/test_all.py -q"
  - id: T2
    desc: second
    phase: P2
    scope: ["src/b.txt"]
    verify: "pytest tests/test_all.py -q"
"""


def prepare_repo_files(repo: Path) -> None:
    (repo / "src" / "a.txt").write_text("x\n", encoding="utf-8")
    (repo / "src" / "b.txt").write_text("x\n", encoding="utf-8")
    (repo / "contracts").mkdir(exist_ok=True)
    (repo / "contracts" / "good.yaml").write_text(GOOD_TASKS, encoding="utf-8")


def setup_queue(
    repo: Path,
    tmp_path: Path,
    jobs: list[dict],
    *,
    settings: dict | None = None,
    arm: bool = True,
) -> None:
    prepare_repo_files(repo)
    plan = tmp_path / "plan.yaml"
    plan.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "settings": settings
                or {
                    "adapter": "generic",
                    "poll_interval_sec": 0.01,
                },
                "jobs": jobs,
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    assert main(["queue", "import", "--repo", str(repo), "--file", str(plan)]) == 0
    assert main(["queue", "prepare", "--repo", str(repo), "--all"]) == 0
    if arm:
        assert main(["queue", "arm", "--repo", str(repo), "--all"]) == 0


def write_run_json(
    repo: Path,
    run_id: str,
    *,
    status: str = "DONE",
    diagnosis: str | None = "DONE",
    ended_ts: float | None = None,
    cost_usd: float = 0.0,
    kicks: int = 0,
    tokens: int | None = None,
) -> None:
    run_dir = repo / ".waker" / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    if ended_ts is None and status == "DONE":
        ended_ts = time.time()
    payload = {
        "run_id": run_id,
        "status": status,
        "diagnosis": diagnosis,
        "ended_ts": ended_ts,
        "cost_usd": cost_usd,
        "kicks": kicks,
        "phase_statuses": {},
    }
    if tokens is not None:
        payload["tokens"] = tokens
    (run_dir / "run.json").write_text(json.dumps(payload), encoding="utf-8")


def recording_spawn(outcomes: list[dict], calls: list[dict], on_call=None):
    def spawn(repo_arg, run_args, run_id, *, env_extra=None):
        calls.append(
            {
                "repo": Path(repo_arg),
                "run_args": list(run_args),
                "run_id": run_id,
                "env_extra": dict(env_extra or {}),
            }
        )
        if on_call is not None:
            on_call(len(calls), repo_arg, run_id)
        outcome = outcomes.pop(0)
        write_run_json(
            repo_arg,
            run_id,
            status=outcome.get("status", "DONE"),
            diagnosis=outcome.get("diagnosis", "DONE"),
            ended_ts=outcome.get("ended_ts", time.time()),
            cost_usd=outcome.get("cost_usd", 0.0),
            kicks=outcome.get("kicks", 0),
            tokens=outcome.get("tokens"),
        )
        return {"pid": os.getpid(), "run_id": run_id, "log": "log", "argv": []}

    return spawn


def flag_value(run_args: list[str], flag: str) -> str:
    return run_args[run_args.index(flag) + 1]


class Clock:
    def __init__(self, year: int, month: int, day: int, hour: int, minute: int):
        self.now = datetime(year, month, day, hour, minute).timestamp()

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_valid_run(repo: Path, run_id: str, status: str = "running") -> RunPaths:
    paths = RunPaths(repo, run_id)
    paths.root.mkdir(parents=True, exist_ok=True)
    RunState(
        run_id=run_id,
        repo=str(repo),
        prompt="",
        agent_command="",
        test_command=None,
        baseline_commit="",
        baseline_test_hash="",
        test_globs=[],
        started_at=utcnow(),
        tasks=[],
        session_id="",
        status=status,
    ).save(paths.state)
    return paths


# ---------------------------------------------------------------------------
# Budget clamp
# ---------------------------------------------------------------------------


def test_budget_clamp_job_cap_and_total_cost(repo: Path, tmp_path: Path):
    setup_queue(
        repo,
        tmp_path,
        [
            {"id": "j1", "tasks_file": "contracts/good.yaml", "max_cost_usd": 1.0},
            {"id": "j2", "tasks_file": "contracts/good.yaml", "max_cost_usd": 1.0},
            {"id": "j3", "tasks_file": "contracts/good.yaml"},
        ],
        settings={
            "adapter": "generic",
            "poll_interval_sec": 0.01,
            "max_total_cost_usd": 1.0,
        },
    )
    calls: list[dict] = []
    state = queue_store.run_queue(
        repo,
        spawn=recording_spawn(
            [
                {"cost_usd": 0.9},
                {"cost_usd": 0.2},
                {"cost_usd": 0.0},
            ],
            calls,
        ),
        sleep_fn=lambda _seconds: None,
    )
    assert len(calls) == 2
    assert flag_value(calls[0]["run_args"], "--max-cost") == "1.0"
    assert flag_value(calls[1]["run_args"], "--max-cost") == "0.1"
    assert state.jobs["j1"].effective_max_cost == 1.0
    assert state.jobs["j2"].effective_max_cost == 0.1
    assert state.jobs["j1"].cost_usd == 0.9
    assert state.jobs["j2"].cost_usd == 0.2
    assert state.total_cost_usd == 1.1
    assert state.jobs["j2"].status == "done"
    assert state.jobs["j3"].status == "armed"
    assert state.status == "paused"
    assert state.pause_reason == "budget_exhausted"
    events = load_events(repo)
    assert any(event.get("event") == "queue.budget_exhausted" for event in events)
    report = (queue_paths(repo).report_file).read_text(encoding="utf-8")
    assert "budget_exhausted" in report
    assert "$0.1000" in report
    assert "j3" in report


def test_budget_clamp_unlimited_job_with_remaining(repo: Path, tmp_path: Path):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
        settings={
            "adapter": "generic",
            "poll_interval_sec": 0.01,
            "max_total_cost_usd": 1.0,
        },
    )
    state = load_queue_state(repo)
    assert state is not None
    state.total_cost_usd = 0.9
    queue_store.save_queue_state(repo, state)
    calls: list[dict] = []
    final = queue_store.run_queue(
        repo,
        spawn=recording_spawn([{"cost_usd": 0.05}], calls),
        sleep_fn=lambda _seconds: None,
    )
    assert len(calls) == 1
    assert flag_value(calls[0]["run_args"], "--max-cost") == "0.1"
    assert final.jobs["j1"].effective_max_cost == 0.1
    assert final.total_cost_usd == 0.95
    assert final.status == "completed"


def test_budget_exhausted_blocks_before_start(repo: Path, tmp_path: Path):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
        settings={
            "adapter": "generic",
            "poll_interval_sec": 0.01,
            "max_total_cost_usd": 0.5,
        },
    )
    state = load_queue_state(repo)
    assert state is not None
    state.total_cost_usd = 0.5
    queue_store.save_queue_state(repo, state)
    calls: list[dict] = []
    final = queue_store.run_queue(
        repo,
        spawn=recording_spawn([{"cost_usd": 0.1}], calls),
        sleep_fn=lambda _seconds: None,
    )
    assert calls == []
    assert final.status == "paused"
    assert final.pause_reason == "budget_exhausted"
    assert final.jobs["j1"].status == "armed"
    assert any(
        event.get("event") == "queue.budget_exhausted"
        for event in load_events(repo)
    )


def test_max_jobs_per_night_pauses_max_jobs_reached(
    repo: Path, tmp_path: Path
):
    setup_queue(
        repo,
        tmp_path,
        [
            {"id": "j1", "tasks_file": "contracts/good.yaml"},
            {"id": "j2", "tasks_file": "contracts/good.yaml"},
            {"id": "j3", "tasks_file": "contracts/good.yaml"},
        ],
        settings={
            "adapter": "generic",
            "poll_interval_sec": 0.01,
            "max_jobs_per_night": 1,
        },
    )
    calls: list[dict] = []
    state = queue_store.run_queue(
        repo,
        spawn=recording_spawn([{"cost_usd": 0.1}, {"cost_usd": 0.1}], calls),
        sleep_fn=lambda _seconds: None,
    )
    assert len(calls) == 1
    assert state.jobs["j1"].status == "done"
    assert state.jobs["j2"].status == "armed"
    assert state.jobs["j3"].status == "armed"
    assert state.status == "paused"
    assert state.pause_reason == "max_jobs_reached"
    assert any(
        event.get("event") == "queue.paused"
        and event.get("reason") == "max_jobs_reached"
        for event in load_events(repo)
    )


# ---------------------------------------------------------------------------
# Manifest freeze guard
# ---------------------------------------------------------------------------


def test_spec_changed_mid_run_uses_manifest(
    repo: Path, tmp_path: Path
):
    setup_queue(
        repo,
        tmp_path,
        [
            {"id": "j1", "tasks_file": "contracts/good.yaml"},
            {"id": "j2", "tasks_file": "contracts/good.yaml"},
        ],
    )
    calls: list[dict] = []

    def mutate(_index, repo_arg, _run_id):
        spec_path = Path(repo_arg) / ".waker" / "queue.yaml"
        data = yaml.safe_load(spec_path.read_text(encoding="utf-8"))
        data["jobs"][0]["title"] = "changed title"
        extra = dict(data["jobs"][0])
        extra["id"] = "j3"
        extra["title"] = "intruder"
        data["jobs"].append(extra)
        spec_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    state = queue_store.run_queue(
        repo,
        spawn=recording_spawn(
            [{"cost_usd": 0.1}, {"cost_usd": 0.1}], calls, on_call=mutate
        ),
        sleep_fn=lambda _seconds: None,
    )
    assert state.status == "completed"
    assert [call["run_args"][call["run_args"].index("--tasks") + 1] for call in calls] == [
        str(queue_paths(repo).job_contract_file("j1")),
        str(queue_paths(repo).job_contract_file("j2")),
    ]
    assert state.jobs["j1"].status == "done"
    assert state.jobs["j2"].status == "done"
    assert "j3" not in state.jobs
    assert list(state.jobs) == ["j1", "j2"]
    events = load_events(repo)
    assert any(event.get("event") == "queue.spec_changed" for event in events)
    report = queue_paths(repo).report_file.read_text(encoding="utf-8")
    assert "WARNING" in report
    assert "changed after arm" in report


def test_manifest_spec_hash_mismatch_blocks(repo: Path, tmp_path: Path):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    manifest = queue_paths(repo).manifest_file
    manifest.write_text(
        manifest.read_text(encoding="utf-8") + "# tampered\n", encoding="utf-8"
    )
    calls: list[dict] = []
    state = queue_store.run_queue(
        repo,
        spawn=recording_spawn([{"cost_usd": 0.1}], calls),
        sleep_fn=lambda _seconds: None,
    )
    assert calls == []
    assert state.status == "paused"
    assert state.pause_reason == "manifest_mismatch"
    assert state.jobs["j1"].status == "armed"
    events = load_events(repo)
    assert any(
        event.get("event") == "queue.manifest_invalid"
        and event.get("reason") == "manifest_mismatch"
        for event in events
    )


def test_manifest_missing_blocks(repo: Path, tmp_path: Path):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    queue_paths(repo).manifest_file.unlink()
    calls: list[dict] = []
    state = queue_store.run_queue(
        repo,
        spawn=recording_spawn([{"cost_usd": 0.1}], calls),
        sleep_fn=lambda _seconds: None,
    )
    assert calls == []
    assert state.status == "paused"
    assert state.pause_reason == "manifest_missing"
    assert any(
        event.get("event") == "queue.paused"
        and event.get("reason") == "manifest_missing"
        for event in load_events(repo)
    )


def test_manifest_deleted_mid_run_blocks_next_job(
    repo: Path, tmp_path: Path
):
    setup_queue(
        repo,
        tmp_path,
        [
            {"id": "j1", "tasks_file": "contracts/good.yaml"},
            {"id": "j2", "tasks_file": "contracts/good.yaml"},
        ],
    )
    calls: list[dict] = []

    def delete_manifest(_index, repo_arg, _run_id):
        (Path(repo_arg) / ".waker" / "queue" / "manifest.yaml").unlink()

    state = queue_store.run_queue(
        repo,
        spawn=recording_spawn(
            [{"cost_usd": 0.1}], calls, on_call=delete_manifest
        ),
        sleep_fn=lambda _seconds: None,
    )
    assert len(calls) == 1
    assert state.status == "paused"
    assert state.pause_reason == "manifest_missing"
    assert state.jobs["j1"].status == "done"
    assert state.jobs["j2"].status == "armed"


# ---------------------------------------------------------------------------
# Window / multi-night
# ---------------------------------------------------------------------------


def test_invalid_window_and_profile_validation(repo: Path, tmp_path: Path):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    calls: list[dict] = []
    with pytest.raises(ValueError, match="invalid window"):
        queue_store.run_queue(
            repo,
            window="25:00-07:00",
            spawn=recording_spawn([{}], calls),
            sleep_fn=lambda _s: None,
        )
    with pytest.raises(ValueError, match="unknown profile"):
        queue_store.run_queue(
            repo,
            profile="nope",
            spawn=recording_spawn([{}], calls),
            sleep_fn=lambda _s: None,
        )
    assert calls == []


def test_window_waiting_until_next_start_overnight(
    repo: Path, tmp_path: Path
):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
        settings={
            "adapter": "generic",
            "poll_interval_sec": 600,
            "window": "23:00-07:00",
        },
    )
    clock = Clock(2026, 12, 18, 22, 0)
    calls: list[dict] = []

    def on_call(_index, _repo, _run_id):
        assert clock() >= datetime(2026, 12, 18, 23, 0).timestamp()

    state = queue_store.run_queue(
        repo,
        spawn=recording_spawn([{"cost_usd": 0.1}], calls, on_call=on_call),
        sleep_fn=clock.advance,
        now_fn=clock,
    )
    assert state.status == "completed"
    assert state.window == {"start": "23:00", "end": "07:00"}
    assert state.jobs["j1"].status == "done"
    assert len(calls) == 1
    events = load_events(repo)
    assert any(event.get("event") == "queue.waiting_window" for event in events)


def test_window_overnight_inside_after_midnight_runs_immediately(
    repo: Path, tmp_path: Path
):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
        settings={"adapter": "generic", "poll_interval_sec": 0.01},
    )
    clock = Clock(2026, 12, 18, 1, 0)
    calls: list[dict] = []
    state = queue_store.run_queue(
        repo,
        window="23:00-07:00",
        now_fn=clock,
        sleep_fn=clock.advance,
        spawn=recording_spawn([{"cost_usd": 0.1}], calls),
    )
    assert state.status == "completed"
    assert state.jobs["j1"].status == "done"
    assert not any(
        event.get("event") == "queue.waiting_window"
        for event in load_events(repo)
    )


def test_window_ends_after_job_pauses_and_next_night_resumes(
    repo: Path, tmp_path: Path
):
    setup_queue(
        repo,
        tmp_path,
        [
            {"id": "j1", "tasks_file": "contracts/good.yaml"},
            {"id": "j2", "tasks_file": "contracts/good.yaml"},
        ],
        settings={
            "adapter": "generic",
            "poll_interval_sec": 0.01,
            "window": "23:00-07:00",
        },
    )
    clock = Clock(2026, 12, 18, 6, 50)

    def advance_clock(_index, _repo, _run_id):
        clock.advance(900)  # 06:50 -> 07:05

    calls: list[dict] = []
    state = queue_store.run_queue(
        repo,
        now_fn=clock,
        sleep_fn=clock.advance,
        spawn=recording_spawn([{"cost_usd": 0.2}], calls, on_call=advance_clock),
    )
    assert len(calls) == 1
    assert state.jobs["j1"].status == "done"
    assert state.jobs["j2"].status == "armed"
    assert state.status == "paused"
    assert state.pause_reason == "window_ended"
    assert state.ended_at is not None
    events = load_events(repo)
    assert any(event.get("event") == "queue.window_ended" for event in events)
    report = queue_paths(repo).report_file.read_text(encoding="utf-8")
    assert "1 job(s) armed for the next night" in report

    # Next night: resume continues the remaining armed job.
    clock2 = Clock(2026, 12, 19, 23, 5)
    calls2: list[dict] = []
    final = queue_store.run_queue(
        repo,
        now_fn=clock2,
        sleep_fn=clock2.advance,
        spawn=recording_spawn([{"cost_usd": 0.1}], calls2),
    )
    assert len(calls2) == 1
    assert final.status == "completed"
    assert final.jobs["j1"].status == "done"
    assert final.jobs["j2"].status == "done"
    assert any(
        event.get("event") == "queue.resumed"
        and event.get("previous_status") == "paused"
        for event in load_events(repo)
    )


def test_window_now_flag_bypasses_window(repo: Path, tmp_path: Path):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
        settings={
            "adapter": "generic",
            "poll_interval_sec": 0.01,
            "window": "23:00-07:00",
        },
    )
    clock = Clock(2026, 12, 18, 12, 0)
    calls: list[dict] = []
    state = queue_store.run_queue(
        repo,
        bypass_window=True,
        now_fn=clock,
        sleep_fn=clock.advance,
        spawn=recording_spawn([{"cost_usd": 0.1}], calls),
    )
    assert state.status == "completed"
    assert len(calls) == 1
    assert not any(
        event.get("event") == "queue.waiting_window"
        for event in load_events(repo)
    )


def test_profile_override_and_invalid_window_give_clear_cli_error(
    repo: Path, tmp_path: Path, capsys
):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    calls: list[dict] = []
    queue_store.run_queue(
        repo,
        profile="medium",
        spawn=recording_spawn([{"cost_usd": 0.1}], calls),
        sleep_fn=lambda _s: None,
    )
    assert flag_value(calls[0]["run_args"], "--profile") == "medium"

    code = main(
        ["queue", "run", "--repo", str(repo), "--window", "bad-window"]
    )
    assert code == 2
    assert "invalid window" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Pause / stop / resume
# ---------------------------------------------------------------------------


def test_pause_without_daemon_and_resume(repo: Path, tmp_path: Path):
    setup_queue(
        repo,
        tmp_path,
        [
            {"id": "j1", "tasks_file": "contracts/good.yaml"},
            {"id": "j2", "tasks_file": "contracts/good.yaml"},
        ],
    )
    outcome, state = queue_store.request_queue_pause(repo)
    assert outcome == "paused"
    assert state.status == "paused"
    assert state.pause_reason == "manual"
    assert queue_paths(repo).report_file.exists()
    assert any(
        event.get("event") == "queue.paused"
        for event in load_events(repo)
    )

    calls: list[dict] = []
    final = queue_store.run_queue(
        repo,
        spawn=recording_spawn(
            [{"cost_usd": 0.1}, {"cost_usd": 0.1}], calls
        ),
        sleep_fn=lambda _s: None,
    )
    assert final.status == "completed"
    assert final.jobs["j1"].status == "done"
    assert final.jobs["j2"].status == "done"
    assert any(event.get("event") == "queue.resumed" for event in load_events(repo))


def test_pause_during_job_finishes_current_then_pauses(
    repo: Path, tmp_path: Path
):
    setup_queue(
        repo,
        tmp_path,
        [
            {"id": "j1", "tasks_file": "contracts/good.yaml"},
            {"id": "j2", "tasks_file": "contracts/good.yaml"},
        ],
    )
    calls: list[dict] = []
    current: dict[str, str] = {}

    def spawn(repo_arg, run_args, run_id, *, env_extra=None):
        calls.append({"run_args": list(run_args), "run_id": run_id})
        current["repo"] = str(repo_arg)
        current["run_id"] = run_id
        write_run_json(repo_arg, run_id, status="running", diagnosis=None, ended_ts=None)
        return {"pid": os.getpid(), "run_id": run_id, "log": "log", "argv": []}

    def sleep_step(_seconds: float) -> None:
        if not current:
            return
        if current.get("acted"):
            return
        current["acted"] = "yes"
        outcome, _state = queue_store.request_queue_pause(Path(current["repo"]))
        assert outcome == "requested"
        write_run_json(
            Path(current["repo"]), current["run_id"], status="DONE", diagnosis="DONE"
        )

    state = queue_store.run_queue(
        repo, spawn=spawn, sleep_fn=sleep_step
    )
    assert len(calls) == 1
    assert state.jobs["j1"].status == "done"
    assert state.jobs["j2"].status == "armed"
    assert state.status == "paused"
    assert state.pause_reason == "manual"
    assert state.ended_at is not None

    calls2: list[dict] = []
    final = queue_store.run_queue(
        repo,
        spawn=recording_spawn([{"cost_usd": 0.1}], calls2),
        sleep_fn=lambda _s: None,
    )
    assert final.status == "completed"
    assert final.jobs["j2"].status == "done"


def test_stop_during_job_kills_fallback_run_lock_process(
    repo: Path, tmp_path: Path
):
    setup_queue(
        repo,
        tmp_path,
        [
            {"id": "j1", "tasks_file": "contracts/good.yaml"},
            {"id": "j2", "tasks_file": "contracts/good.yaml"},
        ],
    )
    proc_box: dict[str, subprocess.Popen] = {}
    current: dict[str, str] = {}

    def spawn(repo_arg, run_args, run_id, *, env_extra=None):
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"]
        )
        proc_box["proc"] = proc
        run_paths = make_valid_run(Path(repo_arg), run_id, status="running")
        (run_paths.root / "run.lock").write_text(
            f"{proc.pid}\n{utcnow()}\n{run_id}\n", encoding="utf-8"
        )
        current["repo"] = str(repo_arg)
        current["run_id"] = run_id
        return {"pid": proc.pid, "run_id": run_id, "log": "log", "argv": []}

    def sleep_step(_seconds: float) -> None:
        if current.get("acted"):
            return
        current["acted"] = "yes"
        queue_store.request_queue_stop(Path(current["repo"]))

    try:
        state = queue_store.run_queue(repo, spawn=spawn, sleep_fn=sleep_step)
        time.sleep(0.2)
        assert proc_box["proc"].poll() is not None
    finally:
        proc = proc_box.get("proc")
        if proc is not None and proc.poll() is None:
            proc.kill()

    assert state.jobs["j1"].status == "cancelled"
    assert state.jobs["j1"].diagnosis == "ABORTED"
    assert state.jobs["j2"].status == "armed"
    assert state.status == "stopped"
    assert state.ended_at is not None
    assert repo_lock_info(repo) is None
    assert read_queue_lock(repo) is None
    events = load_events(repo)
    assert any(event.get("event") == "queue.stop_fallback_lock" for event in events)
    assert any(event.get("event") == "queue.stopped" for event in events)
    assert any(event.get("event") == "job.cancelled" for event in events)
    report = queue_paths(repo).report_file.read_text(encoding="utf-8")
    assert "stopped" in report


def test_pause_cli_detached_live_lock_writes_request(repo: Path, tmp_path: Path):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"]
    )
    try:
        state = load_queue_state(repo)
        assert state is not None
        state.status = "running"
        state.pid = proc.pid
        queue_store.save_queue_state(repo, state)
        acquire_queue_lock(repo, state.queue_id, pid=proc.pid)
        code = main(["queue", "pause", "--repo", str(repo)])
        assert code == 0
        assert queue_paths(repo).pause_request_file.exists()
        assert not queue_paths(repo).stop_request_file.exists()
    finally:
        if proc.poll() is None:
            proc.kill()
        lock = read_queue_lock(repo)
        if lock is not None:
            queue_store.release_queue_lock(repo, lock.token)


def test_stop_now_kills_unresponsive_detached_daemon(
    repo: Path, tmp_path: Path
):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"]
    )
    try:
        state = load_queue_state(repo)
        assert state is not None
        state.status = "running"
        state.pid = proc.pid
        queue_store.save_queue_state(repo, state)
        acquire_queue_lock(repo, state.queue_id, pid=proc.pid)
        code = main(
            [
                "queue",
                "stop",
                "--repo",
                str(repo),
                "--now",
                "--timeout",
                "0.2",
            ]
        )
        assert code == 0
        time.sleep(0.2)
        assert proc.poll() is not None
        assert read_queue_lock(repo) is None
        stopped = load_queue_state(repo)
        assert stopped is not None
        assert stopped.status == "stopped"
        assert any(
            event.get("event") == "queue.stopped"
            for event in load_events(repo)
        )
    finally:
        if proc.poll() is None:
            proc.kill()


def test_cli_resume_continues_armed_jobs(
    repo: Path, tmp_path: Path, monkeypatch
):
    setup_queue(
        repo,
        tmp_path,
        [
            {"id": "j1", "tasks_file": "contracts/good.yaml"},
            {"id": "j2", "tasks_file": "contracts/good.yaml"},
        ],
    )
    outcome, _state = queue_store.request_queue_pause(repo)
    assert outcome == "paused"
    calls: list[dict] = []
    monkeypatch.setattr(
        queue_store,
        "spawn_queue_run",
        recording_spawn([{"cost_usd": 0.1}, {"cost_usd": 0.1}], calls),
    )
    code = main(["queue", "resume", "--repo", str(repo)])
    assert code == 0
    state = load_queue_state(repo)
    assert state is not None
    assert state.status == "completed"
    assert state.jobs["j1"].status == "done"
    assert state.jobs["j2"].status == "done"
    assert len(calls) == 2


def test_final_job_reaching_budget_and_max_jobs_completes(
    repo: Path, tmp_path: Path
):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
        settings={
            "adapter": "generic",
            "poll_interval_sec": 0.01,
            "max_total_cost_usd": 0.5,
            "max_jobs_per_night": 1,
        },
    )
    calls: list[dict] = []
    state = queue_store.run_queue(
        repo,
        spawn=recording_spawn([{"cost_usd": 0.5}], calls),
        sleep_fn=lambda _seconds: None,
    )
    assert state.status == "completed"
    assert state.pause_reason is None
    assert state.jobs["j1"].status == "done"
    assert state.total_cost_usd == 0.5


def test_window_report_formats_window_text(repo: Path, tmp_path: Path):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
        settings={"adapter": "generic", "poll_interval_sec": 0.01},
    )
    clock = Clock(2026, 12, 18, 23, 30)
    calls: list[dict] = []
    queue_store.run_queue(
        repo,
        window="23:00-07:00",
        now_fn=clock,
        sleep_fn=clock.advance,
        spawn=recording_spawn([{"cost_usd": 0.1}], calls),
    )
    report = queue_paths(repo).report_file.read_text(encoding="utf-8")
    assert "Window: 23:00-07:00" in report


def test_window_waiting_responds_to_stop_request(
    repo: Path, tmp_path: Path
):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
        settings={
            "adapter": "generic",
            "poll_interval_sec": 3600,
            "window": "23:00-07:00",
        },
    )
    clock = Clock(2026, 12, 18, 20, 0)
    calls: list[dict] = []

    def sleep_and_stop(_seconds: float) -> None:
        queue_store.request_queue_stop(repo)

    state = queue_store.run_queue(
        repo,
        now_fn=clock,
        sleep_fn=sleep_and_stop,
        spawn=recording_spawn([{"cost_usd": 0.1}], calls),
    )
    assert state.status == "stopped"
    assert calls == []
    assert state.jobs["j1"].status == "armed"
    assert state.ended_at is not None
    assert not queue_paths(repo).stop_request_file.exists()


def test_detach_passes_window_now_profile(repo: Path, tmp_path: Path, monkeypatch):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    seen: list[list[str]] = []

    def fake_detached(repo_arg, queue_id, extra_args=None):
        seen.append(list(extra_args or []))
        return {"pid": 1, "queue_id": queue_id, "log": "x", "argv": []}

    monkeypatch.setattr(queue_store, "start_queue_detached", fake_detached)
    code = main(
        [
            "queue",
            "run",
            "--repo",
            str(repo),
            "--detach",
            "--window",
            "23:00-07:00",
            "--now",
            "--profile",
            "medium",
        ]
    )
    assert code == 0
    assert seen == [["--window", "23:00-07:00", "--now", "--profile", "medium"]]


# ---------------------------------------------------------------------------
# Report / status
# ---------------------------------------------------------------------------


def test_queue_run_max_total_cost_cli_override(repo: Path, tmp_path: Path):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml", "max_cost_usd": 2.0}],
    )
    calls: list[dict] = []
    import waker.queue as queue_module

    original = queue_module.spawn_queue_run
    try:
        queue_module.spawn_queue_run = recording_spawn(
            [{"cost_usd": 0.1}], calls
        )
        code = main(
            [
                "queue",
                "run",
                "--repo",
                str(repo),
                "--max-total-cost",
                "0.5",
            ]
        )
        assert code == 0
        assert len(calls) == 1
        assert flag_value(calls[0]["run_args"], "--max-cost") == "0.5"
        state = load_queue_state(repo)
        assert state is not None
        assert state.jobs["j1"].effective_max_cost == 0.5
    finally:
        queue_module.spawn_queue_run = original


def test_report_md_cli_json_and_status_fields(
    repo: Path, tmp_path: Path, capsys
):
    setup_queue(
        repo,
        tmp_path,
        [
            {"id": "j1", "tasks_file": "contracts/good.yaml", "max_cost_usd": 1.0},
            {"id": "j2", "tasks_file": "contracts/good.yaml"},
        ],
        settings={
            "adapter": "generic",
            "poll_interval_sec": 0.01,
            "max_total_cost_usd": 5.0,
        },
    )
    calls: list[dict] = []
    state = queue_store.run_queue(
        repo,
        spawn=recording_spawn(
            [
                {"cost_usd": 0.1, "kicks": 1, "tokens": 100},
                {"status": "BREAKER", "diagnosis": "BREAKER", "cost_usd": 0.2},
            ],
            calls,
        ),
        sleep_fn=lambda _s: None,
    )
    # j2 fails and default stop policy keeps queue failed; j1 done.
    assert state.status == "failed"
    report_file = queue_paths(repo).report_file
    assert report_file.exists()
    report = report_file.read_text(encoding="utf-8")
    assert "# Night Queue Report" in report
    assert state.queue_id in report
    assert str(repo.resolve()) in report
    assert "done=1" in report and "failed=1" in report
    assert "j1" in report and "j2" in report
    assert "effective_max_cost" not in report  # header uses Max cost
    assert "Max cost" in report
    assert "$1.0000" in report
    assert "runs" in report

    capsys.readouterr()
    assert main(["queue", "report", "--repo", str(repo), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["queue_id"] == state.queue_id
    assert payload["status"] == "failed"
    assert payload["counts"]["done"] == 1
    assert payload["counts"]["failed"] == 1
    assert payload["jobs"][0]["effective_max_cost"] == 1.0
    assert payload["jobs"][0]["report_path"].endswith("report.md")
    assert payload["jobs"][0]["contract_path"]

    assert main(["queue", "report", "--repo", str(repo), "--morning"]) == 0
    morning = capsys.readouterr().out
    assert "Night Queue Report" in morning
    assert state.queue_id in morning

    assert main(["queue", "status", "--repo", str(repo), "--json"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["queue_id"] == state.queue_id
    assert status["status"] == "failed"
    assert status["lock_alive"] is False
    assert status["daemon_alive"] is False
    assert status["report_path"].endswith("queue\\report.md") or status[
        "report_path"
    ].endswith("queue/report.md")
    assert status["jobs"][0]["effective_max_cost"] == 1.0
    assert "window" in status
    assert "current_job_id" in status
