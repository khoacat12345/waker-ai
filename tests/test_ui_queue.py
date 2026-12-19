from __future__ import annotations

import io
import json
import os
from dataclasses import replace
from pathlib import Path

from rich.console import Console

from waker import queue as queue_store
from waker import ui
from waker.models import Task
from waker.state import RunPaths, RunState, utcnow
from waker.ui import WakerViewModel, build_cyber_deck
from waker.ui_deck import BeamPanel
from waker.ui_queue import (
    QueueJobView,
    QueueViewModel,
    build_night_queue_deck,
    mini_queue_line,
    open_queue_watch_window,
    watch_queue,
)


def _spec(repo: Path, job_count: int = 5) -> queue_store.QueueSpec:
    jobs = [
        {
            "id": f"j{index}",
            "title": (
                "build status endpoint"
                if index == 3
                else f"night job {index}"
            ),
            "prompt": f"do job {index}",
        }
        for index in range(1, job_count + 1)
    ]
    spec = queue_store.QueueSpec.from_dict(
        {
            "version": 1,
            "settings": {
                "adapter": "generic",
                "window": "23:00-07:00",
                "max_total_cost_usd": 3.0,
                "poll_interval_sec": 0.01,
            },
            "jobs": jobs,
        },
        repo=repo,
    )
    queue_store.save_queue_spec(repo, spec)
    return spec


def _make_run(repo: Path, run_id: str) -> RunPaths:
    paths = RunPaths(repo, run_id)
    paths.root.mkdir(parents=True, exist_ok=True)
    state = RunState(
        run_id=run_id,
        repo=str(repo),
        prompt="Implement build status endpoint",
        agent_command="opencode run",
        test_command=None,
        baseline_commit="",
        baseline_test_hash="",
        test_globs=[],
        started_at=utcnow(),
        tasks=[
            Task(
                id="T1",
                desc="API endpoint",
                phase="P1",
                scope=["server/api.mjs"],
                verify="pytest -q",
            ).to_dict(),
            Task(
                id="T2",
                desc="UI recovery",
                phase="P2",
                scope=["src/ui.tsx"],
                verify="pytest -q",
            ).to_dict(),
        ],
        phases=[
            {"id": "P1", "name": "Plan", "budget": "15m"},
            {"id": "P2", "name": "Build", "budget": "30m"},
        ],
        phase_id="P2",
        phase_status="running",
        phase_statuses={"P1": "completed", "P2": "running"},
        phase_elapsed={"P2": 252},
        session_id="ses_1a2b",
        status="running",
        adapter="opencode",
        model="deepseek-v4.1-flash",
    )
    state.save(paths.state)
    paths.ledger.write_text(
        json.dumps(
            {
                "tasks": {
                    "T1": {
                        "status": "done",
                        "evidence": {
                            "files": ["server/api.mjs"],
                            "gate": "pass",
                        },
                    },
                    "T2": {
                        "status": "pending",
                        "evidence": None,
                    },
                },
                "test": {"exit_code": 0},
                "quality": {
                    "score": 92,
                    "grade": "A",
                    "errors": 0,
                    "warnings": 0,
                },
            }
        ),
        encoding="utf-8",
    )
    paths.events.write_text(
        json.dumps(
            {
                "t": "diagnose",
                "ts": "2026-12-18T01:20:00+00:00",
                "kick": 0,
                "label": "ALIVE",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    return paths


def _make_queue_fixture(repo: Path, run_id: str = "r1a2b3c4") -> None:
    _spec(repo, job_count=5)
    _make_run(repo, run_id)
    now = utcnow()
    state = queue_store.QueueState(
        queue_id="q-4f2a",
        repo=str(repo),
        status="running",
        started_at=now,
        pid=os.getpid(),
        current_job_id="j3",
        current_run_id=run_id,
        window={"start": "23:00", "end": "07:00"},
        total_cost_usd=0.42,
        tokens=None,
        jobs={
            "j1": queue_store.QueueJobState(
                status="done",
                title="night job 1",
                order=1,
                attempt=1,
                run_id="r1111111",
                cost_usd=0.08,
                diagnosis="DONE",
                started_at=now,
                ended_at=now,
            ),
            "j2": queue_store.QueueJobState(
                status="done",
                title="night job 2",
                order=2,
                attempt=1,
                run_id="r2222222",
                cost_usd=0.20,
                diagnosis="DONE",
                started_at=now,
                ended_at=now,
            ),
            "j3": queue_store.QueueJobState(
                status="running",
                title="build status endpoint",
                order=3,
                attempt=1,
                run_id=run_id,
                cost_usd=0.14,
                started_at=now,
            ),
            "j4": queue_store.QueueJobState(
                status="armed",
                title="night job 4",
                order=4,
                depends_on=["j3"],
            ),
            "j5": queue_store.QueueJobState(
                status="armed",
                title="night job 5",
                order=5,
            ),
        },
    )
    queue_store.save_queue_state(repo, state)
    queue_store.append_event(
        repo,
        {
            "ts": "2026-12-18T01:22:00+00:00",
            "event": "job.started",
            "job_id": "j3",
            "run_id": run_id,
            "attempt": 1,
        },
    )
    queue_store.append_event(
        repo,
        {
            "ts": "2026-12-18T01:23:00+00:00",
            "event": "job.finished",
            "job_id": "j2",
            "run_id": "r2222222",
            "status": "done",
            "diagnosis": "DONE",
            "cost_usd": 0.20,
            "kicks": 1,
        },
    )


def _alive(monkeypatch) -> None:
    monkeypatch.setattr(
        queue_store.winproc, "pid_alive", lambda _pid: True
    )


def _render(view: QueueViewModel, **kwargs) -> str:
    console = Console(width=kwargs.pop("width", 120), record=True, force_terminal=True)
    console.print(build_night_queue_deck(view, **kwargs))
    return console.export_text()


def test_night_queue_deck_running_uses_old_beam_and_panels(
    repo: Path, monkeypatch
):
    _make_queue_fixture(repo)
    _alive(monkeypatch)

    view = QueueViewModel.from_repo(repo)
    assert view.queue_id == "q-4f2a"
    assert view.status == "running"
    assert view.active_job is not None
    assert view.active_job.id == "j3"
    assert view.active_job.title == "build status endpoint"
    assert view.done == 2
    assert view.total == 5
    assert view.window == "23:00-07:00"
    assert view.max_total_cost_usd == 3.0
    assert view.daemon_alive is True
    assert view.active_run is not None
    assert len(view.events) == 2

    deck = build_night_queue_deck(view, compact=False, frame=0, fx=True)
    assert isinstance(deck, BeamPanel)
    assert deck.beam is True
    assert deck.border_style == ui._DECK_BORDER

    console = Console(width=120, record=True, force_terminal=True)
    console.print(deck)
    text = console.export_text()
    assert "ALL-NIGHTER" in text
    assert "q-4f2a" in text
    assert "RUNNING" in text
    assert "NIGHT LADDER" in text
    assert "j3" in text
    assert "build status endpoint" in text
    assert "ACTIVE JOB" in text
    assert "PHASE 2/2" in text
    assert "PIPELINE TASKS" in text
    assert "WATCHDOG TELEMETRY" in text
    assert "REALTIME EVENT STREAM" in text
    assert "NIGHT FEED" in text
    assert "job.started" in text
    assert "$0.4200 / $3.00" in text
    assert "23:00-07:00" in text
    assert "repo.lock" in text
    assert "Ctrl+C" in text
    assert "WAKER CYBER-DECK" not in text

    no_fx = build_night_queue_deck(view, compact=False, frame=0, fx=False)
    assert no_fx.beam is False
    # The old deck stays intact and independent.
    old = build_cyber_deck(view.active_run, compact=False, frame=0, fx=True)
    assert isinstance(old, BeamPanel)
    assert old.beam is True

    compact_text = _render(
        view, compact=True, frame=0, fx=True, width=80
    )
    assert "ALL-NIGHTER" in compact_text
    assert "LADDER" in compact_text
    assert "ACTIVE JOB" in compact_text
    assert "PIPELINE TASKS" in compact_text
    assert "WATCHDOG TELEMETRY" in compact_text
    lines = compact_text.splitlines()
    assert len(lines) <= 24
    assert max(len(line) for line in lines) <= 80
    # Footer and compact key labels stay visible.
    assert "Ctrl+C" in compact_text


def test_night_queue_terminal_states_control_beam_and_border(
    repo: Path, monkeypatch
):
    _make_queue_fixture(repo)
    _alive(monkeypatch)
    base = QueueViewModel.from_repo(repo)

    completed = replace(
        base,
        status="completed",
        daemon_alive=False,
        current_job_id=None,
        current_run_id=None,
        active_run=None,
    )
    deck = build_night_queue_deck(completed, compact=False, frame=0, fx=True)
    assert deck.border_style == ui._DECK_GREEN
    assert deck.beam is False
    assert "COMPLETED" in _render(completed, compact=False)

    failed = replace(completed, status="failed", pause_reason=None)
    deck = build_night_queue_deck(failed, compact=False, frame=0, fx=True)
    assert deck.border_style == ui._DECK_RED
    assert deck.beam is False

    completed_errors = replace(
        completed, status="completed_with_errors"
    )
    deck = build_night_queue_deck(
        completed_errors, compact=False, frame=0, fx=True
    )
    assert deck.border_style == ui._DECK_ORANGE
    assert deck.beam is False

    paused = replace(
        base,
        status="paused",
        pause_reason="manual",
        daemon_alive=False,
        active_run=None,
    )
    deck = build_night_queue_deck(paused, compact=False, frame=0, fx=True)
    assert deck.border_style == ui._DECK_YELLOW
    assert deck.beam is False
    paused_text = _render(paused, compact=False)
    assert "PAUSED" in paused_text
    assert "reason manual" in paused_text

    waiting = replace(paused, status="waiting_window", pause_reason=None)
    deck = build_night_queue_deck(waiting, compact=False, frame=0, fx=True)
    assert deck.border_style == ui._DECK_YELLOW
    assert deck.beam is False

    dead = replace(base, daemon_alive=False, active_run=None)
    deck = build_night_queue_deck(dead, compact=False, frame=0, fx=True)
    assert deck.border_style == ui._DECK_YELLOW
    assert deck.beam is False
    dead_text = _render(dead, compact=False)
    assert "DAEMON DEAD" in dead_text
    assert "stale state" in dead_text

    warnings_view = replace(
        base,
        active_run=replace(
            base.active_run,
            quality={"score": 76, "grade": "C", "errors": 0, "warnings": 8},
        ),
    )
    deck = build_night_queue_deck(
        warnings_view, compact=False, frame=0, fx=True
    )
    assert deck.border_style == ui._DECK_ORANGE
    assert deck.beam is True


def test_night_queue_empty_repo_is_safe_and_mini_line(tmp_path: Path):
    view = QueueViewModel.from_repo(tmp_path)
    assert view.status == "idle"
    assert view.queue_id is None
    assert view.jobs == ()
    assert view.active_run is None

    deck = build_night_queue_deck(view, compact=True, frame=0, fx=True)
    assert deck.beam is False
    text = _render(view, compact=True, width=80)
    assert "ALL-NIGHTER" in text
    assert "IDLE" in text
    assert "no jobs" in text
    assert "No active job" in text
    assert "Ctrl+C" in text
    wide_text = _render(view, compact=False, width=120)
    assert "no jobs" in wide_text
    assert "No queue jobs" in wide_text

    line = mini_queue_line(view)
    assert line == "waker queue - \u00b7 IDLE \u00b7 0/0 jobs done \u00b7 cost $0.0000"
    assert "\x1b" not in line


def test_night_queue_ladder_limit_keeps_active_job_visible(
    repo: Path, monkeypatch
):
    _make_queue_fixture(repo)
    _alive(monkeypatch)
    base = QueueViewModel.from_repo(repo)
    jobs = list(base.jobs)
    for index in (6, 7):
        jobs.append(
            QueueJobView(
                id=f"j{index}",
                order=index,
                title=f"night job {index}",
                status="running" if index == 6 else "armed",
            )
        )
    view = replace(base, jobs=tuple(jobs), current_job_id="j6")
    text = _render(view, compact=False, ladder_limit=4)
    assert "showing 4/7" in text
    assert "j6" in text
    assert "night job 6" in text
    assert "j7" not in text


def test_queue_watch_done_renders_static_without_live(
    repo: Path, monkeypatch
):
    _make_queue_fixture(repo)
    _alive(monkeypatch)
    state = queue_store.load_queue_state(repo)
    state.status = "completed"
    state.current_job_id = None
    state.current_run_id = None
    queue_store.save_queue_state(repo, state)

    class TTYBuffer(io.StringIO):
        def isatty(self) -> bool:
            return True

    console = Console(width=120, height=34, record=True, force_terminal=True)
    monkeypatch.setattr("rich.console.Console", lambda: console)
    monkeypatch.setattr(
        "rich.live.Live",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("completed queue must not use Live")
        ),
    )
    monkeypatch.setattr("waker.ui_queue.sys.stdout", TTYBuffer())

    watch_queue(repo, hold=False)
    text = console.export_text()
    assert "ALL-NIGHTER" in text
    assert "COMPLETED" in text
    assert "NIGHT LADDER" in text
    assert "Ctrl+C" in text
    assert 0 < len(text.splitlines()) <= 30


def test_queue_watch_hold_waits_only_on_tty(repo: Path, monkeypatch):
    _make_queue_fixture(repo)
    _alive(monkeypatch)
    state = queue_store.load_queue_state(repo)
    state.status = "completed"
    queue_store.save_queue_state(repo, state)

    class TTYBuffer(io.StringIO):
        def isatty(self) -> bool:
            return True

    console = Console(width=120, height=34, record=True, force_terminal=True)
    waits: list[str] = []
    monkeypatch.setattr("rich.console.Console", lambda: console)
    monkeypatch.setattr(
        "builtins.input", lambda prompt: waits.append(prompt)
    )
    monkeypatch.setattr("waker.ui_queue.sys.stdout", TTYBuffer())
    watch_queue(repo, hold=True)
    assert len(waits) == 1
    assert "Press Enter" in waits[0]

    class NonTTY(io.StringIO):
        def isatty(self) -> bool:
            return False

    waits.clear()
    monkeypatch.setattr("waker.ui_queue.sys.stdout", NonTTY())
    watch_queue(repo, hold=True, mini=True)
    assert waits == []


def test_queue_watch_live_loop_updates_and_renders_final(
    repo: Path, monkeypatch
):
    _make_queue_fixture(repo)
    _alive(monkeypatch)
    running = QueueViewModel.from_repo(repo)
    completed = replace(
        running,
        status="completed",
        daemon_alive=False,
        current_job_id=None,
        current_run_id=None,
        active_run=None,
    )
    calls = {"count": 0}

    def fake_from_repo(_repo):
        calls["count"] += 1
        return running if calls["count"] == 1 else completed

    monkeypatch.setattr(
        "waker.ui_queue.QueueViewModel.from_repo",
        staticmethod(fake_from_repo),
    )

    class TTYBuffer(io.StringIO):
        def isatty(self) -> bool:
            return True

    class FakeLive:
        instances: list["FakeLive"] = []

        def __init__(self, renderable, **kwargs):
            self.initial = renderable
            self.kwargs = kwargs
            self.updates: list[object] = []
            FakeLive.instances.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def update(self, renderable, refresh=False):
            self.updates.append(renderable)

    console = Console(width=120, height=34, record=True, force_terminal=True)
    monkeypatch.setattr("rich.console.Console", lambda: console)
    monkeypatch.setattr("rich.live.Live", FakeLive)
    monkeypatch.setattr("waker.ui_queue.sys.stdout", TTYBuffer())
    monkeypatch.setattr("waker.ui_queue.time.sleep", lambda _seconds: None)

    watch_queue(repo, interval=0.2, hold=False)
    assert len(FakeLive.instances) == 1
    live = FakeLive.instances[0]
    assert live.kwargs["refresh_per_second"] == 10
    assert live.kwargs["screen"] is True
    assert live.updates
    text = console.export_text()
    assert "ALL-NIGHTER" in text
    assert "COMPLETED" in text


def test_open_queue_watch_window_is_single_and_idempotent(
    tmp_path: Path, monkeypatch
):
    from waker import ui_queue

    calls: list[list[str]] = []

    class FakeProcess:
        pid = 4242

    monkeypatch.setattr(ui_queue.sys, "platform", "win32")
    monkeypatch.setattr(
        ui_queue.winproc,
        "popen_visible",
        lambda command, **kwargs: calls.append(command) or FakeProcess(),
    )
    monkeypatch.setattr(
        ui_queue.winproc, "pid_alive", lambda pid: pid == 4242
    )

    assert open_queue_watch_window(tmp_path) == "opened"
    assert len(calls) == 1
    command = calls[0]
    assert "cmd.exe" in command
    assert "Waker All-Nighter" in command
    assert "queue" in command and "watch" in command
    assert "--repo" in command
    assert "--hold" in command
    assert open_queue_watch_window(tmp_path) == "already_open"
    assert len(calls) == 1

    marker = queue_store.queue_paths(tmp_path).root / "watch.window"
    marker.write_text('{"pid": 999, "started": 1}', encoding="utf-8")
    assert open_queue_watch_window(tmp_path, no_fx=True) == "opened"
    assert len(calls) == 2
    assert "--no-fx" in calls[1]

    monkeypatch.setattr(ui_queue.sys, "platform", "linux")
    marker.unlink()
    assert open_queue_watch_window(tmp_path) == "unavailable"


def test_queue_run_detach_watch_window_opens_once(
    repo: Path, monkeypatch, capsys
):
    from waker import cli as waker_cli

    _make_queue_fixture(repo)
    spawned: list[tuple[str, list[str]]] = []
    opened: list[tuple[Path, dict]] = []

    def fake_spawn(repo_arg, queue_id, extra_args=None):
        spawned.append((queue_id, list(extra_args or [])))
        return {
            "pid": 4321,
            "queue_id": queue_id,
            "log": "log",
            "argv": [],
        }

    def fake_open(repo_arg, **kwargs):
        opened.append((repo_arg, kwargs))
        return "opened"

    monkeypatch.setattr(
        queue_store, "start_queue_detached", fake_spawn
    )
    monkeypatch.setattr(
        "waker.ui_queue.open_queue_watch_window", fake_open
    )
    code = waker_cli.main(
        [
            "queue",
            "run",
            "--repo",
            str(repo),
            "--detach",
            "--watch-window",
        ]
    )
    assert code == 0
    assert len(spawned) == 1
    assert "--watch-window" not in spawned[0][1]
    assert opened == [(repo, {"no_fx": False, "hold": True})]
    out = capsys.readouterr().out
    assert "Waker All-Nighter opened in a separate terminal." in out


def test_watch_window_flags_parse():
    from waker.cli import build_parser

    parser = build_parser()
    args = parser.parse_args(["start", "--repo", ".", "--watch-window"])
    assert args.watch_window is True
    args = parser.parse_args(
        ["queue", "run", "--repo", ".", "--detach", "--watch-window"]
    )
    assert args.watch_window is True
    args = parser.parse_args(
        ["queue", "resume", "--repo", ".", "--detach", "--watch-window"]
    )
    assert args.watch_window is True
    args = parser.parse_args(["queue", "watch", "--repo", ".", "--window"])
    assert args.window is True


def test_queue_watch_cli_flags_and_mini(capsys, tmp_path: Path):
    from waker.cli import build_parser, main

    args = build_parser().parse_args(
        [
            "queue",
            "watch",
            "--repo",
            ".",
            "--interval",
            "0.5",
            "--no-fx",
            "--mini",
            "--hold",
        ]
    )
    assert args.queue_command == "watch"
    assert args.interval == 0.5
    assert args.no_fx is True
    assert args.mini is True
    assert args.hold is True

    code = main(["queue", "watch", "--repo", str(tmp_path), "--mini"])
    out = capsys.readouterr().out
    assert code == 0
    assert out.startswith("waker queue - \u00b7 IDLE")
    assert "\x1b" not in out
