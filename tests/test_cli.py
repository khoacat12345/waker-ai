from __future__ import annotations

import json
from pathlib import Path

from conftest import exists_cmd, fake_agent

from waker.cli import main
from waker.engine import Engine, EngineConfig
from waker.models import Task


def test_plan_writes_contract(tmp_path: Path, repo: Path, capsys):
    out = tmp_path / "tasks.yaml"
    code = main(
        [
            "plan",
            "--prompt",
            "Phase 1: auth, scope: src/**, verify: pytest tests/auth -q",
            "--out",
            str(out),
            "--repo",
            str(repo),
        ]
    )
    assert code == 0
    text = out.read_text(encoding="utf-8")
    assert "T1" in text
    assert "pytest tests/auth -q" in text
    capsys.readouterr()


def test_watch_cli_accepts_hold():
    from waker.cli import build_parser

    args = build_parser().parse_args(
        ["watch", "--repo", ".", "--run", "abc", "--hold", "--mini"]
    )
    assert args.hold is True
    assert args.mini is True


def test_run_parser_accepts_checkpoint_mode():
    from waker.cli import build_parser

    args = build_parser().parse_args(["run", "--checkpoint", "off"])
    assert args.checkpoint == "off"


def test_run_parser_accepts_test_glob_flags():
    from waker.cli import build_parser

    args = build_parser().parse_args(
        [
            "run",
            "--test-globs",
            "tests/**",
            "--test-globs",
            "**/*_test.py",
            "--test-config-globs",
            "pyproject.toml",
        ]
    )
    assert args.test_globs == ["tests/**", "**/*_test.py"]
    assert args.test_config_globs == ["pyproject.toml"]


def test_watch_mini_returns_one_line(tmp_path: Path, capsys):
    from waker.state import RunPaths, RunState

    paths = RunPaths(tmp_path, "r1")
    paths.root.mkdir(parents=True)
    state = RunState(
        run_id="r1",
        repo=str(tmp_path),
        prompt="",
        agent_command="true",
        test_command=None,
        baseline_commit="",
        baseline_test_hash="",
        test_globs=[],
        started_at="now",
        tasks=[],
        session_id="ses_r1",
        status="DONE",
        diagnosis="DONE",
    )
    state.save(paths.state)

    code = main(["watch", "--repo", str(tmp_path), "--run", "r1", "--mini"])
    assert code == 0
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    assert "waker r1" in lines[0]


def test_plan_phases_auto_json(tmp_path: Path, repo: Path, capsys):
    out = tmp_path / "tasks.yaml"
    code = main(
        [
            "plan",
            "--prompt",
            "Phase 1: auth, scope: src/auth/**, verify: pytest tests/auth -q\n"
            "Phase 2: pay, scope: src/pay/**, verify: pytest tests/pay -q",
            "--phases",
            "auto",
            "--profile",
            "small",
            "--json",
            "--out",
            str(out),
            "--repo",
            str(repo),
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["profile"] == "small"
    assert [phase["id"] for phase in payload["phases"]] == ["P1", "P2"]
    assert [task["phase"] for task in payload["tasks"]] == ["P1", "P2"]
    assert all(phase["budget"].endswith("s") or phase["budget"].endswith("m") for phase in payload["phases"])


def test_plan_small_fast_path_uses_none(tmp_path: Path, repo: Path, capsys):
    out = tmp_path / "tasks.yaml"
    code = main(
        [
            "plan",
            "--prompt",
            "Thêm nút Logout, scope: src/ui/**, verify: pytest tests/ui -q",
            "--phases",
            "none",
            "--json",
            "--out",
            str(out),
            "--repo",
            str(repo),
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert "phases" not in payload
    assert payload["tasks"][0]["phase"] == "P1"


def test_plan_phases_manual_keeps_supplied_phase_fields(tmp_path: Path, repo: Path, capsys):
    out = tmp_path / "tasks.yaml"
    code = main(
        [
            "plan",
            "--prompt",
            "Phase 1: auth, scope: src/auth/**, verify: pytest tests/auth -q\n"
            "Phase 2: pay, scope: src/pay/**, verify: pytest tests/pay -q",
            "--phases",
            "manual",
            "--json",
            "--out",
            str(out),
            "--repo",
            str(repo),
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert "phases" not in payload
    assert [task["phase"] for task in payload["tasks"]] == ["1", "2"]


def test_lint_returns_two_on_errors(tmp_path: Path, repo: Path, capsys):
    bad = tmp_path / "bad.yaml"
    bad.write_text("- id: T1\n  desc: x\n", encoding="utf-8")
    code = main(["lint", "--tasks", str(bad), "--repo", str(repo)])
    assert code == 2
    assert "missing" in capsys.readouterr().out


def _run_good(repo: Path, tasks: list[Task]):
    config = EngineConfig(
        repo=str(repo),
        tasks=tasks,
        agent_command=fake_agent("good"),
        test_command=exists_cmd("src/a.txt", "src/b.txt"),
        max_kicks=1,
        turn_timeout=30,
        verify_timeout=30,
    )
    return Engine(config).run()


def test_run_persists_custom_test_globs(
    repo: Path, tasks: list[Task], tmp_path: Path, capsys
):
    from waker.models import PlanBundle
    from waker.planner import write_tasks
    from waker.state import RunPaths, RunState, latest_run

    contract = tmp_path / "tasks.yaml"
    write_tasks(contract, PlanBundle(tasks=tasks))
    code = main(
        [
            "run",
            "--repo",
            str(repo),
            "--tasks",
            str(contract),
            "--test",
            exists_cmd("src/a.txt", "src/b.txt"),
            "--agent",
            fake_agent("good"),
            "--adapter",
            "generic",
            "--test-globs",
            "tests/**",
            "--test-config-globs",
            "pytest.ini",
        ]
    )
    assert code == 0
    capsys.readouterr()

    run_id = latest_run(repo)
    assert run_id
    state = RunState.load(RunPaths(repo, run_id).state)
    assert state.test_globs == ["tests/**"]
    assert state.test_config_globs == ["pytest.ini"]


def test_run_profile_large_overrides_old_timeout_defaults(
    repo: Path, tasks: list[Task], tmp_path: Path, capsys
):
    from waker.models import PlanBundle
    from waker.planner import write_tasks
    from waker.state import RunPaths, RunState, latest_run

    contract = tmp_path / "tasks.yaml"
    write_tasks(contract, PlanBundle(tasks=tasks))
    code = main(
        [
            "run",
            "--repo",
            str(repo),
            "--tasks",
            str(contract),
            "--test",
            exists_cmd("src/a.txt", "src/b.txt"),
            "--agent",
            fake_agent("good"),
            "--adapter",
            "generic",
            "--profile",
            "large",
        ]
    )
    assert code == 0
    capsys.readouterr()

    run_id = latest_run(repo)
    assert run_id
    state = RunState.load(RunPaths(repo, run_id).state)
    assert state.profile == "large"
    assert state.max_kicks == 15
    assert state.turn_timeout == 1800
    assert state.verify_timeout == 900
    assert state.freeze_after == 600
    assert state.max_wall_clock == 18000

    code = main(["status", "--repo", str(repo), "--run", run_id, "--format", "json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["profile"] == "large"
    assert payload["timeouts"] == {
        "turn_timeout": 1800,
        "max_wall_clock": 18000,
        "verify_timeout": 900,
        "freeze_after": 600,
    }


def test_status_json_after_run(repo: Path, tasks: list[Task], capsys):
    result = _run_good(repo, tasks)
    capsys.readouterr()
    code = main(["status", "--repo", str(repo), "--format", "json"])
    assert code == 0
    out = capsys.readouterr().out
    assert result.run_id in out
    assert '"DONE"' in out or "DONE" in out
    assert json.loads(out)["phases"] == []


def test_status_json_exposes_all_phases(tmp_path: Path, capsys):
    from waker.state import RunPaths, RunState

    paths = RunPaths(tmp_path, "phase-run")
    paths.root.mkdir(parents=True)
    state = RunState(
        run_id="phase-run",
        repo=str(tmp_path),
        prompt="",
        agent_command="true",
        test_command=None,
        baseline_commit="",
        baseline_test_hash="",
        test_globs=[],
        started_at="now",
        tasks=[
            Task(
                id="T1",
                desc="auth",
                scope=["src/auth/**"],
                verify="true",
                phase="P1",
            ).to_dict(),
            Task(
                id="T2",
                desc="pay",
                scope=["src/pay/**"],
                verify="true",
                phase="P2",
            ).to_dict(),
        ],
        session_id="ses_phase",
        phases=[
            {"id": "P1", "name": "Core", "budget": "1h"},
            {"id": "P2", "name": "Docs", "budget": "2h"},
        ],
        phase_id="P2",
        phase_status="running",
        phase_statuses={"P1": "completed", "P2": "running"},
        phase_elapsed={"P2": 12},
    )
    state.save(paths.state)
    paths.ledger.write_text(
        json.dumps(
            {
                "tasks": {
                    "T1": {"status": "done"},
                    "T2": {"status": "pending"},
                }
            }
        ),
        encoding="utf-8",
    )

    code = main(
        ["status", "--repo", str(tmp_path), "--run", "phase-run", "--format", "json"]
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert [phase["id"] for phase in payload["phases"]] == ["P1", "P2"]
    assert [phase["status"] for phase in payload["phases"]] == [
        "completed",
        "running",
    ]
    assert payload["phase"]["id"] == "P2"
    assert payload["phases"][1]["pending"] == ["T2"]


def test_report_command(repo: Path, tasks: list[Task], capsys):
    _run_good(repo, tasks)
    capsys.readouterr()
    code = main(["report", "--repo", str(repo)])
    assert code == 0
    out = capsys.readouterr().out
    assert "#" in out or "waker" in out


def test_cli_survives_legacy_console_encoding(repo: Path, tasks: list[Task]):
    """Emoji output must not crash on a cp1252 pipe (legacy Windows console)."""
    import os
    import subprocess
    import sys

    _run_good(repo, tasks)
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "cp1252"
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    proc = subprocess.run(
        [sys.executable, "-m", "waker", "status", "--repo", str(repo)],
        env=env,
        capture_output=True,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert b"waker" in proc.stdout


def test_cli_install_skill(tmp_path: Path, capsys):
    code = main(["install-skill", "--for", "opencode", "--dir", str(tmp_path)])
    assert code == 0
    target = tmp_path / ".opencode" / "skills" / "waker" / "SKILL.md"
    assert target.exists()
    text = target.read_text(encoding="utf-8")
    assert "waker" in text.lower()
    assert "waker watch" in text
    assert "Running in the background" in text
    capsys.readouterr()


def test_cli_setup_explicit_provider(tmp_path: Path, capsys):
    code = main(["setup", "--for", "opencode", "--dir", str(tmp_path), "--local"])
    assert code == 0
    assert (tmp_path / ".opencode" / "skills" / "waker" / "SKILL.md").exists()
    out = capsys.readouterr().out
    assert "waker watch" in out
    assert "progress" in out


def test_cli_setup_auto_detects(tmp_path: Path, monkeypatch, capsys):
    from waker.doctor import ToolReport

    monkeypatch.setattr(
        "waker.doctor.detect_tools",
        lambda: [ToolReport("opencode", True, "x", "1.0", "T1", "test")],
    )
    code = main(["setup", "--dir", str(tmp_path), "--local"])
    assert code == 0
    assert (tmp_path / ".opencode" / "skills" / "waker" / "SKILL.md").exists()
    capsys.readouterr()



def test_cli_doctor_json(capsys):
    code = main(["doctor", "--json"])
    assert code == 0
    out = capsys.readouterr().out
    assert '"environment"' in out
    assert '"tools"' in out


def test_cli_dashboard_static(repo: Path, tasks: list[Task], tmp_path: Path, capsys):
    _run_good(repo, tasks)
    capsys.readouterr()
    target = tmp_path / "dash.html"
    code = main(["dashboard", "--repo", str(repo), "--out", str(target)])
    assert code == 0
    assert target.exists()
    assert "waker" in target.read_text(encoding="utf-8").lower()
    capsys.readouterr()



def test_cli_plan_via_opencode(tmp_path: Path, repo: Path, monkeypatch, capsys):
    from waker.models import PlanBundle, Task

    monkeypatch.setattr(
        "waker.llm_plan.generate_contract",
        lambda text, repo_path, model=None, binary=None: PlanBundle(
            tasks=[
                Task(
                    id="T1",
                    desc="auth",
                    scope=["src/auth/**"],
                    verify="pytest tests/auth -q",
                )
            ]
        ),
    )
    out = tmp_path / "tasks.yaml"
    code = main(
        [
            "plan",
            "--via",
            "opencode",
            "--prompt",
            "làm auth",
            "--out",
            str(out),
            "--repo",
            str(repo),
        ]
    )
    assert code == 0
    assert "T1" in out.read_text(encoding="utf-8")
    capsys.readouterr()


def test_cli_detect_json(repo: Path, capsys):
    (repo / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
    code = main(["detect", "--repo", str(repo), "--json"])
    assert code == 0
    out = capsys.readouterr().out
    assert "pytest -q" in out


def test_cli_resume_extend_reopens_phase(repo: Path, capsys):
    from waker.models import PhaseSpec, Task
    from waker.state import RunPaths, RunState

    tasks = [
        Task(
            id="T1",
            desc="write a",
            scope=["src/a.txt"],
            verify=exists_cmd("src/a.txt"),
            phase="P1",
        ),
        Task(
            id="T2",
            desc="write b",
            scope=["src/b.txt"],
            verify=exists_cmd("src/b.txt"),
            phase="P1",
        ),
    ]
    config = EngineConfig(
        repo=str(repo),
        tasks=tasks,
        agent_command=fake_agent("lazy"),
        test_command=exists_cmd("src/a.txt", "src/b.txt"),
        max_kicks=3,
        turn_timeout=30,
        verify_timeout=30,
        freeze_probe=False,
        phases=[PhaseSpec("P1", "Core", "0.001s")],
    )
    first = Engine(config).run()
    assert first.diagnosis.value == "TIMEOUT"
    capsys.readouterr()

    code = main(["status", "--repo", str(repo), "--run", first.run_id, "--format", "json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["phase"]["status"] == "timeout"
    assert "T2" in payload["phase"]["pending"]

    code = main(
        [
            "resume",
            first.run_id,
            "--repo",
            str(repo),
            "--extend",
            "10s",
        ]
    )
    assert code == 0
    state = RunState.load(RunPaths(repo, first.run_id).state)
    assert state.phase_status == "completed"
    assert state.diagnosis == "DONE"
    events = [
        json.loads(line)
        for line in RunPaths(repo, first.run_id).events.read_text(encoding="utf-8").splitlines()
    ]
    extended = next(event for event in events if event.get("t") == "budget_extended")
    assert extended["phase"] == "P1"
    assert extended["approved_by"] == "user"


def test_cli_resume_after_breaker(repo: Path, capsys):
    from conftest import exists_cmd, fake_agent
    from waker.models import PlanBundle, Task
    from waker.planner import write_tasks
    from waker.state import latest_run

    contract = repo / "tasks.yaml"
    write_tasks(
        contract,
        PlanBundle(
            tasks=[
                Task(id="T1", desc="write a", scope=["src/a.txt"], verify=exists_cmd("src/a.txt")),
                Task(id="T2", desc="write b", scope=["src/b.txt"], verify=exists_cmd("src/b.txt")),
            ]
        ),
    )
    test_cmd = exists_cmd("src/a.txt", "src/b.txt")
    first = main(
        [
            "run",
            "--repo",
            str(repo),
            "--tasks",
            str(contract),
            "--test",
            test_cmd,
            "--agent",
            fake_agent("lazy"),
            "--adapter",
            "generic",
            "--max-kicks",
            "0",
        ]
    )
    assert first == 2
    run_id = latest_run(repo)
    assert run_id
    capsys.readouterr()

    second = main(
        ["run", "--resume", run_id, "--repo", str(repo), "--max-kicks", "1"]
    )
    assert second == 0
    assert (repo / "src" / "b.txt").exists()



def test_cli_plan_warns_on_prose_prompt(tmp_path: Path, repo: Path, capsys):
    prompt = "\n".join(
        [
            "Dòng một phê duyệt",
            "Dòng hai phê duyệt",
            "Dòng ba phê duyệt",
            "Dòng bốn phê duyệt",
            "Dòng năm phê duyệt",
            "Dòng sáu phê duyệt",
        ]
    )
    main(
        [
            "plan",
            "--prompt",
            prompt,
            "--out",
            str(tmp_path / "tasks.yaml"),
            "--repo",
            str(repo),
        ]
    )
    captured = capsys.readouterr()
    assert "Hint" in captured.err
    assert "--via opencode" in captured.err



def test_cli_start_accepts_detach_flag(capsys):
    from waker.cli import build_parser, cmd_start

    args = build_parser().parse_args(
        ["start", "--detach", "--tasks", "tasks.yaml", "--agent", "true"]
    )
    assert args.detach is True
    assert args.func is cmd_start


def test_hidden_summary_in_wake_prompt():
    from waker.injector import build_wake_prompt
    from waker.models import Diagnosis

    prompt = build_wake_prompt(
        Diagnosis.HIDDEN_FAIL,
        [Task(id="T1", desc="auth", scope=["src/auth/**"], verify="pytest -q")],
        [],
        {"tasks": {"T1": {"status": "failed"}}},
        [],
        None,
        1,
        5,
        hidden_summary=["auth: 1/2"],
        hidden_failures=["hidden://auth/test_1: AssertionError: boom"],
    )
    assert "Hidden suite" in prompt
    assert "hidden://auth/test_1" in prompt
    assert "def test_" not in prompt
