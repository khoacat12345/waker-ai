from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from conftest import exists_cmd, fake_agent

from waker import daemon, winproc
from waker.cli import main
from waker.engine import Engine, EngineConfig
from waker.models import PlanBundle
from waker.planner import write_tasks
from waker.queue import acquire_queue_repo_lock, repo_lock_env
from waker.state import (
    REPO_LOCK_TOKEN_ENV,
    RepoLockBusy,
    RepoLockError,
    acquire_repo_lock,
    adopt_repo_lock,
    repo_lock_info,
    repo_lock_path,
    release_repo_lock,
)


def test_repo_lock_acquire_info_adopt_release(tmp_path: Path):
    token, record = acquire_repo_lock(
        tmp_path,
        kind="manual",
        owner_id="run1",
        run_id="run1",
    )
    path = repo_lock_path(tmp_path)
    assert path == tmp_path / ".waker" / "repo.lock"
    assert path.exists()
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert set(raw) == {
        "pid",
        "kind",
        "owner_id",
        "run_id",
        "queue_id",
        "token",
        "created_at",
    }
    assert raw["pid"] == os.getpid()
    assert raw["kind"] == "manual"
    assert raw["owner_id"] == "run1"
    assert raw["run_id"] == "run1"
    assert raw["queue_id"] is None
    assert raw["token"] == token
    assert raw["created_at"]
    assert repo_lock_info(tmp_path) == record

    adopted = adopt_repo_lock(tmp_path, token, pid=4242)
    assert adopted["pid"] == 4242
    assert repo_lock_info(tmp_path)["pid"] == 4242
    assert adopt_repo_lock(tmp_path, token)["pid"] == os.getpid()

    assert release_repo_lock(tmp_path, "wrong-token") is False
    assert path.exists()
    assert release_repo_lock(tmp_path, token) is True
    assert not path.exists()
    assert repo_lock_info(tmp_path) is None
    assert release_repo_lock(tmp_path, token) is False


def test_repo_lock_conflict_and_stale_replacement(tmp_path: Path, monkeypatch):
    token, _ = acquire_repo_lock(
        tmp_path, {"kind": "queue", "owner_id": "q-12345678", "queue_id": "q-12345678"}
    )
    with pytest.raises(RepoLockBusy) as exc:
        acquire_repo_lock(tmp_path, kind="manual", owner_id="run2", run_id="run2")
    message = str(exc.value)
    assert "queue" in message
    assert "q-12345678" in message
    assert "pid=" in message
    release_repo_lock(tmp_path, token)

    monkeypatch.setattr("waker.state.winproc.pid_alive", lambda pid: False)
    path = repo_lock_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "pid": 4242,
                "kind": "manual",
                "owner_id": "dead",
                "run_id": "dead",
                "queue_id": None,
                "token": "old",
                "created_at": "2026-12-18T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    fresh, record = acquire_repo_lock(
        tmp_path, kind="manual", owner_id="fresh", run_id="fresh"
    )
    assert fresh != "old"
    assert record["owner_id"] == "fresh"
    assert repo_lock_info(tmp_path)["owner_id"] == "fresh"


def test_adopt_rejects_bad_token_and_missing_lock(tmp_path: Path):
    with pytest.raises(RepoLockError, match="missing"):
        adopt_repo_lock(tmp_path, "token")
    token, _ = acquire_repo_lock(
        tmp_path, kind="manual", owner_id="run1", run_id="run1"
    )
    with pytest.raises(RepoLockError, match="token mismatch"):
        adopt_repo_lock(tmp_path, "wrong")
    release_repo_lock(tmp_path, token)


def test_queue_repo_lock_helper_conflicts_with_manual(tmp_path: Path):
    token, record = acquire_queue_repo_lock(
        tmp_path, "q-12345678", run_id="run-q1"
    )
    assert record["kind"] == "queue"
    assert record["queue_id"] == "q-12345678"
    assert record["run_id"] == "run-q1"
    assert repo_lock_env(token) == {REPO_LOCK_TOKEN_ENV: token}

    with pytest.raises(RepoLockBusy, match="queue"):
        acquire_repo_lock(tmp_path, kind="manual", owner_id="manual", run_id="m1")
    release_repo_lock(tmp_path, token)

    manual_token, manual_record = acquire_repo_lock(
        tmp_path, kind="manual", owner_id="m1", run_id="m1"
    )
    assert manual_record["kind"] == "manual"
    with pytest.raises(RepoLockBusy, match="manual"):
        acquire_queue_repo_lock(tmp_path, "q-12345678", run_id="run-q1")
    release_repo_lock(tmp_path, manual_token)


def _engine_config(repo: Path, tasks, *, run_id: str | None = None) -> EngineConfig:
    return EngineConfig(
        repo=str(repo),
        tasks=tasks,
        agent_command=fake_agent("good"),
        test_command=exists_cmd("src/a.txt", "src/b.txt"),
        max_kicks=1,
        turn_timeout=30,
        verify_timeout=30,
        run_id=run_id,
    )


def _write_contract(tmp_path: Path, tasks) -> Path:
    contract = tmp_path / "tasks.yaml"
    write_tasks(contract, PlanBundle(tasks=tasks))
    return contract


def test_manual_engine_run_acquires_repo_lock_and_blocks_on_conflict(
    repo: Path, tasks, tmp_path: Path
):
    token, _ = acquire_repo_lock(
        repo, kind="queue", owner_id="q-conflict", queue_id="q-conflict"
    )
    try:
        with pytest.raises(RepoLockBusy):
            Engine(_engine_config(repo, tasks)).run()
        assert repo_lock_info(repo)["queue_id"] == "q-conflict"
        assert not (repo / ".waker" / "runs").exists()
    finally:
        release_repo_lock(repo, token)

    result = Engine(_engine_config(repo, tasks)).run()
    assert result.diagnosis.name == "DONE"
    assert repo_lock_info(repo) is None

    # CLI foreground path also maps a live repo lock to exit code 2.
    contract = _write_contract(tmp_path, tasks)
    token, _ = acquire_repo_lock(
        repo, kind="queue", owner_id="q-conflict", queue_id="q-conflict"
    )
    try:
        code = main(
            [
                "run",
                "--repo",
                str(repo),
                "--tasks",
                str(contract),
                "--agent",
                fake_agent("good"),
                "--test",
                exists_cmd("src/a.txt", "src/b.txt"),
                "--adapter",
                "generic",
            ]
        )
        assert code == 2
    finally:
        release_repo_lock(repo, token)


def test_engine_adopts_token_for_queue_child(
    repo: Path, tasks, monkeypatch
):
    token, _ = acquire_queue_repo_lock(
        repo, "q-child", run_id="child-run"
    )
    monkeypatch.setenv(REPO_LOCK_TOKEN_ENV, token)
    result = Engine(_engine_config(repo, tasks, run_id="child-run")).run()
    assert result.diagnosis.name == "DONE"
    assert repo_lock_info(repo) is None


def test_manual_start_passes_token_and_updates_child_pid(
    repo: Path, tasks, tmp_path: Path, monkeypatch, capsys
):
    contract = _write_contract(tmp_path, tasks)
    calls: list[dict] = []
    tokens: list[str] = []

    def fake_start_detached(repo_arg, run_args, run_id=None, *, env_extra=None):
        calls.append(
            {
                "repo": Path(repo_arg),
                "run_args": list(run_args),
                "run_id": run_id,
                "env_extra": dict(env_extra or {}),
            }
        )
        token = (env_extra or {}).get(REPO_LOCK_TOKEN_ENV)
        assert token
        tokens.append(token)
        info = repo_lock_info(repo)
        assert info is not None
        assert info["pid"] == os.getpid()
        assert info["kind"] == "manual"
        return {"pid": 4321, "run_id": run_id, "log": "log", "argv": []}

    monkeypatch.setattr("waker.cli.start_detached", fake_start_detached)
    code = main(
        [
            "start",
            "--repo",
            str(repo),
            "--tasks",
            str(contract),
            "--agent",
            "true",
            "--adapter",
            "generic",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "Running in the background" in out
    assert calls and calls[0]["env_extra"][REPO_LOCK_TOKEN_ENV] == tokens[0]
    info = repo_lock_info(repo)
    assert info is not None
    assert info["pid"] == 4321
    assert info["token"] == tokens[0]
    assert release_repo_lock(repo, tokens[0]) is True


def test_manual_start_spawn_failure_releases_lock(
    repo: Path, tasks, tmp_path: Path, monkeypatch, capsys
):
    contract = _write_contract(tmp_path, tasks)

    def fail_start(*_args, **_kwargs):
        raise RuntimeError("spawn failed")

    monkeypatch.setattr("waker.cli.start_detached", fail_start)
    code = main(
        [
            "start",
            "--repo",
            str(repo),
            "--tasks",
            str(contract),
            "--agent",
            "true",
            "--adapter",
            "generic",
        ]
    )
    assert code == 1
    assert "spawn failed" in capsys.readouterr().err
    assert repo_lock_info(repo) is None


def test_manual_start_blocked_by_queue_lock(
    repo: Path, tasks, tmp_path: Path, monkeypatch, capsys
):
    contract = _write_contract(tmp_path, tasks)
    token, _ = acquire_queue_repo_lock(repo, "q-busy", run_id="run-q")
    called: list[bool] = []

    def fake_start(*_args, **_kwargs):
        called.append(True)
        raise AssertionError("must not spawn while lock is busy")

    monkeypatch.setattr("waker.cli.start_detached", fake_start)
    try:
        code = main(
            [
                "start",
                "--repo",
                str(repo),
                "--tasks",
                str(contract),
                "--agent",
                "true",
                "--adapter",
                "generic",
            ]
        )
        assert code == 2
        assert "locked by queue" in capsys.readouterr().err
        assert not called
        assert repo_lock_info(repo)["queue_id"] == "q-busy"
    finally:
        release_repo_lock(repo, token)


def test_stop_run_falls_back_to_run_lock_pid_when_daemon_record_missing(
    repo: Path, monkeypatch
):
    paths = repo / ".waker" / "runs" / "run-fallback"
    paths.mkdir(parents=True, exist_ok=True)
    (paths / "run.lock").write_text("4242\nnow\nrun-fallback\n", encoding="utf-8")
    killed: list[int] = []
    monkeypatch.setattr("waker.daemon.kill_tree", lambda pid: killed.append(pid))
    monkeypatch.setattr("waker.winproc.pid_alive", lambda pid: pid == 4242)

    assert daemon.stop_run(repo, "run-fallback") is True
    assert killed == [4242]
    assert not (paths / "run.lock").exists()
