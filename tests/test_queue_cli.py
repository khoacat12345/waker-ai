from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
import yaml

from waker import llm_plan, planner
from waker.cli import main
from waker.queue import load_queue_spec, load_queue_state, queue_paths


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

BAD_TASKS = """profile: overnight
phases:
  - id: P1
    name: Too big
    budget: 45m
tasks:
  - id: T1
    desc: one
    phase: P1
    scope: ["src/a.txt"]
    verify: "pytest tests/test_all.py -q"
  - id: T2
    desc: two
    phase: P1
    scope: ["src/b.txt"]
    verify: "pytest tests/test_all.py -q"
  - id: T3
    desc: three
    phase: P1
    scope: ["src/c.txt"]
    verify: "pytest tests/test_all.py -q"
  - id: T4
    desc: four
    phase: P1
    scope: ["src/d.txt"]
    verify: "pytest tests/test_all.py -q"
"""


def prepare_repo_files(repo: Path) -> None:
    for name in ("a.txt", "b.txt", "c.txt", "d.txt"):
        (repo / "src" / name).write_text("x\n", encoding="utf-8")
    (repo / "contracts").mkdir(exist_ok=True)
    (repo / "contracts" / "good.yaml").write_text(GOOD_TASKS, encoding="utf-8")
    (repo / "contracts" / "bad.yaml").write_text(BAD_TASKS, encoding="utf-8")


def night_yaml(jobs: list[dict], settings: dict | None = None) -> str:
    payload = {"version": 1, "jobs": jobs}
    if settings is not None:
        payload["settings"] = settings
    return yaml.safe_dump(payload, sort_keys=False)


def test_queue_add_prompt_and_tasks_file(repo: Path, capsys):
    code = main(
        [
            "queue",
            "add",
            "--repo",
            str(repo),
            "--id",
            "j1",
            "--title",
            "Fix F1",
            "--prompt",
            "fix auth",
            "--scope",
            "src/**",
            "--verify",
            "pytest -q",
            "--on-failure",
            "continue",
        ]
    )
    assert code == 0
    assert "added job j1" in capsys.readouterr().out

    code = main(
        [
            "queue",
            "add",
            "--repo",
            str(repo),
            "--id",
            "j2",
            "--tasks",
            "contracts/j2.yaml",
            "--depends-on",
            "j1",
        ]
    )
    assert code == 0

    spec = load_queue_spec(repo)
    assert [job.id for job in spec.jobs] == ["j1", "j2"]
    assert spec.jobs[0].on_failure == "continue"
    state = load_queue_state(repo)
    assert state is not None
    assert state.jobs["j1"].status == "draft"
    assert state.jobs["j2"].status == "draft"
    assert state.jobs["j2"].depends_on == ["j1"]
    assert state.jobs["j1"].order == 1
    assert state.jobs["j2"].order == 2


def test_queue_add_validation_errors(repo: Path, capsys):
    assert main(["queue", "add", "--repo", str(repo)]) == 2
    assert "exactly one" in capsys.readouterr().err

    assert (
        main(
            [
                "queue",
                "add",
                "--repo",
                str(repo),
                "--prompt",
                "fix",
                "--tasks",
                "contracts/x.yaml",
            ]
        )
        == 2
    )
    assert "exactly one" in capsys.readouterr().err

    assert (
        main(
            [
                "queue",
                "add",
                "--repo",
                str(repo),
                "--id",
                "j1",
                "--prompt",
                "fix",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert (
        main(
            [
                "queue",
                "add",
                "--repo",
                str(repo),
                "--id",
                "j1",
                "--prompt",
                "again",
            ]
        )
        == 2
    )
    assert "duplicate job id" in capsys.readouterr().err

    assert (
        main(
            [
                "queue",
                "add",
                "--repo",
                str(repo),
                "--id",
                "escape",
                "--tasks",
                "../outside.yaml",
            ]
        )
        == 2
    )
    assert "tasks_file" in capsys.readouterr().err

    assert (
        main(
            [
                "queue",
                "add",
                "--repo",
                str(repo),
                "--id",
                "dep",
                "--prompt",
                "fix",
                "--depends-on",
                "missing",
            ]
        )
        == 2
    )
    assert "unknown job" in capsys.readouterr().err


def test_queue_add_auto_id_when_omitted(repo: Path):
    assert (
        main(["queue", "add", "--repo", str(repo), "--prompt", "first"]) == 0
    )
    assert (
        main(["queue", "add", "--repo", str(repo), "--prompt", "second"]) == 0
    )
    spec = load_queue_spec(repo)
    assert [job.id for job in spec.jobs] == ["job-1", "job-2"]


def test_queue_import_merge_replace_and_validation(repo: Path, tmp_path: Path, capsys):
    file1 = tmp_path / "plan1.yaml"
    file1.write_text(
        night_yaml(
            [
                {
                    "id": "j1",
                    "prompt": "fix auth",
                    "scope": ["src/**"],
                    "verify": "pytest -q",
                },
                {
                    "id": "j2",
                    "prompt": "add tests",
                    "depends_on": ["j1"],
                },
            ],
            settings={"max_total_cost_usd": 3.0},
        ),
        encoding="utf-8",
    )
    assert main(["queue", "import", "--repo", str(repo), "--file", str(file1)]) == 0
    assert "imported 2 job" in capsys.readouterr().out
    spec = load_queue_spec(repo)
    assert [job.id for job in spec.jobs] == ["j1", "j2"]
    assert spec.settings.max_total_cost_usd == 3.0

    file2 = tmp_path / "plan2.yaml"
    file2.write_text(
        night_yaml([{"id": "j3", "prompt": "third"}]),
        encoding="utf-8",
    )
    assert main(["queue", "import", "--repo", str(repo), "--file", str(file2)]) == 0
    spec = load_queue_spec(repo)
    assert [job.id for job in spec.jobs] == ["j1", "j2", "j3"]
    assert spec.settings.max_total_cost_usd == 3.0

    duplicate = tmp_path / "duplicate.yaml"
    duplicate.write_text(
        night_yaml([{"id": "j3", "prompt": "dup"}]),
        encoding="utf-8",
    )
    assert main(["queue", "import", "--repo", str(repo), "--file", str(duplicate)]) == 2
    assert "duplicate job id" in capsys.readouterr().err

    cycle = tmp_path / "cycle.yaml"
    cycle.write_text(
        night_yaml(
            [
                {"id": "a", "prompt": "a", "depends_on": ["b"]},
                {"id": "b", "prompt": "b", "depends_on": ["a"]},
            ]
        ),
        encoding="utf-8",
    )
    assert main(["queue", "import", "--repo", str(repo), "--file", str(cycle)]) == 2
    assert "dependency cycle" in capsys.readouterr().err

    bad_schema = tmp_path / "bad-schema.yaml"
    bad_schema.write_text(
        yaml.safe_dump({"version": 2, "jobs": []}), encoding="utf-8"
    )
    assert main(["queue", "import", "--repo", str(repo), "--file", str(bad_schema)]) == 2
    assert "unsupported queue spec version" in capsys.readouterr().err

    traversal = tmp_path / "traversal.yaml"
    traversal.write_text(
        night_yaml([{"id": "x", "tasks_file": "../outside.yaml"}]),
        encoding="utf-8",
    )
    assert main(["queue", "import", "--repo", str(repo), "--file", str(traversal)]) == 2
    assert "tasks_file" in capsys.readouterr().err

    replacement = tmp_path / "replace.yaml"
    replacement.write_text(
        night_yaml([{"id": "j9", "prompt": "fresh"}]),
        encoding="utf-8",
    )
    assert (
        main(
            [
                "queue",
                "import",
                "--repo",
                str(repo),
                "--file",
                str(replacement),
                "--replace",
            ]
        )
        == 0
    )
    spec = load_queue_spec(repo)
    assert [job.id for job in spec.jobs] == ["j9"]
    state = load_queue_state(repo)
    assert state is not None
    assert list(state.jobs) == ["j9"]
    assert state.jobs["j9"].status == "draft"


def test_queue_prepare_tasks_file_pass_and_fail(repo: Path, capsys):
    prepare_repo_files(repo)
    assert (
        main(
            [
                "queue",
                "add",
                "--repo",
                str(repo),
                "--id",
                "good",
                "--tasks",
                "contracts/good.yaml",
            ]
        )
        == 0
    )
    assert (
        main(
            [
                "queue",
                "add",
                "--repo",
                str(repo),
                "--id",
                "bad",
                "--tasks",
                "contracts/bad.yaml",
            ]
        )
        == 0
    )
    capsys.readouterr()

    code = main(["queue", "prepare", "--repo", str(repo), "--all"])
    assert code == 2
    out = capsys.readouterr()
    assert "good: ready" in out.out
    assert "bad: needs_input" in out.err
    assert "max_tasks_per_phase=3" in out.err
    assert "max_phase_minutes=30" in out.err

    state = load_queue_state(repo)
    assert state is not None
    good = state.jobs["good"]
    assert good.status == "ready"
    assert good.phase_count == 2
    assert good.task_count == 2
    assert good.contract_path == ".waker/queue/jobs/good/tasks.yaml"
    paths = queue_paths(repo)
    assert good.contract_hash == hashlib.sha256(
        paths.job_contract_file("good").read_bytes()
    ).hexdigest()
    assert good.lint_errors == []

    assert paths.job_contract_file("good").read_bytes() == (
        repo / "contracts" / "good.yaml"
    ).read_bytes()
    assert paths.job_spec_file("good").exists()
    lint = json.loads(paths.job_lint_file("good").read_text(encoding="utf-8"))
    assert lint["ok"] is True

    bad = state.jobs["bad"]
    assert bad.status == "needs_input"
    assert bad.contract_hash is None
    assert any("max_tasks_per_phase=3" in item for item in bad.lint_errors)
    assert any("max_phase_minutes=30" in item for item in bad.lint_errors)
    bad_lint = json.loads(paths.job_lint_file("bad").read_text(encoding="utf-8"))
    assert bad_lint["ok"] is False
    assert bad_lint["errors"]

    # Missing tasks_file is a clear needs_input, not a crash.
    assert (
        main(
            [
                "queue",
                "add",
                "--repo",
                str(repo),
                "--id",
                "missing",
                "--tasks",
                "contracts/missing.yaml",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert main(["queue", "prepare", "--repo", str(repo), "--job", "missing"]) == 2
    assert "missing.yaml" in capsys.readouterr().err
    state = load_queue_state(repo)
    assert state is not None
    assert state.jobs["missing"].status == "needs_input"
    assert state.jobs["missing"].error


def test_queue_prepare_prompt_rules_metadata(repo: Path, capsys):
    prepare_repo_files(repo)
    assert (
        main(
            [
                "queue",
                "add",
                "--repo",
                str(repo),
                "--id",
                "rules-bad",
                "--prompt",
                "Fix auth",
                "--profile",
                "small",
            ]
        )
        == 0
    )
    assert (
        main(
            [
                "queue",
                "add",
                "--repo",
                str(repo),
                "--id",
                "rules-ok",
                "--prompt",
                "Fix auth",
                "--scope",
                "src/a.txt",
                "--verify",
                "pytest tests/test_all.py -q",
                "--profile",
                "small",
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert main(["queue", "prepare", "--repo", str(repo), "--all"]) == 2
    captured = capsys.readouterr()
    assert "rules-bad: needs_input" in captured.err
    assert "rules-ok: ready" in captured.out

    state = load_queue_state(repo)
    assert state is not None
    assert state.jobs["rules-bad"].status == "needs_input"
    assert any(
        "scope" in item or "verify" in item
        for item in state.jobs["rules-bad"].lint_errors
    )
    assert state.jobs["rules-ok"].status == "ready"
    assert state.jobs["rules-ok"].phase_count == 1
    assert state.jobs["rules-ok"].task_count == 1


def test_queue_prepare_opencode_uses_night_mode_with_fake(
    repo: Path, monkeypatch, capsys
):
    prepare_repo_files(repo)
    calls: list[dict] = []

    def fake_generate_contract(
        prompt,
        repo_path,
        model=None,
        binary=None,
        timeout=300.0,
        runner=None,
        night_mode=False,
    ):
        calls.append(
            {
                "prompt": prompt,
                "repo": Path(repo_path),
                "model": model,
                "night_mode": night_mode,
            }
        )
        return planner.parse_contract_text(GOOD_TASKS)

    monkeypatch.setattr(llm_plan, "generate_contract", fake_generate_contract)

    assert (
        main(
            [
                "queue",
                "add",
                "--repo",
                str(repo),
                "--id",
                "oc",
                "--prompt",
                "fix auth",
                "--via",
                "opencode",
                "--model",
                "opencode-go/test-model",
            ]
        )
        == 0
    )
    capsys.readouterr()
    code = main(["queue", "prepare", "--repo", str(repo), "--job", "oc"])
    assert code == 0
    assert "oc: ready" in capsys.readouterr().out
    assert calls == [
        {
            "prompt": "fix auth",
            "repo": repo.resolve(),
            "model": "opencode-go/test-model",
            "night_mode": True,
        }
    ]
    state = load_queue_state(repo)
    assert state is not None
    job = state.jobs["oc"]
    assert job.status == "ready"
    assert job.phase_count == 2
    assert job.task_count == 2
    snapshot_path = queue_paths(repo).job_contract_file("oc")
    snapshot = yaml.safe_load(snapshot_path.read_text(encoding="utf-8"))
    assert [phase["id"] for phase in snapshot["phases"]] == ["P1", "P2"]
    assert [task["id"] for task in snapshot["tasks"]] == ["T1", "T2"]
    assert job.contract_hash == hashlib.sha256(
        snapshot_path.read_bytes()
    ).hexdigest()


def test_queue_list_and_show_md_and_json(repo: Path, tmp_path: Path, capsys):
    prepare_repo_files(repo)
    plan_file = tmp_path / "plan.yaml"
    plan_file.write_text(
        night_yaml(
            [
                {
                    "id": "j1",
                    "title": "One",
                    "tasks_file": "contracts/good.yaml",
                },
                {
                    "id": "off",
                    "title": "Disabled",
                    "prompt": "never run",
                    "enabled": False,
                },
            ]
        ),
        encoding="utf-8",
    )
    assert main(["queue", "import", "--repo", str(repo), "--file", str(plan_file)]) == 0
    assert main(["queue", "prepare", "--repo", str(repo), "--job", "j1"]) == 0
    capsys.readouterr()

    assert main(["queue", "list", "--repo", str(repo), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "idle"
    rows = {row["id"]: row for row in payload["jobs"]}
    assert rows["j1"]["status"] == "ready"
    assert rows["j1"]["phases"] == 2
    assert rows["j1"]["tasks"] == 2
    assert rows["off"]["status"] == "skipped"
    assert rows["off"]["enabled"] is False

    assert main(["queue", "list", "--repo", str(repo)]) == 0
    table = capsys.readouterr().out
    assert "j1" in table
    assert "ready" in table
    assert "off" in table
    assert "skipped" in table

    assert main(["queue", "show", "j1", "--repo", str(repo), "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["id"] == "j1"
    assert shown["status"] == "ready"
    assert shown["spec"]["id"] == "j1"
    assert shown["contract_path"] == ".waker/queue/jobs/j1/tasks.yaml"
    assert shown["lint"]["ok"] is True
    assert shown["state"]["status"] == "ready"

    assert main(["queue", "show", "j1", "--repo", str(repo)]) == 0
    text = capsys.readouterr().out
    assert "Job: j1" in text
    assert "Status: ready" in text
    assert "Contract:" in text
    assert "Lint:" in text
    assert "OK" in text

    assert main(["queue", "show", "off", "--repo", str(repo), "--json"]) == 0
    off = json.loads(capsys.readouterr().out)
    assert off["status"] == "skipped"

    assert main(["queue", "show", "nope", "--repo", str(repo)]) == 2
    assert "unknown job id" in capsys.readouterr().err


def test_queue_cli_help_exit_codes_and_corrupt_state(repo: Path, capsys):
    with pytest.raises(SystemExit) as raised:
        main(["queue", "--help"])
    assert raised.value.code == 0
    assert "prepare" in capsys.readouterr().out

    assert main(["queue", "add", "--repo", str(repo)]) == 2
    capsys.readouterr()

    assert (
        main(
            [
                "queue",
                "import",
                "--repo",
                str(repo),
                "--file",
                str(repo / "does-not-exist.yaml"),
            ]
        )
        == 2
    )
    assert "error:" in capsys.readouterr().err

    paths = queue_paths(repo)
    paths.root.mkdir(parents=True)
    paths.state_file.write_text("{broken", encoding="utf-8")
    assert main(["queue", "list", "--repo", str(repo)]) == 2
    assert "corrupt queue state" in capsys.readouterr().err
