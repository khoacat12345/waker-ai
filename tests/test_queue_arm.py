from __future__ import annotations

import json
from pathlib import Path

import yaml

from waker.cli import main
from waker.queue import (
    load_events,
    load_queue_spec,
    load_queue_state,
    queue_paths,
    save_queue_spec,
    save_queue_state,
    snapshot_manifest,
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


def write_repo_files(repo: Path) -> None:
    for name in ("a.txt", "b.txt", "c.txt", "d.txt"):
        (repo / "src" / name).write_text("x\n", encoding="utf-8")
    (repo / "contracts").mkdir(exist_ok=True)
    (repo / "contracts" / "good.yaml").write_text(GOOD_TASKS, encoding="utf-8")
    (repo / "contracts" / "bad.yaml").write_text(BAD_TASKS, encoding="utf-8")


def add_and_prepare_good(repo: Path, job_id: str = "good") -> None:
    write_repo_files(repo)
    assert (
        main(
            [
                "queue",
                "add",
                "--repo",
                str(repo),
                "--id",
                job_id,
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
                "prepare",
                "--repo",
                str(repo),
                "--job",
                job_id,
            ]
        )
        == 0
    )


def test_arm_all_rejects_when_job_not_ready(repo: Path, capsys):
    write_repo_files(repo)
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
    assert (
        main(
            [
                "queue",
                "prepare",
                "--repo",
                str(repo),
                "--job",
                "good",
            ]
        )
        == 0
    )
    capsys.readouterr()

    code = main(["queue", "arm", "--repo", str(repo), "--all"])
    assert code == 2
    err = capsys.readouterr().err
    assert "cannot arm --all" in err
    assert "bad (draft)" in err
    state = load_queue_state(repo)
    assert state is not None
    assert state.jobs["good"].status == "ready"
    assert state.jobs["bad"].status == "draft"
    assert state.status == "idle"


def test_arm_ready_only_with_operator_audit_and_manifest(repo: Path, monkeypatch, capsys):
    write_repo_files(repo)
    monkeypatch.setenv("WAKER_OPERATOR", "night-ops")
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
    assert (
        main(
            [
                "queue",
                "add",
                "--repo",
                str(repo),
                "--id",
                "off",
                "--tasks",
                "contracts/good.yaml",
            ]
        )
        == 0
    )
    assert main(["queue", "prepare", "--repo", str(repo), "--all"]) == 2
    capsys.readouterr()

    # Mark off disabled in spec and arm --ready-only; it must be skipped.
    spec = load_queue_spec(repo)
    new_jobs = []
    for job in spec.jobs:
        data = job.to_dict()
        if job.id == "off":
            data["enabled"] = False
        new_jobs.append(data)
    from waker.queue import QueueSpec

    save_queue_spec(
        repo,
        QueueSpec.from_dict(
            {
                "version": 1,
                "settings": spec.settings.to_dict(),
                "jobs": new_jobs,
            },
            repo=repo,
        ),
    )

    code = main(
        [
            "queue",
            "arm",
            "--repo",
            str(repo),
            "--all",
            "--ready-only",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "armed 1 job(s): good" in out
    assert "skipped: bad (needs_input)" in out
    assert "skipped: off (skipped/disabled)" in out

    state = load_queue_state(repo)
    assert state is not None
    assert state.status == "armed"
    assert state.armed_by == "night-ops"
    assert state.approved_at
    assert state.spec_hash
    assert state.manifest_path == ".waker/queue/manifest.yaml"
    assert (repo / state.manifest_path).exists()
    good = state.jobs["good"]
    assert good.status == "armed"
    assert good.armed_by == "night-ops"
    assert good.approved_at
    assert good.spec_hash == state.spec_hash
    assert good.manifest_path == state.manifest_path
    assert good.contract_hash
    assert state.jobs["bad"].status == "needs_input"
    assert state.jobs["off"].status == "ready"

    assert main(["queue", "list", "--repo", str(repo), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    row = next(item for item in payload["jobs"] if item["id"] == "good")
    assert row["status"] == "armed"
    assert row["armed_by"] == "night-ops"
    assert row["approved_at"] == good.approved_at
    assert row["attempt"] == 0
    assert row["resume_count"] == 0

    assert main(["queue", "list", "--repo", str(repo)]) == 0
    table = capsys.readouterr().out
    assert "ATTEMPT" in table
    assert "ARMED_BY" in table
    assert "night-ops" in table

    assert main(["queue", "show", "good", "--repo", str(repo), "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["status"] == "armed"
    assert shown["armed_by"] == "night-ops"
    assert shown["approved_at"]
    assert shown["attempt"] == 0
    assert shown["resume_count"] == 0

    assert main(["queue", "show", "good", "--repo", str(repo)]) == 0
    text = capsys.readouterr().out
    assert "Status: armed" in text
    assert "Armed by: night-ops" in text
    assert "Approved at:" in text
    assert "Attempt: 0" in text
    assert "Resume count: 0" in text


def test_arm_explicit_ids_and_errors(repo: Path, capsys):
    add_and_prepare_good(repo)
    capsys.readouterr()

    assert main(["queue", "arm", "--repo", str(repo)]) == 2
    assert "specify --all" in capsys.readouterr().err

    assert (
        main(
            [
                "queue",
                "arm",
                "--repo",
                str(repo),
                "--ready-only",
                "good",
            ]
        )
        == 2
    )
    assert "--ready-only requires --all" in capsys.readouterr().err

    assert (
        main(
            ["queue", "arm", "--repo", str(repo), "--all", "good"]
        )
        == 2
    )
    assert "either --all" in capsys.readouterr().err

    assert main(["queue", "arm", "nope", "--repo", str(repo)]) == 2
    assert "unknown job id" in capsys.readouterr().err

    assert main(["queue", "arm", "good", "--repo", str(repo)]) == 0
    assert "armed 1 job(s): good" in capsys.readouterr().out
    state = load_queue_state(repo)
    assert state is not None
    assert state.jobs["good"].status == "armed"

    assert main(["queue", "arm", "good", "--repo", str(repo)]) == 2
    assert "not ready" in capsys.readouterr().err


def test_arm_contract_tamper_and_spec_hash_changes(repo: Path, capsys):
    add_and_prepare_good(repo)
    capsys.readouterr()
    assert main(["queue", "arm", "good", "--repo", str(repo)]) == 0
    state = load_queue_state(repo)
    assert state is not None
    hash1 = state.spec_hash
    assert hash1
    capsys.readouterr()

    spec = load_queue_spec(repo)
    new_jobs = []
    for job in spec.jobs:
        data = job.to_dict()
        data["title"] = "Changed title"
        new_jobs.append(data)
    from waker.queue import QueueSpec

    save_queue_spec(
        repo,
        QueueSpec.from_dict(
            {
                "version": 1,
                "settings": spec.settings.to_dict(),
                "jobs": new_jobs,
            },
            repo=repo,
        ),
    )
    hash2 = snapshot_manifest(repo)
    assert hash2 != hash1

    # Tamper the frozen contract after a fresh prepare; arm must fail closed.
    add_and_prepare_good(repo, job_id="tamper")
    capsys.readouterr()
    contract = queue_paths(repo).job_contract_file("tamper")
    contract.write_text(contract.read_text(encoding="utf-8") + "\n# tamper\n", encoding="utf-8")
    assert main(["queue", "arm", "tamper", "--repo", str(repo)]) == 2
    assert "contract hash mismatch" in capsys.readouterr().err
    state = load_queue_state(repo)
    assert state is not None
    assert state.jobs["tamper"].status == "ready"


def test_unarm_and_running_constraints(repo: Path, capsys):
    add_and_prepare_good(repo)
    assert main(["queue", "arm", "good", "--repo", str(repo)]) == 0
    capsys.readouterr()

    assert main(["queue", "unarm", "good", "--repo", str(repo)]) == 0
    assert "unarmed job good" in capsys.readouterr().out
    state = load_queue_state(repo)
    assert state is not None
    assert state.jobs["good"].status == "ready"
    assert state.jobs["good"].armed_by is None
    assert state.jobs["good"].approved_at is None
    assert state.status == "idle"
    assert state.armed_by is None

    assert main(["queue", "unarm", "good", "--repo", str(repo)]) == 2
    assert "not armed" in capsys.readouterr().err

    state = load_queue_state(repo)
    state.jobs["good"].status = "running"
    save_queue_state(repo, state)
    assert main(["queue", "unarm", "good", "--repo", str(repo)]) == 2
    assert "not armed" in capsys.readouterr().err
    assert main(["queue", "remove", "good", "--repo", str(repo)]) == 2
    assert "cannot remove" in capsys.readouterr().err

    state = load_queue_state(repo)
    state.jobs["good"].status = "interrupted"
    save_queue_state(repo, state)
    assert main(["queue", "remove", "good", "--repo", str(repo)]) == 2

    state = load_queue_state(repo)
    state.jobs["good"].status = "failed"
    save_queue_state(repo, state)


def test_remove_dependency_guard_and_job_dir_cleanup(repo: Path, capsys):
    write_repo_files(repo)
    plan_file = repo / "plan.yaml"
    plan_file.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "jobs": [
                    {
                        "id": "a",
                        "tasks_file": "contracts/bad.yaml",
                    },
                    {
                        "id": "b",
                        "prompt": "b",
                        "depends_on": ["a"],
                    },
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    assert (
        main(["queue", "import", "--repo", str(repo), "--file", str(plan_file)])
        == 0
    )
    assert main(["queue", "prepare", "--repo", str(repo), "--job", "a"]) == 2
    capsys.readouterr()
    assert queue_paths(repo).job_dir("a").exists()

    assert main(["queue", "remove", "a", "--repo", str(repo)]) == 2
    assert "depended on by b" in capsys.readouterr().err
    assert load_queue_state(repo).jobs["a"].status == "needs_input"

    assert main(["queue", "remove", "b", "--repo", str(repo)]) == 0
    assert "removed job b" in capsys.readouterr().out
    assert "b" not in [job.id for job in load_queue_spec(repo).jobs]
    assert "b" not in load_queue_state(repo).jobs

    assert main(["queue", "remove", "a", "--repo", str(repo)]) == 0
    assert "removed job a" in capsys.readouterr().out
    assert "a" not in [job.id for job in load_queue_spec(repo).jobs]
    assert "a" not in load_queue_state(repo).jobs
    assert not queue_paths(repo).job_dir("a").exists()


def test_retry_ready_arms_attempt_reset_and_event(repo: Path, capsys):
    add_and_prepare_good(repo)
    capsys.readouterr()
    state = load_queue_state(repo)
    assert state is not None
    state.jobs["good"].status = "failed"
    state.jobs["good"].attempt = 1
    state.jobs["good"].resume_count = 2
    state.jobs["good"].cost_usd = 0.5
    state.jobs["good"].diagnosis = "BREAKER"
    state.total_cost_usd = 0.75
    save_queue_state(repo, state)

    assert main(["queue", "retry", "good", "--repo", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "retried job good: attempt 2, status ready" in out
    assert "arm good" in out
    state = load_queue_state(repo)
    assert state is not None
    job = state.jobs["good"]
    assert job.status == "ready"
    assert job.attempt == 2
    assert job.resume_count == 0
    assert job.error is None
    assert state.total_cost_usd == 0.75
    events = load_events(repo)
    assert any(
        event.get("event") == "job.retried" and event.get("job_id") == "good"
        for event in events
    )

    assert main(["queue", "retry", "good", "--repo", str(repo)]) == 2
    assert "cannot retry" in capsys.readouterr().err


def test_retry_arm_and_contract_mismatch_blocks(repo: Path, capsys):
    add_and_prepare_good(repo)
    capsys.readouterr()
    state = load_queue_state(repo)
    assert state is not None
    state.jobs["good"].status = "timeout"
    state.jobs["good"].attempt = 2
    state.jobs["good"].resume_count = 1
    save_queue_state(repo, state)

    assert main(["queue", "retry", "good", "--repo", str(repo), "--arm"]) == 0
    state = load_queue_state(repo)
    assert state is not None
    job = state.jobs["good"]
    assert job.status == "armed"
    assert job.attempt == 3
    assert job.resume_count == 0
    assert state.status == "armed"
    assert job.armed_by and job.approved_at and job.spec_hash
    assert (repo / state.manifest_path).exists()

    # Add a second job, tamper its contract and ensure retry marks needs_input.
    assert (
        main(
            [
                "queue",
                "add",
                "--repo",
                str(repo),
                "--id",
                "tamper",
                "--tasks",
                "contracts/good.yaml",
            ]
        )
        == 0
    )
    assert main(["queue", "prepare", "--repo", str(repo), "--job", "tamper"]) == 0
    capsys.readouterr()
    state = load_queue_state(repo)
    assert state is not None
    state.jobs["tamper"].status = "failed"
    state.jobs["tamper"].attempt = 1
    save_queue_state(repo, state)
    contract = queue_paths(repo).job_contract_file("tamper")
    contract.write_text("tampered\n", encoding="utf-8")
    assert main(["queue", "retry", "tamper", "--repo", str(repo)]) == 2
    assert "contract hash mismatch" in capsys.readouterr().err
    state = load_queue_state(repo)
    assert state is not None
    assert state.jobs["tamper"].status == "needs_input"
    assert state.jobs["tamper"].attempt == 1
    assert state.total_cost_usd == 0.0
