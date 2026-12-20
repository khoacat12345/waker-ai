#!/usr/bin/env python3
"""Deterministic verification hooks for self-dogfood Night Queue jobs."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def _night_sections() -> tuple[list[str], list[str]]:
    paths = [
        ROOT / "src/waker/skill_templates/opencode/SKILL.md",
        ROOT / "src/waker/skill_templates/claude/SKILL.md",
        ROOT / "src/waker/skill_templates/gemini/SKILL.md",
        ROOT / "src/waker/skill_templates/generic/AGENTS.md",
        ROOT / ".opencode/skills/waker/SKILL.md",
    ]
    texts = [path.read_text(encoding="utf-8") for path in paths]
    sections: list[str] = []
    for path, text in zip(paths, texts):
        assert "## Night Queue" in text, f"missing Night Queue section: {path}"
        sections.append(text[text.index("## Night Queue") :])
    for index in range(1, len(sections)):
        assert sections[index] == sections[0], (
            f"Night Queue section differs from opencode template: {paths[index]}"
        )
    assert texts[0] == texts[-1], (
        "opencode template and .opencode mirror differ"
    )
    return texts, sections


def check_j1() -> None:
    text = _read("docs/NIGHT_QUEUE_RUNBOOK.md")
    required = [
        "@waker queue setup",
        "ALWAYS ASK BACK",
        "Run overnight?",
        "queue arm",
        "queue watch",
        "--watch-window",
        "queue go",
        "auto-resume",
        "stop_on_failure",
        "events.jsonl",
        "report.md",
    ]
    missing = [token for token in required if token not in text]
    assert not missing, f"runbook missing tokens: {missing}"
    assert "docs/NIGHT_QUEUE_RUNBOOK.md" in _read("README.md"), (
        "README.md must link docs/NIGHT_QUEUE_RUNBOOK.md"
    )


def check_j2() -> None:
    _texts, sections = _night_sections()
    flat = " ".join(sections[0].split())
    lower = flat.lower()
    assert "@waker queue go" in flat, "skill missing @waker queue go"
    assert "--watch-window" in flat, "skill missing --watch-window rule"
    assert "exactly one all-nighter window" in lower, (
        "skill must require exactly one All-Nighter window"
    )
    assert "never open" in lower and "per job/sub-phase" in lower, (
        "skill must forbid opening a window per job/sub-phase"
    )
    readme = " ".join(_read("README.md").split())
    assert "@waker queue go" in readme, "README missing @waker queue go"
    assert "--watch-window" in readme, "README missing --watch-window"
    assert "All-Nighter window" in readme, "README missing one-window rule"


def check_j3() -> None:
    from waker.cli import build_parser

    parser = build_parser()
    cases = [
        (["start", "--repo", ".", "--watch-window"], "watch_window"),
        (
            ["queue", "run", "--repo", ".", "--detach", "--watch-window"],
            "watch_window",
        ),
        (
            ["queue", "resume", "--repo", ".", "--detach", "--watch-window"],
            "watch_window",
        ),
        (["queue", "watch", "--repo", ".", "--window"], "window"),
    ]
    for argv, attr in cases:
        args = parser.parse_args(argv)
        assert getattr(args, attr, False), f"missing flag for {argv}"

    # A legacy finding in a baseline snapshot must not turn into a new
    # blocker just because the file grew or shifted; new files/symbols still fail.
    from waker import ui_queue
    for forbidden in (
        "src/waker/queue_cli.py",
        "src/waker/queue_cli_control.py",
        "src/waker/ui_queue_deck.py",
    ):
        assert not (ROOT / forbidden).exists(), (
            f"unscoped refactor file must not be created: {forbidden}"
        )

    opener = getattr(ui_queue, "open_queue_watch_window", None)
    assert callable(opener), "ui_queue.open_queue_watch_window is missing"

    calls: list[list[str]] = []

    class FakeProcess:
        pid = 4242

    old_platform = ui_queue.sys.platform
    old_popen = ui_queue.winproc.popen_visible
    old_alive = ui_queue.winproc.pid_alive
    try:
        ui_queue.sys.platform = "win32"
        ui_queue.winproc.popen_visible = (
            lambda command, **kwargs: calls.append(command) or FakeProcess()
        )
        ui_queue.winproc.pid_alive = lambda pid: pid == 4242
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = Path(temp_dir)
            assert opener(repo) == "opened"
            assert opener(repo) == "already_open"
            assert len(calls) == 1, f"window opened more than once: {calls}"
            marker = repo / ".waker" / "queue" / "watch.window"
            assert marker.exists(), "queue watch.window marker missing"
            command = calls[0]
            joined = " ".join(command)
            assert "cmd.exe" in command
            assert "Waker All-Nighter" in command
            assert "queue" in command and "watch" in command
            assert "--hold" in command
            assert "--repo" in command
            assert len(joined) > 0
    finally:
        ui_queue.sys.platform = old_platform
        ui_queue.winproc.popen_visible = old_popen
        ui_queue.winproc.pid_alive = old_alive


def check_j4() -> None:
    from waker import queue as queue_store

    settings_dict = {
        "adapter": "generic",
        "agent_command": "gemini -p {prompt}",
    }
    spec = queue_store.QueueSpec.from_dict(
        {
            "version": 1,
            "settings": settings_dict,
            "jobs": [{"id": "j1", "prompt": "do thing"}],
        },
        repo=ROOT,
    )
    assert spec.settings.agent_command == "gemini -p {prompt}", (
        "QueueSettings.agent_command not parsed"
    )
    args = queue_store._queue_build_run_args(
        ROOT,
        spec.jobs[0],
        spec.settings,
        queue_store.queue_paths(ROOT),
    )
    assert "--agent" in args, f"missing --agent in run args: {args}"
    assert args[args.index("--agent") + 1] == "gemini -p {prompt}"

    spec_job = queue_store.QueueSpec.from_dict(
        {
            "version": 1,
            "settings": {"adapter": "generic"},
            "jobs": [
                {
                    "id": "j2",
                    "prompt": "other",
                    "agent_command": "gemini -p --resume {session} {prompt}",
                }
            ],
        },
        repo=ROOT,
    )
    assert spec_job.jobs[0].agent_command == (
        "gemini -p --resume {session} {prompt}"
    )
    args_job = queue_store._queue_build_run_args(
        ROOT,
        spec_job.jobs[0],
        spec_job.settings,
        queue_store.queue_paths(ROOT),
    )
    assert args_job[args_job.index("--agent") + 1] == (
        "gemini -p --resume {session} {prompt}"
    )

    for factory, payload in (
        (queue_store.QueueSettings.from_dict, {"agent_command": 123}),
        (queue_store.QueueSettings.from_dict, {"agent_command": "  "}),
    ):
        try:
            factory(payload)
        except ValueError:
            pass
        else:
            raise AssertionError(
                f"invalid agent_command accepted: {payload!r}"
            )

    readme = _read("README.md")
    assert "agent_command" in readme, "README missing agent_command docs"
    assert "gemini -p" in readme, "README missing Gemini example"


CHECKS = {
    "j1": check_j1,
    "j2": check_j2,
    "j3": check_j3,
    "j4": check_j4,
}


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1 or args[0] not in CHECKS:
        print("usage: dogfood_verify.py j1|j2|j3|j4", file=sys.stderr)
        return 2
    name = args[0]
    try:
        CHECKS[name]()
    except Exception as exc:  # noqa: BLE001 - verifier reports clearly
        print(f"FAIL {name}: {exc}", file=sys.stderr)
        return 1
    print(f"OK {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
