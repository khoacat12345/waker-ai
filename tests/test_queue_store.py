from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest
import yaml

from waker.queue import (
    QueueJobSpec,
    QueueLockBusy,
    QueueSettings,
    QueueSpec,
    QueueState,
    acquire_queue_lock,
    append_event,
    contract_hash,
    is_queue_lock_alive,
    load_events,
    load_queue_spec,
    load_queue_state,
    new_queue_state,
    queue_paths,
    read_queue_lock,
    release_queue_lock,
    resolve_tasks_file,
    save_queue_spec,
    save_queue_state,
    snapshot_manifest,
    validate_job_id,
    verify_spec_hash,
)


def spec_dict(*, jobs=None, settings=None):
    return {
        "version": 1,
        "settings": settings or {},
        "jobs": jobs
        if jobs is not None
        else [
            {
                "id": "j1",
                "title": "Fix F1",
                "prompt": "fix auth",
                "scope": ["src/auth/**"],
                "verify": "pytest tests/auth -q",
                "max_cost_usd": 1.0,
                "depends_on": [],
            }
        ],
    }


def test_queue_spec_roundtrip_and_paths(tmp_path: Path):
    data = spec_dict(
        settings={
            "default_profile": "overnight",
            "adapter": "opencode",
            "model": "opencode-go/deepseek-v4.1-flash",
            "test": "pytest -q",
            "stop_on_failure": False,
            "max_total_cost_usd": 5.0,
            "window": "23:00-07:00",
            "max_jobs_per_night": 20,
            "poll_interval_sec": 2.5,
            "auto_resume_interrupted": False,
            "max_auto_resumes": 3,
        },
        jobs=[
            {
                "id": "j1",
                "title": "Fix F1",
                "prompt": "fix auth",
                "scope": ["src/auth/**"],
                "verify": "pytest tests/auth -q",
                "via": "opencode",
                "phases": "manual",
                "profile": "overnight",
                "adapter": "opencode",
                "model": "deepseek-v4",
                "test": "pytest -q",
                "max_cost_usd": 1.0,
                "max_kicks": 8,
                "on_failure": "continue",
            },
            {
                "id": "j2",
                "title": "Tests",
                "tasks_file": "contracts/j2.yaml",
                "depends_on": ["j1"],
            },
        ],
    )
    spec = QueueSpec.from_dict(data, repo=tmp_path)
    assert [job.id for job in spec.jobs] == ["j1", "j2"]
    assert spec.jobs[0].enabled is True
    assert spec.jobs[1].enabled is True
    assert spec.jobs[1].tasks_file == "contracts/j2.yaml"
    assert spec.settings.window == "23:00-07:00"

    save_queue_spec(tmp_path, spec)
    loaded = load_queue_spec(tmp_path)
    assert loaded == spec

    raw = yaml.safe_load((tmp_path / ".waker" / "queue.yaml").read_text("utf-8"))
    assert raw["version"] == 1
    assert [job["id"] for job in raw["jobs"]] == ["j1", "j2"]

    paths = queue_paths(tmp_path)
    assert paths.spec_file == tmp_path.resolve() / ".waker" / "queue.yaml"
    assert paths.state_file.name == "state.json"
    assert paths.manifest_file.name == "manifest.yaml"
    assert paths.events_file.name == "events.jsonl"
    assert paths.report_file.name == "report.md"
    assert paths.lock_file.name == "queue.lock"
    assert paths.job_spec_file("j1").name == "spec.json"
    assert paths.job_contract_file("j1").name == "tasks.yaml"
    assert paths.job_lint_file("j1").name == "lint.json"


def test_missing_queue_yaml_returns_empty_spec(tmp_path: Path):
    spec = load_queue_spec(tmp_path)
    assert spec.version == 1
    assert spec.jobs == []


@pytest.mark.parametrize(
    ("data", "match"),
    [
        ({"version": 2, "jobs": []}, "unsupported queue spec version"),
        ({"version": "1", "jobs": []}, "unsupported queue spec version"),
        ({"jobs": []}, "missing version"),
        ({"version": 1, "extra": True, "jobs": []}, "unknown queue spec"),
        ({"version": 1, "settings": [], "jobs": []}, "settings must be a mapping"),
        ({"version": 1, "jobs": {}}, "jobs must be a list"),
        ({"version": 1, "jobs": ["not-a-map"]}, "must be a mapping"),
        (
            {"version": 1, "settings": {"unknown": 1}, "jobs": []},
            "unknown queue settings",
        ),
    ],
)
def test_invalid_queue_spec_schema(data: dict, match: str):
    with pytest.raises(ValueError, match=match):
        QueueSpec.from_dict(data)


@pytest.mark.parametrize(
    ("settings", "match"),
    [
        ({"stop_on_failure": "yes"}, "boolean"),
        ({"max_total_cost_usd": -1}, ">= 0"),
        ({"max_jobs_per_night": -1}, ">= 0"),
        ({"poll_interval_sec": 0}, "> 0"),
        ({"window": "25:00-07:00"}, "invalid window"),
        ({"window": "07:00-07:00"}, "start and end must differ"),
        ({"default_profile": "huge"}, "default_profile"),
        ({"max_auto_resumes": -1}, ">= 0"),
    ],
)
def test_invalid_queue_settings(settings: dict, match: str):
    with pytest.raises(ValueError, match=match):
        QueueSettings.from_dict(settings)


def test_job_requires_exactly_one_of_prompt_or_tasks_file(tmp_path: Path):
    both = spec_dict(
        jobs=[
            {
                "id": "j1",
                "prompt": "fix",
                "tasks_file": "task.yaml",
            }
        ]
    )
    with pytest.raises(ValueError, match="exactly one of prompt or tasks_file"):
        QueueSpec.from_dict(both, repo=tmp_path)

    neither = spec_dict(jobs=[{"id": "j1"}])
    with pytest.raises(ValueError, match="one of prompt or tasks_file"):
        QueueSpec.from_dict(neither, repo=tmp_path)


@pytest.mark.parametrize(
    "job_id",
    ["bad id", "../evil", ".hidden", "a/b", "a..b", "x" * 65, ""],
)
def test_invalid_job_id_rejected(job_id: str):
    with pytest.raises(ValueError):
        validate_job_id(job_id)
    with pytest.raises(ValueError):
        QueueJobSpec.from_dict({"id": job_id, "prompt": "fix"})


@pytest.mark.parametrize(
    ("value", "match"),
    [
        ("/absolute/tasks.yaml", "relative"),
        ("C:\\outside\\tasks.yaml", "relative"),
        ("../outside.yaml", "must not contain"),
    ],
)
def test_tasks_file_absolute_and_traversal_rejected(
    tmp_path: Path, value: str, match: str
):
    with pytest.raises(ValueError, match=match):
        resolve_tasks_file(tmp_path, value)
    with pytest.raises(ValueError):
        QueueJobSpec.from_dict(
            {"id": "j1", "tasks_file": value},
            repo=tmp_path,
        )


def test_tasks_file_symlink_outside_repo_rejected(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "contracts").mkdir()
    outside = tmp_path / "outside-tasks.yaml"
    outside.write_text("tasks: []\n", encoding="utf-8")
    link = repo / "contracts" / "escape.yaml"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not permitted on this platform")

    with pytest.raises(ValueError, match="escapes repo"):
        resolve_tasks_file(repo, "contracts/escape.yaml")


def test_depends_on_missing_self_and_cycle_rejected(tmp_path: Path):
    missing = spec_dict(
        jobs=[
            {"id": "a", "prompt": "a", "depends_on": ["missing"]},
        ]
    )
    with pytest.raises(ValueError, match="unknown job"):
        QueueSpec.from_dict(missing, repo=tmp_path)

    self_dep = spec_dict(
        jobs=[{"id": "a", "prompt": "a", "depends_on": ["a"]}]
    )
    with pytest.raises(ValueError, match="depends on itself"):
        QueueSpec.from_dict(self_dep, repo=tmp_path)

    cycle = spec_dict(
        jobs=[
            {"id": "a", "prompt": "a", "depends_on": ["b"]},
            {"id": "b", "prompt": "b", "depends_on": ["a"]},
        ]
    )
    with pytest.raises(ValueError, match="dependency cycle"):
        QueueSpec.from_dict(cycle, repo=tmp_path)


def test_job_on_failure_enabled_and_runtime_fields_validation():
    job = QueueJobSpec.from_dict({"id": "j1", "prompt": "fix"})
    assert job.enabled is True
    assert job.on_failure == "stop"

    with pytest.raises(ValueError, match="on_failure"):
        QueueJobSpec.from_dict(
            {"id": "j1", "prompt": "fix", "on_failure": "retry"}
        )
    with pytest.raises(ValueError, match="enabled"):
        QueueJobSpec.from_dict(
            {"id": "j1", "prompt": "fix", "enabled": "yes"}
        )
    with pytest.raises(ValueError, match="unknown queue job"):
        QueueJobSpec.from_dict(
            {"id": "j1", "prompt": "fix", "status": "running"}
        )


def test_state_roundtrip_and_job_fields(tmp_path: Path):
    spec = QueueSpec.from_dict(
        spec_dict(
            jobs=[
                {"id": "j1", "title": "One", "prompt": "fix"},
                {
                    "id": "j2",
                    "title": "Two",
                    "prompt": "test",
                    "depends_on": ["j1"],
                },
            ]
        ),
        repo=tmp_path,
    )
    state = new_queue_state(tmp_path, spec)
    state.status = "armed"
    state.armed_by = "operator"
    state.approved_at = "2026-12-18T00:00:00+00:00"
    state.spec_hash = "abc123"
    state.manifest_path = str(tmp_path / ".waker" / "queue" / "manifest.yaml")
    state.total_cost_usd = 0.5
    state.tokens = 1200
    job = state.jobs["j1"]
    job.status = "ready"
    job.attempt = 2
    job.resume_count = 1
    job.tokens = 1000
    job.contract_path = ".waker/queue/jobs/j1/tasks.yaml"
    job.contract_hash = "contracthash"
    job.manifest_path = state.manifest_path
    job.spec_hash = "abc123"
    job.armed_by = "operator"
    job.approved_at = state.approved_at

    save_queue_state(tmp_path, state)
    loaded = load_queue_state(tmp_path)
    assert loaded is not None
    assert loaded.to_dict() == QueueState.from_dict(state.to_dict()).to_dict()
    assert loaded.jobs["j1"].attempt == 2
    assert loaded.jobs["j1"].resume_count == 1
    assert loaded.jobs["j1"].tokens == 1000
    assert loaded.jobs["j2"].depends_on == ["j1"]


def test_corrupt_and_invalid_state_fail_closed(tmp_path: Path):
    paths = queue_paths(tmp_path)
    paths.root.mkdir(parents=True)
    paths.state_file.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="corrupt queue state"):
        load_queue_state(tmp_path)

    paths.state_file.write_text(json.dumps([]), encoding="utf-8")
    with pytest.raises(ValueError, match="must be a mapping"):
        load_queue_state(tmp_path)

    paths.state_file.write_text(
        json.dumps({"version": 2, "status": "idle", "jobs": {}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unsupported queue state version"):
        load_queue_state(tmp_path)

    paths.state_file.write_text(
        json.dumps({"version": 1, "status": "bogus", "jobs": {}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="invalid queue status"):
        load_queue_state(tmp_path)

    paths.state_file.write_text(
        json.dumps({"version": 1, "status": "idle", "jobs": []}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="jobs must be a mapping"):
        load_queue_state(tmp_path)

    paths.state_file.unlink()
    assert load_queue_state(tmp_path, missing_ok=True) is None
    with pytest.raises(FileNotFoundError):
        load_queue_state(tmp_path)


def test_events_append_and_read(tmp_path: Path):
    append_event(tmp_path, {"event": "job.armed", "job_id": "j1"})
    append_event(tmp_path, '{"event":"job.started","job_id":"j1"}')
    events = load_events(tmp_path)
    assert [event["event"] for event in events] == [
        "job.armed",
        "job.started",
    ]
    assert paths_events_text(tmp_path).count("\n") == 2

    with pytest.raises(ValueError):
        append_event(tmp_path, "   ")


def paths_events_text(tmp_path: Path) -> str:
    return queue_paths(tmp_path).events_file.read_text(encoding="utf-8")


def test_snapshot_manifest_spec_hash_and_contract_hash(tmp_path: Path):
    spec = QueueSpec.from_dict(spec_dict(), repo=tmp_path)
    save_queue_spec(tmp_path, spec)
    hash1 = snapshot_manifest(tmp_path)
    manifest = queue_paths(tmp_path).manifest_file
    assert manifest.exists()
    assert verify_spec_hash(manifest, {"spec_hash": hash1}) is True
    assert verify_spec_hash(manifest.read_bytes(), hash1) is True
    state = new_queue_state(tmp_path, spec)
    state.spec_hash = hash1
    assert verify_spec_hash(manifest, state) is True
    assert verify_spec_hash(manifest, {"spec_hash": "deadbeef"}) is False

    changed = spec_dict(
        jobs=[
            {
                "id": "j1",
                "prompt": "fix auth differently",
                "scope": ["src/auth/**"],
                "verify": "pytest tests/auth -q",
            }
        ]
    )
    save_queue_spec(tmp_path, QueueSpec.from_dict(changed, repo=tmp_path))
    hash2 = snapshot_manifest(tmp_path)
    assert hash2 != hash1
    assert verify_spec_hash(manifest, {"spec_hash": hash1}) is False
    assert verify_spec_hash(manifest, {"spec_hash": hash2}) is True

    contract = tmp_path / "contracts" / "j1.yaml"
    contract.parent.mkdir(parents=True)
    content = b"phases: []\ntasks: []\n"
    contract.write_bytes(content)
    assert contract_hash(contract) == hashlib.sha256(content).hexdigest()


def test_queue_lock_acquire_busy_release_and_token_check(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("waker.queue.winproc.pid_alive", lambda pid: pid == os.getpid())
    lock = acquire_queue_lock(tmp_path, "q-12345678", token="tok-1")
    assert lock.pid == os.getpid()
    assert lock.queue_id == "q-12345678"
    assert read_queue_lock(tmp_path) == lock
    assert is_queue_lock_alive(tmp_path) is True

    with pytest.raises(QueueLockBusy):
        acquire_queue_lock(tmp_path, "q-87654321")

    assert release_queue_lock(tmp_path, "wrong-token") is False
    assert read_queue_lock(tmp_path) == lock
    assert release_queue_lock(tmp_path, lock) is True
    assert read_queue_lock(tmp_path) is None
    assert release_queue_lock(tmp_path, "tok-1") is False


def test_queue_lock_replaces_stale_lock(tmp_path: Path, monkeypatch):
    paths = queue_paths(tmp_path)
    paths.root.mkdir(parents=True)
    paths.lock_file.write_text(
        json.dumps(
            {
                "pid": 999999,
                "queue_id": "q-stale000",
                "token": "old",
                "started_at": "2026-12-18T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("waker.queue.winproc.pid_alive", lambda pid: False)
    lock = acquire_queue_lock(tmp_path, "q-fresh001", token="new")
    assert lock.queue_id == "q-fresh001"
    assert read_queue_lock(tmp_path) == lock
    assert release_queue_lock(tmp_path, "new") is True
