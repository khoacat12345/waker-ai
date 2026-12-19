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
    acquire_queue_lock,
    load_events,
    load_queue_state,
    queue_paths,
    read_queue_lock,
)
from waker.state import (
    REPO_LOCK_TOKEN_ENV,
    RepoLockBusy,
    RunPaths,
    RunState,
    acquire_repo_lock,
    adopt_repo_lock,
    release_repo_lock,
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
    assert main(["queue", "arm", "--repo", str(repo), "--all"]) == 0


def write_run_json(
    repo: Path,
    run_id: str,
    *,
    status: str = "DONE",
    diagnosis: str | None = "DONE",
    ended_ts: float | None | object = "auto",
    cost_usd: float = 0.0,
    kicks: int = 0,
    tokens: int | None = None,
) -> None:
    run_dir = repo / ".waker" / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    if ended_ts == "auto":
        ended_ts = time.time() if status == "DONE" else None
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


def simulate_running_state(
    repo: Path,
    job_id: str,
    run_id: str,
    *,
    dead: bool = True,
) -> None:
    state = load_queue_state(repo)
    assert state is not None
    state.status = "running"
    state.pause_reason = None
    state.pid = 999_999_997 if dead else os.getpid()
    state.current_job_id = job_id
    state.current_run_id = run_id
    state.started_at = state.started_at or utcnow()
    state.ended_at = None
    job = state.jobs[job_id]
    job.status = "running"
    job.run_id = run_id
    job.run_dir = f".waker/runs/{run_id}"
    job.report_path = f".waker/runs/{run_id}/report.md"
    job.started_at = utcnow()
    job.ended_at = None
    job.diagnosis = None
    job.attempt = max(1, job.attempt)
    queue_store.save_queue_state(repo, state)
    write_run_json(repo, run_id, status="running", diagnosis=None, ended_ts=None)
    if dead:
        run_paths = RunPaths(repo, run_id)
        (run_paths.root / "run.lock").write_text(
            f"999999999\n{utcnow()}\n{run_id}\n", encoding="utf-8"
        )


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
            on_call(len(calls), repo_arg, run_id, run_args, env_extra)
        outcome = outcomes.pop(0)
        write_run_json(
            repo_arg,
            run_id,
            status=outcome.get("status", "DONE"),
            diagnosis=outcome.get("diagnosis", "DONE"),
            ended_ts=outcome.get("ended_ts", "auto"),
            cost_usd=outcome.get("cost_usd", 0.0),
            kicks=outcome.get("kicks", 0),
            tokens=outcome.get("tokens"),
        )
        return {
            "pid": outcome.get("pid", os.getpid()),
            "run_id": run_id,
            "log": "log",
            "argv": [],
        }

    return spawn


# ---------------------------------------------------------------------------
# Reconcile / reattach
# ---------------------------------------------------------------------------


def test_reattach_live_waker_child_continues_without_duplicate_start(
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
    simulate_running_state(repo, "j1", "r-live", dead=False)
    state = load_queue_state(repo)
    assert state is not None
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"]
    )
    token, _record = acquire_repo_lock(
        repo,
        kind="queue",
        owner_id=state.queue_id,
        run_id="r-live",
        queue_id=state.queue_id,
    )
    adopt_repo_lock(repo, token, pid=child.pid)
    RunPaths(repo, "r-live")
    (RunPaths(repo, "r-live").root / "run.lock").write_text(
        f"{child.pid}\n{utcnow()}\nr-live\n", encoding="utf-8"
    )
    calls: list[dict] = []
    slept = {"count": 0}

    def sleep_step(_seconds: float) -> None:
        slept["count"] += 1
        info = repo_lock_info(repo)
        assert info is not None
        assert info["pid"] == child.pid
        assert info["token"] == token
        assert info["kind"] == "queue"
        write_run_json(
            repo,
            "r-live",
            status="DONE",
            diagnosis="DONE",
            cost_usd=0.1,
            kicks=1,
            tokens=11,
        )

    try:
        final = queue_store.run_queue(
            repo,
            spawn=recording_spawn(
                [{"cost_usd": 0.2, "tokens": 22}], calls
            ),
            sleep_fn=sleep_step,
        )
    finally:
        if child.poll() is None:
            child.kill()
        if repo_lock_info(repo) is not None:
            info = repo_lock_info(repo)
            if info and info.get("token"):
                release_repo_lock(repo, info["token"])

    assert slept["count"] >= 1
    assert len(calls) == 1
    assert calls[0]["run_id"] != "r-live"
    assert "--tasks" in calls[0]["run_args"]
    assert calls[0]["run_args"][calls[0]["run_args"].index("--tasks") + 1] == str(
        queue_paths(repo).job_contract_file("j2")
    )
    assert final.status == "completed"
    assert final.jobs["j1"].status == "done"
    assert final.jobs["j1"].run_id == "r-live"
    assert final.jobs["j1"].cost_usd == 0.1
    assert final.jobs["j2"].status == "done"
    assert final.total_cost_usd == 0.3
    events = load_events(repo)
    assert any(event.get("event") == "queue.reconciled_running" for event in events)
    assert repo_lock_info(repo) is None


def test_reconcile_terminal_run_json_updates_job_and_continues(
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
    simulate_running_state(repo, "j1", "r-term", dead=False)
    write_run_json(
        repo,
        "r-term",
        status="DONE",
        diagnosis="DONE",
        cost_usd=0.4,
        tokens=44,
    )
    calls: list[dict] = []
    final = queue_store.run_queue(
        repo,
        spawn=recording_spawn([{"cost_usd": 0.6, "tokens": 66}], calls),
        sleep_fn=lambda _s: None,
    )
    assert len(calls) == 1
    assert final.status == "completed"
    assert final.jobs["j1"].status == "done"
    assert final.jobs["j1"].cost_usd == 0.4
    assert final.jobs["j2"].status == "done"
    assert final.total_cost_usd == 1.0
    assert final.tokens == 110


# ---------------------------------------------------------------------------
# Auto-resume detached
# ---------------------------------------------------------------------------


def test_auto_resume_calls_detached_start_with_exact_resume_args(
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
    simulate_running_state(repo, "j1", "r1", dead=True)
    state = load_queue_state(repo)
    assert state is not None
    resume_calls: list[dict] = []

    def fake_start_detached(repo_arg, run_args, run_id, *, env_extra=None):
        info = repo_lock_info(repo_arg)
        assert info is not None
        assert info["kind"] == "queue"
        assert info["queue_id"] == state.queue_id
        assert info["run_id"] == run_id
        assert (env_extra or {}).get(REPO_LOCK_TOKEN_ENV) == info["token"]
        resume_calls.append(
            {
                "repo": Path(repo_arg),
                "run_args": list(run_args),
                "run_id": run_id,
                "env_extra": dict(env_extra or {}),
            }
        )
        write_run_json(
            repo_arg,
            run_id,
            status="DONE",
            diagnosis="DONE",
            cost_usd=0.25,
            tokens=77,
        )
        return {"pid": 999_999_998, "run_id": run_id, "log": "log", "argv": []}

    monkeypatch.setattr(queue_store.daemon, "start_detached", fake_start_detached)
    monkeypatch.setattr(
        "waker.cli.main",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("foreground waker resume/cli must not be called")
        ),
    )
    calls: list[dict] = []
    final = queue_store.run_queue(
        repo,
        spawn=recording_spawn([{"cost_usd": 0.15, "tokens": 15}], calls),
        sleep_fn=lambda _s: None,
    )
    assert len(resume_calls) == 1
    assert resume_calls[0]["run_id"] == "r1"
    assert resume_calls[0]["run_args"] == [
        "--repo",
        str(repo.resolve()),
        "--resume",
        "r1",
    ]
    assert len(calls) == 1
    assert calls[0]["run_id"] != "r1"
    assert final.status == "completed"
    assert final.jobs["j1"].status == "done"
    assert final.jobs["j1"].resume_count == 1
    assert final.jobs["j1"].cost_usd == 0.25
    assert final.jobs["j2"].status == "done"
    assert final.total_cost_usd == 0.4
    assert final.tokens == 92
    events = load_events(repo)
    assert any(event.get("event") == "job.auto_resumed" for event in events)
    assert repo_lock_info(repo) is None
    run_paths = RunPaths(repo, "r1")
    assert not (run_paths.root / "run.lock").exists()


def test_auto_resume_limit_from_night_rules_pauses_interrupted(
    repo: Path, tmp_path: Path, monkeypatch
):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    rules_file = repo / ".waker" / "night-rules.yaml"
    rules_file.write_text(
        "version: 1\nrules:\n  max_auto_resumes: 1\n", encoding="utf-8"
    )
    simulate_running_state(repo, "j1", "r1", dead=True)
    calls: list[dict] = []

    def fake_start_detached(repo_arg, run_args, run_id, *, env_extra=None):
        calls.append({"run_args": list(run_args), "run_id": run_id})
        write_run_json(repo_arg, run_id, status="running", diagnosis=None, ended_ts=None)
        return {"pid": 999_999_999, "run_id": run_id, "log": "log", "argv": []}

    monkeypatch.setattr(queue_store.daemon, "start_detached", fake_start_detached)
    final = queue_store.run_queue(repo, sleep_fn=lambda _s: None)
    assert len(calls) == 1
    assert final.status == "paused"
    assert final.pause_reason == "interrupted"
    assert final.jobs["j1"].status == "interrupted"
    assert final.jobs["j1"].resume_count == 1
    assert "auto-resume limit reached (1)" in (final.jobs["j1"].error or "")
    assert repo_lock_info(repo) is None
    events = load_events(repo)
    assert any(event.get("event") == "job.auto_resumed" for event in events)
    assert any(
        event.get("event") == "queue.paused"
        and event.get("reason") == "interrupted"
        for event in events
    )
    report = queue_paths(repo).report_file.read_text(encoding="utf-8")
    assert "auto-resume limit reached (1)" in report
    assert "r1" in report
    assert "Resumes" in report

    # Calling queue resume again must not loop or retry terminal interrupted job.
    calls.clear()
    again = queue_store.run_queue(repo, sleep_fn=lambda _s: None)
    assert calls == []
    assert again.status == "paused"
    assert again.pause_reason == "interrupted"


def test_auto_resume_disabled_from_night_rules(
    repo: Path, tmp_path: Path, monkeypatch
):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    (repo / ".waker" / "night-rules.yaml").write_text(
        "version: 1\nrules:\n  auto_resume_interrupted: false\n",
        encoding="utf-8",
    )
    simulate_running_state(repo, "j1", "r1", dead=True)

    def must_not_spawn(*_args, **_kwargs):
        raise AssertionError("auto-resume must be disabled")

    monkeypatch.setattr(queue_store.daemon, "start_detached", must_not_spawn)
    final = queue_store.run_queue(repo, sleep_fn=lambda _s: None)
    assert final.status == "paused"
    assert final.pause_reason == "interrupted"
    assert final.jobs["j1"].status == "interrupted"
    assert final.jobs["j1"].resume_count == 0


def test_auto_resume_spawn_failure_pauses_interrupted(
    repo: Path, tmp_path: Path, monkeypatch
):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    simulate_running_state(repo, "j1", "r1", dead=True)
    calls = {"count": 0}

    def failing_start(*_args, **_kwargs):
        calls["count"] += 1
        raise RuntimeError("boom")

    monkeypatch.setattr(queue_store.daemon, "start_detached", failing_start)
    final = queue_store.run_queue(repo, sleep_fn=lambda _s: None)
    assert calls["count"] == 1
    assert final.status == "paused"
    assert final.pause_reason == "interrupted"
    assert final.jobs["j1"].status == "interrupted"
    assert final.jobs["j1"].resume_count == 0
    assert "auto-resume spawn failed: boom" in (final.jobs["j1"].error or "")
    assert repo_lock_info(repo) is None
    report = queue_paths(repo).report_file.read_text(encoding="utf-8")
    assert "auto-resume spawn failed: boom" in report


def test_contract_tamper_before_resume_blocks_auto_resume(
    repo: Path, tmp_path: Path, monkeypatch
):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    simulate_running_state(repo, "j1", "r1", dead=True)
    contract = queue_paths(repo).job_contract_file("j1")
    contract.write_text(
        contract.read_text(encoding="utf-8") + "\n# tampered\n",
        encoding="utf-8",
    )

    def must_not_spawn(*_args, **_kwargs):
        raise AssertionError("must not auto-resume tampered contract")

    monkeypatch.setattr(queue_store.daemon, "start_detached", must_not_spawn)
    final = queue_store.run_queue(repo, sleep_fn=lambda _s: None)
    assert final.status == "paused"
    assert final.pause_reason == "needs_input"
    assert final.jobs["j1"].status == "needs_input"
    assert "contract hash mismatch" in (final.jobs["j1"].error or "")
    assert final.jobs["j1"].resume_count == 0
    assert repo_lock_info(repo) is None
    events = load_events(repo)
    assert any(event.get("event") == "job.needs_input" for event in events)
    assert any(
        event.get("event") == "queue.paused"
        and event.get("reason") == "needs_input"
        for event in events
    )


def test_auto_resume_from_monitor_dead_worker_uses_daemon_start_detached(
    repo: Path, tmp_path: Path, monkeypatch
):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    resume_calls: list[dict] = []

    def fake_start_detached(repo_arg, run_args, run_id, *, env_extra=None):
        resume_calls.append(
            {
                "repo": Path(repo_arg),
                "run_args": list(run_args),
                "run_id": run_id,
                "env_extra": dict(env_extra or {}),
            }
        )
        write_run_json(
            repo_arg,
            run_id,
            status="DONE",
            diagnosis="DONE",
            cost_usd=0.3,
            tokens=30,
        )
        return {"pid": 999_999_998, "run_id": run_id, "log": "log", "argv": []}

    def initial_spawn(repo_arg, run_args, run_id, *, env_extra=None):
        write_run_json(
            repo_arg,
            run_id,
            status="running",
            diagnosis=None,
            ended_ts=None,
        )
        return {"pid": 999_999_999, "run_id": run_id, "log": "log", "argv": []}

    monkeypatch.setattr(queue_store.daemon, "start_detached", fake_start_detached)
    final = queue_store.run_queue(
        repo, spawn=initial_spawn, sleep_fn=lambda _s: None
    )
    assert len(resume_calls) == 1
    assert resume_calls[0]["run_args"] == [
        "--repo",
        str(repo.resolve()),
        "--resume",
        resume_calls[0]["run_id"],
    ]
    assert final.status == "completed"
    assert final.jobs["j1"].status == "done"
    assert final.jobs["j1"].resume_count == 1
    assert final.total_cost_usd == 0.3
    assert repo_lock_info(repo) is None


def test_auto_resume_missing_run_state_pauses_without_spawn(
    repo: Path, tmp_path: Path, monkeypatch
):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    state = load_queue_state(repo)
    assert state is not None
    state.status = "running"
    state.current_job_id = "j1"
    state.current_run_id = "r-missing"
    job = state.jobs["j1"]
    job.status = "running"
    job.run_id = "r-missing"
    queue_store.save_queue_state(repo, state)

    def must_not_spawn(*_args, **_kwargs):
        raise AssertionError("no run state, cannot auto-resume")

    monkeypatch.setattr(queue_store.daemon, "start_detached", must_not_spawn)
    final = queue_store.run_queue(repo, sleep_fn=lambda _s: None)
    assert final.status == "paused"
    assert final.pause_reason == "interrupted"
    assert final.jobs["j1"].status == "interrupted"
    assert "run state missing" in (final.jobs["j1"].error or "")


# ---------------------------------------------------------------------------
# Retry / resume / pause integration
# ---------------------------------------------------------------------------


def test_retry_resets_resume_count_and_new_attempt_gets_full_auto_resume_quota(
    repo: Path, tmp_path: Path, monkeypatch
):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    state = load_queue_state(repo)
    assert state is not None
    state.status = "paused"
    state.pause_reason = "interrupted"
    state.current_job_id = None
    state.current_run_id = None
    state.total_cost_usd = 0.75
    state.tokens = 50
    job = state.jobs["j1"]
    job.status = "interrupted"
    job.attempt = 1
    job.resume_count = 2
    job.diagnosis = None
    job.cost_usd = 0.25
    job.error = "auto-resume limit reached (2)"
    queue_store.save_queue_state(repo, state)

    assert main(["queue", "retry", "j1", "--repo", str(repo), "--arm"]) == 0
    state = load_queue_state(repo)
    assert state is not None
    job = state.jobs["j1"]
    assert job.status == "armed"
    assert job.attempt == 2
    assert job.resume_count == 0
    assert state.total_cost_usd == 0.75
    assert state.tokens == 50
    assert main(["queue", "retry", "j1", "--repo", str(repo)]) == 2

    # Simulate crash of attempt 2: both daemon and Waker died.
    state.status = "running"
    state.pause_reason = None
    state.current_job_id = "j1"
    state.current_run_id = "r2"
    job.status = "running"
    job.run_id = "r2"
    job.started_at = utcnow()
    queue_store.save_queue_state(repo, state)
    write_run_json(repo, "r2", status="running", diagnosis=None, ended_ts=None)
    resume_calls: list[dict] = []

    def fake_start_detached(repo_arg, run_args, run_id, *, env_extra=None):
        resume_calls.append({"run_args": list(run_args), "run_id": run_id})
        if len(resume_calls) == 1:
            write_run_json(
                repo_arg, run_id, status="running", diagnosis=None, ended_ts=None
            )
            return {"pid": 999_999_999, "run_id": run_id, "log": "log", "argv": []}
        write_run_json(
            repo_arg,
            run_id,
            status="DONE",
            diagnosis="DONE",
            cost_usd=0.1,
        )
        return {"pid": 999_999_998, "run_id": run_id, "log": "log", "argv": []}

    monkeypatch.setattr(queue_store.daemon, "start_detached", fake_start_detached)
    final = queue_store.run_queue(repo, sleep_fn=lambda _s: None)
    assert len(resume_calls) == 2
    assert all(call["run_args"] == ["--repo", str(repo.resolve()), "--resume", "r2"] for call in resume_calls)
    assert final.status == "completed"
    assert final.jobs["j1"].status == "done"
    assert final.jobs["j1"].attempt == 2
    assert final.jobs["j1"].resume_count == 2
    assert final.total_cost_usd == 0.85
    events = load_events(repo)
    assert any(event.get("event") == "job.retried" for event in events)
    assert sum(1 for event in events if event.get("event") == "job.auto_resumed") == 2


def test_pause_between_jobs_then_resume_runs_in_order(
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
    queue_paths(repo).pause_request_file.write_text(utcnow(), encoding="utf-8")
    calls: list[dict] = []
    paused = queue_store.run_queue(
        repo,
        spawn=recording_spawn(
            [{"cost_usd": 0.1}, {"cost_usd": 0.1}], calls
        ),
        sleep_fn=lambda _s: None,
    )
    assert calls == []
    assert paused.status == "paused"
    assert paused.pause_reason == "manual"
    assert paused.jobs["j1"].status == "armed"
    assert paused.jobs["j2"].status == "armed"

    calls2: list[dict] = []
    final = queue_store.run_queue(
        repo,
        spawn=recording_spawn(
            [{"cost_usd": 0.1}, {"cost_usd": 0.1}], calls2
        ),
        sleep_fn=lambda _s: None,
    )
    assert final.status == "completed"
    assert final.jobs["j1"].status == "done"
    assert final.jobs["j2"].status == "done"
    tasks = [
        call["run_args"][call["run_args"].index("--tasks") + 1]
        for call in calls2
    ]
    assert tasks == [
        str(queue_paths(repo).job_contract_file("j1")),
        str(queue_paths(repo).job_contract_file("j2")),
    ]
    assert any(
        event.get("event") == "queue.resumed"
        for event in load_events(repo)
    )


def test_waiting_window_state_recomputes_current_window(
    repo: Path, tmp_path: Path
):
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
    state = load_queue_state(repo)
    assert state is not None
    state.status = "waiting_window"
    state.pause_reason = None
    queue_store.save_queue_state(repo, state)
    clock = {"now": datetime(2026, 12, 18, 23, 30).timestamp()}

    def now() -> float:
        return clock["now"]

    def sleep_fn(seconds: float) -> None:
        clock["now"] += seconds

    calls: list[dict] = []
    final = queue_store.run_queue(
        repo,
        now_fn=now,
        sleep_fn=sleep_fn,
        spawn=recording_spawn([{"cost_usd": 0.1}], calls),
    )
    assert final.status == "completed"
    assert len(calls) == 1


# ---------------------------------------------------------------------------
# Fail-closed / guards / races / stop fallback
# ---------------------------------------------------------------------------


def test_corrupt_state_fails_closed_without_overwriting(
    repo: Path, tmp_path: Path, capsys
):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    state_file = queue_paths(repo).state_file
    state_file.write_text("{ definitely not json", encoding="utf-8")
    before = state_file.read_bytes()
    with pytest.raises(ValueError):
        queue_store.run_queue(repo)
    assert state_file.read_bytes() == before
    assert not queue_paths(repo).lock_file.exists()

    code = main(["queue", "resume", "--repo", str(repo)])
    assert code == 2
    assert capsys.readouterr().err
    assert state_file.read_bytes() == before

    state_file.write_text(
        json.dumps(
            {
                "version": 1,
                "queue_id": "q-bad",
                "repo": str(repo),
                "status": "armed",
                "unknown_field": True,
            }
        ),
        encoding="utf-8",
    )
    before_schema = state_file.read_bytes()
    with pytest.raises(ValueError):
        queue_store.run_queue(repo)
    assert state_file.read_bytes() == before_schema


def test_reconcile_manifest_mismatch_blocks_before_resume(
    repo: Path, tmp_path: Path, monkeypatch
):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    simulate_running_state(repo, "j1", "r1", dead=True)
    manifest = queue_paths(repo).manifest_file
    manifest.write_text(
        manifest.read_text(encoding="utf-8") + "# tampered\n",
        encoding="utf-8",
    )

    def must_not_spawn(*_args, **_kwargs):
        raise AssertionError("must not resume with tampered manifest")

    monkeypatch.setattr(queue_store.daemon, "start_detached", must_not_spawn)
    final = queue_store.run_queue(repo, sleep_fn=lambda _s: None)
    assert final.status == "paused"
    assert final.pause_reason == "manifest_mismatch"
    assert repo_lock_info(repo) is None


def test_external_manual_lock_vs_queue_race(repo: Path, tmp_path: Path):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    manual_token, _ = acquire_repo_lock(
        repo, kind="manual", owner_id="manual-run", run_id="manual-run"
    )
    calls: list[dict] = []
    try:
        paused = queue_store.run_queue(
            repo,
            spawn=recording_spawn([{"cost_usd": 0.1}], calls),
            sleep_fn=lambda _s: None,
        )
    finally:
        release_repo_lock(repo, manual_token)
    assert calls == []
    assert paused.status == "paused"
    assert paused.pause_reason == "external_run"

    busy_observed = {"hit": False}

    def race_spawn(repo_arg, run_args, run_id, *, env_extra=None):
        info = repo_lock_info(repo_arg)
        assert info is not None
        assert info["kind"] == "queue"
        assert env_extra[REPO_LOCK_TOKEN_ENV] == info["token"]
        try:
            acquire_repo_lock(
                repo_arg, kind="manual", owner_id="manual-race", run_id="m-race"
            )
        except RepoLockBusy:
            busy_observed["hit"] = True
        else:
            raise AssertionError("manual lock unexpectedly acquired during queue job")
        write_run_json(repo_arg, run_id, status="DONE", diagnosis="DONE")
        return {"pid": os.getpid(), "run_id": run_id, "log": "log", "argv": []}

    calls2: list[dict] = []
    final = queue_store.run_queue(
        repo, spawn=race_spawn, sleep_fn=lambda _s: None
    )
    assert busy_observed["hit"] is True
    assert final.status == "completed"
    assert final.jobs["j1"].status == "done"
    assert repo_lock_info(repo) is None
    assert calls2 == []


def test_queue_stop_now_daemon_dead_falls_back_to_run_lock(
    repo: Path, tmp_path: Path
):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"]
    )
    try:
        run_paths = make_valid_run(repo, "r-dead-daemon", status="running")
        (run_paths.root / "run.lock").write_text(
            f"{child.pid}\n{utcnow()}\nr-dead-daemon\n", encoding="utf-8"
        )
        state = load_queue_state(repo)
        assert state is not None
        state.status = "running"
        state.pid = 999_999_996
        state.current_job_id = "j1"
        state.current_run_id = "r-dead-daemon"
        state.jobs["j1"].status = "running"
        state.jobs["j1"].run_id = "r-dead-daemon"
        state.jobs["j1"].started_at = utcnow()
        queue_store.save_queue_state(repo, state)
        assert not queue_paths(repo).lock_file.exists()

        code = main(
            [
                "queue",
                "stop",
                "--repo",
                str(repo),
                "--now",
                "--timeout",
                "0.1",
            ]
        )
        assert code == 0
        time.sleep(0.2)
        assert child.poll() is not None
        final = load_queue_state(repo)
        assert final is not None
        assert final.status == "stopped"
        assert final.jobs["j1"].status == "cancelled"
        assert final.jobs["j1"].diagnosis == "ABORTED"
        assert final.current_job_id is None
        assert not queue_paths(repo).stop_request_file.exists()
        events = load_events(repo)
        assert any(
            event.get("event") == "queue.stop_fallback_lock"
            for event in events
        )
        assert any(event.get("event") == "queue.stopped" for event in events)
        assert queue_paths(repo).report_file.exists()
    finally:
        if child.poll() is None:
            child.kill()
