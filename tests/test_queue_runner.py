from __future__ import annotations

import json
import os
import time
from pathlib import Path

import yaml

from waker import queue as queue_store
from waker.cli import main
from waker.queue import (
    load_events,
    load_queue_state,
    queue_paths,
    read_queue_lock,
)
from waker.state import (
    REPO_LOCK_TOKEN_ENV,
    RunPaths,
    acquire_repo_lock,
    release_repo_lock,
    repo_lock_info,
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
    assert (
        main(["queue", "import", "--repo", str(repo), "--file", str(plan)])
        == 0
    )
    assert (
        main(["queue", "prepare", "--repo", str(repo), "--all"]) == 0
    )
    if arm:
        assert main(["queue", "arm", "--repo", str(repo), "--all"]) == 0


def write_run_json(
    repo: Path,
    run_id: str,
    *,
    status: str,
    diagnosis: str | None,
    ended_ts: float | None,
    cost_usd: float = 0.0,
    kicks: int = 0,
    tokens: int | None = None,
    phase_statuses: dict | None = None,
) -> None:
    run_dir = repo / ".waker" / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "run_id": run_id,
        "status": status,
        "diagnosis": diagnosis,
        "ended_ts": ended_ts,
        "cost_usd": cost_usd,
        "kicks": kicks,
        "phase_statuses": phase_statuses or {},
    }
    if tokens is not None:
        payload["tokens"] = tokens
    (run_dir / "run.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )


def fake_spawn(repo: Path, outcomes: list[dict], calls: list[dict]):
    def spawn(repo_arg, run_args, run_id, *, env_extra=None):
        lock = repo_lock_info(repo_arg)
        calls.append(
            {
                "repo": Path(repo_arg),
                "run_args": list(run_args),
                "run_id": run_id,
                "env_extra": dict(env_extra or {}),
                "lock": lock,
            }
        )
        assert lock is not None
        assert lock["kind"] == "queue"
        assert lock["run_id"] == run_id
        assert lock["token"] == (env_extra or {}).get(REPO_LOCK_TOKEN_ENV)
        outcome = outcomes.pop(0)
        write_run_json(
            repo,
            run_id,
            status=outcome.get("status", "DONE"),
            diagnosis=outcome.get("diagnosis", "DONE"),
            ended_ts=outcome.get("ended_ts", time.time()),
            cost_usd=outcome.get("cost_usd", 0.0),
            kicks=outcome.get("kicks", 0),
            tokens=outcome.get("tokens"),
            phase_statuses=outcome.get("phase_statuses"),
        )
        pid = outcome.get("pid", os.getpid())
        return {
            "pid": pid,
            "run_id": run_id,
            "log": "log",
            "argv": [],
        }

    return spawn


def test_queue_run_happy_path_two_jobs(repo: Path, tmp_path: Path):
    setup_queue(
        repo,
        tmp_path,
        [
            {
                "id": "j1",
                "tasks_file": "contracts/good.yaml",
                "max_cost_usd": 1.0,
                "max_kicks": 3,
            },
            {"id": "j2", "tasks_file": "contracts/good.yaml"},
        ],
    )
    calls: list[dict] = []
    state = queue_store.run_queue(
        repo,
        spawn=fake_spawn(
            repo,
            [
                {
                    "status": "DONE",
                    "diagnosis": "DONE",
                    "cost_usd": 0.1,
                    "kicks": 1,
                    "tokens": 100,
                    "phase_statuses": {"P1": "completed", "P2": "completed"},
                },
                {
                    "status": "DONE",
                    "diagnosis": "DONE",
                    "cost_usd": 0.05,
                    "kicks": 0,
                    "tokens": 50,
                },
            ],
            calls,
        ),
        sleep_fn=lambda _seconds: None,
    )

    assert state.status == "completed"
    assert [state.jobs[job].status for job in ("j1", "j2")] == [
        "done",
        "done",
    ]
    assert state.jobs["j1"].attempt == 1
    assert state.jobs["j2"].attempt == 1
    assert state.jobs["j1"].cost_usd == 0.1
    assert state.jobs["j2"].cost_usd == 0.05
    assert state.total_cost_usd == 0.15
    assert state.tokens == 150
    assert len(calls) == 2
    assert calls[0]["run_id"] == state.jobs["j1"].run_id
    assert calls[1]["run_id"] == state.jobs["j2"].run_id
    assert (repo / ".waker" / "runs" / calls[0]["run_id"] / "run.json").exists()
    assert (repo / ".waker" / "runs" / calls[1]["run_id"] / "run.json").exists()
    assert repo_lock_info(repo) is None
    assert read_queue_lock(repo) is None

    run_args = calls[0]["run_args"]
    assert "--repo" in run_args
    assert "--tasks" in run_args
    assert run_args[run_args.index("--adapter") + 1] == "generic"
    assert run_args[run_args.index("--profile") + 1] == "overnight"
    assert run_args[run_args.index("--max-cost") + 1] == "1.0"
    assert run_args[run_args.index("--max-kicks") + 1] == "3"
    assert (
        Path(run_args[run_args.index("--tasks") + 1])
        == queue_paths(repo).job_contract_file("j1")
    )

    events = load_events(repo)
    names = [event.get("event") for event in events]
    assert names.count("job.started") == 2
    assert names.count("job.finished") == 2
    assert "queue.completed" in names


def test_queue_run_stop_on_failure_keeps_next_armed(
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
    state = queue_store.run_queue(
        repo,
        spawn=fake_spawn(
            repo,
            [
                {
                    "status": "BREAKER",
                    "diagnosis": "BREAKER",
                    "cost_usd": 0.2,
                },
            ],
            calls,
        ),
        sleep_fn=lambda _seconds: None,
    )
    assert state.status == "failed"
    assert state.jobs["j1"].status == "failed"
    assert state.jobs["j1"].diagnosis == "BREAKER"
    assert state.jobs["j2"].status == "armed"
    assert state.jobs["j2"].run_id is None
    assert len(calls) == 1
    var = load_events(repo)
    assert any(event.get("event") == "queue.failure_stop" for event in var)
    assert repo_lock_info(repo) is None


def test_queue_run_continue_on_failure_blocks_dependents(
    repo: Path, tmp_path: Path, monkeypatch
):
    setup_queue(
        repo,
        tmp_path,
        [
            {"id": "a", "tasks_file": "contracts/good.yaml"},
            {
                "id": "b",
                "tasks_file": "contracts/good.yaml",
                "depends_on": ["a"],
            },
            {"id": "c", "tasks_file": "contracts/good.yaml"},
        ],
    )
    calls: list[dict] = []

    def spawn(repo_arg, run_args, run_id, *, env_extra=None):
        calls.append(run_id)
        outcome = (
            {
                "status": "BREAKER",
                "diagnosis": "BREAKER",
                "cost_usd": 0.2,
            }
            if len(calls) == 1
            else {"status": "DONE", "diagnosis": "DONE", "cost_usd": 0.1}
        )
        write_run_json(
            repo,
            run_id,
            status=outcome["status"],
            diagnosis=outcome["diagnosis"],
            ended_ts=time.time(),
            cost_usd=outcome["cost_usd"],
        )
        return {"pid": os.getpid(), "run_id": run_id, "log": "log", "argv": []}

    monkeypatch.setattr(queue_store, "spawn_queue_run", spawn)
    code = main(
        [
            "queue",
            "run",
            "--repo",
            str(repo),
            "--continue-on-failure",
        ]
    )
    assert code == 1
    state = load_queue_state(repo)
    assert state is not None
    assert state.status == "completed_with_errors"
    assert state.jobs["a"].status == "failed"
    assert state.jobs["b"].status == "blocked"
    assert state.jobs["c"].status == "done"
    assert state.total_cost_usd == 0.3
    assert len(calls) == 2
    events = load_events(repo)
    assert any(event.get("event") == "job.blocked" for event in events)
    assert any(
        event.get("event") == "queue.completed_with_errors"
        for event in events
    )


def test_queue_run_setting_stop_on_failure_false_allows_continue(
    repo: Path, tmp_path: Path
):
    setup_queue(
        repo,
        tmp_path,
        [
            {"id": "a", "tasks_file": "contracts/good.yaml"},
            {"id": "b", "tasks_file": "contracts/good.yaml"},
        ],
        settings={
            "adapter": "generic",
            "poll_interval_sec": 0.01,
            "stop_on_failure": False,
        },
    )
    calls: list[dict] = []
    state = queue_store.run_queue(
        repo,
        spawn=fake_spawn(
            repo,
            [
                {
                    "status": "BREAKER",
                    "diagnosis": "BREAKER",
                    "cost_usd": 0.1,
                },
                {"status": "DONE", "diagnosis": "DONE", "cost_usd": 0.1},
            ],
            calls,
        ),
        sleep_fn=lambda _seconds: None,
    )
    assert state.status == "completed_with_errors"
    assert state.jobs["a"].status == "failed"
    assert state.jobs["b"].status == "done"
    assert len(calls) == 2


def test_queue_run_enabled_false_is_skipped(repo: Path, tmp_path: Path):
    setup_queue(
        repo,
        tmp_path,
        [
            {"id": "j1", "tasks_file": "contracts/good.yaml"},
            {
                "id": "off",
                "tasks_file": "contracts/good.yaml",
                "enabled": False,
            },
        ],
    )
    calls: list[dict] = []
    state = queue_store.run_queue(
        repo,
        spawn=fake_spawn(
            repo,
            [{"status": "DONE", "diagnosis": "DONE", "cost_usd": 0.05}],
            calls,
        ),
        sleep_fn=lambda _seconds: None,
    )
    assert state.status == "completed"
    assert state.jobs["j1"].status == "done"
    assert state.jobs["off"].status == "skipped"
    assert len(calls) == 1


def test_queue_run_external_repo_lock_pauses_without_spawn(
    repo: Path, tmp_path: Path
):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    token, _ = acquire_repo_lock(
        repo, kind="manual", owner_id="manual-run", run_id="manual-run"
    )
    calls: list[dict] = []
    try:
        state = queue_store.run_queue(
            repo,
            spawn=fake_spawn(
                repo,
                [{"status": "DONE", "diagnosis": "DONE"}],
                calls,
            ),
            sleep_fn=lambda _seconds: None,
        )
    finally:
        release_repo_lock(repo, token)
    assert state.status == "paused"
    assert state.pause_reason == "external_run"
    assert state.jobs["j1"].status == "armed"
    assert calls == []
    assert repo_lock_info(repo) is None
    assert any(
        event.get("event") == "queue.paused"
        and event.get("reason") == "external_run"
        for event in load_events(repo)
    )


def test_queue_run_dead_worker_interrupts_and_pauses(
    repo: Path, tmp_path: Path
):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    calls: list[dict] = []
    state = queue_store.run_queue(
        repo,
        spawn=fake_spawn(
            repo,
            [
                {
                    "status": "running",
                    "diagnosis": None,
                    "ended_ts": None,
                    "pid": 999_999_999,
                }
            ],
            calls,
        ),
        sleep_fn=lambda _seconds: None,
    )
    assert state.status == "paused"
    assert state.pause_reason == "interrupted"
    assert state.jobs["j1"].status == "interrupted"
    assert repo_lock_info(repo) is None
    events = load_events(repo)
    assert any(event.get("event") == "job.interrupted" for event in events)
    assert any(
        event.get("event") == "queue.paused"
        and event.get("reason") == "interrupted"
        for event in events
    )


def test_queue_status_cli_json_and_text(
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
        spawn=fake_spawn(
            repo,
            [
                {
                    "status": "DONE",
                    "diagnosis": "DONE",
                    "cost_usd": 0.12,
                    "kicks": 2,
                }
            ],
            calls,
        ),
        sleep_fn=lambda _seconds: None,
    )
    capsys.readouterr()

    assert main(["queue", "status", "--repo", str(repo), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "completed"
    assert payload["lock_alive"] is False
    assert payload["daemon_alive"] is False
    assert payload["jobs"][0]["id"] == "j1"
    assert payload["jobs"][0]["status"] == "done"
    assert payload["jobs"][0]["cost_usd"] == 0.12
    assert payload["total_cost_usd"] == 0.12
    assert payload["current_run"] is None

    assert main(["queue", "status", "--repo", str(repo)]) == 0
    text = capsys.readouterr().out
    assert "Queue:" in text
    assert "completed" in text
    assert "Lock alive: no" in text
    assert "j1" in text
    assert "done" in text


def test_queue_run_detach_passes_extra_args(
    repo: Path, tmp_path: Path, monkeypatch, capsys
):
    setup_queue(
        repo,
        tmp_path,
        [{"id": "j1", "tasks_file": "contracts/good.yaml"}],
    )
    calls: list[dict] = []

    def fake_detached(repo_arg, queue_id, extra_args=None):
        calls.append(
            {
                "repo": Path(repo_arg),
                "queue_id": queue_id,
                "extra_args": list(extra_args or []),
            }
        )
        return {
            "pid": 4321,
            "queue_id": queue_id,
            "log": ".waker/logs/queue.log",
            "argv": [],
        }

    monkeypatch.setattr(queue_store, "start_queue_detached", fake_detached)
    code = main(
        [
            "queue",
            "run",
            "--repo",
            str(repo),
            "--detach",
            "--continue-on-failure",
            "--poll-interval",
            "0.5",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert '"pid": 4321' in out
    state = load_queue_state(repo)
    assert state is not None
    assert calls == [
        {
            "repo": repo.resolve(),
            "queue_id": state.queue_id,
            "extra_args": [
                "--continue-on-failure",
                "--poll-interval",
                "0.5",
            ],
        }
    ]
