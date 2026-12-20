"""Night Queue storage, schema, manifest hashing and repo-level queue lock.

This module is the filesystem/state foundation for the Night Queue. It does not
run jobs or expose CLI commands; those layers consume the helpers here.
"""

from __future__ import annotations

import hmac
import json
import math
import os
import re
import secrets
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from . import daemon, winproc
from .budget import PROFILE_NAMES
from .process import kill_tree
from .queue_rules import load_night_rules
from .state import (
    REPO_LOCK_TOKEN_ENV,
    RepoLockBusy,
    RepoLockError,
    RunPaths,
    acquire_repo_lock,
    adopt_repo_lock,
    file_sha256,
    new_run_id,
    release_repo_lock,
    repo_lock_info,
    run_lock_pid,
    sha256_bytes,
    utcnow,
    write_json_atomic,
)

SUPPORTED_QUEUE_VERSION = 1
_ORIGINAL_START_DETACHED = daemon.start_detached
SUPPORTED_STATE_VERSION = 1
QUEUE_SPEC_RELATIVE_PATH = Path(".waker") / "queue.yaml"
QUEUE_DIR_RELATIVE_PATH = Path(".waker") / "queue"

JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
WINDOW_RE = re.compile(r"^(\d{2}):(\d{2})-(\d{2}):(\d{2})$")

QUEUE_STATUSES = frozenset(
    {
        "idle",
        "armed",
        "waiting_window",
        "running",
        "paused",
        "completed",
        "completed_with_errors",
        "failed",
        "stopped",
    }
)

JOB_STATUSES = frozenset(
    {
        "draft",
        "ready",
        "needs_input",
        "armed",
        "running",
        "done",
        "failed",
        "timeout",
        "cancelled",
        "interrupted",
        "blocked",
        "skipped",
    }
)

QUEUE_SPEC_KEYS = frozenset({"version", "settings", "jobs"})
QUEUE_SETTINGS_KEYS = frozenset(
    {
        "default_profile",
        "adapter",
        "model",
        "test",
        "stop_on_failure",
        "max_total_cost_usd",
        "window",
        "max_jobs_per_night",
        "poll_interval_sec",
        "auto_resume_interrupted",
        "max_auto_resumes",
        "agent_command",
    }
)
QUEUE_JOB_SPEC_KEYS = frozenset(
    {
        "id",
        "title",
        "prompt",
        "tasks_file",
        "scope",
        "verify",
        "via",
        "phases",
        "profile",
        "adapter",
        "agent_command",
        "model",
        "test",
        "max_cost_usd",
        "max_kicks",
        "depends_on",
        "on_failure",
        "enabled",
    }
)
QUEUE_STATE_KEYS = frozenset(
    {
        "version",
        "queue_id",
        "repo",
        "status",
        "pause_reason",
        "created_at",
        "updated_at",
        "started_at",
        "ended_at",
        "pid",
        "current_job_id",
        "current_run_id",
        "window",
        "total_cost_usd",
        "tokens",
        "manifest_path",
        "spec_hash",
        "armed_by",
        "approved_at",
        "jobs",
    }
)
QUEUE_JOB_STATE_KEYS = frozenset(
    {
        "status",
        "title",
        "order",
        "attempt",
        "resume_count",
        "tokens",
        "depends_on",
        "contract_path",
        "contract_hash",
        "manifest_path",
        "spec_hash",
        "armed_by",
        "approved_at",
        "phase_count",
        "task_count",
        "run_id",
        "run_dir",
        "report_path",
        "started_at",
        "ended_at",
        "diagnosis",
        "exit_code",
        "cost_usd",
        "kicks",
        "effective_max_cost",
        "error",
        "lint_errors",
    }
)


class QueueLockBusy(RuntimeError):
    """Raised when a live queue daemon already owns ``queue.lock``."""


def _require_mapping(value: object, what: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{what} must be a mapping")
    return value


def _check_unknown_keys(
    data: Mapping[str, Any], allowed: frozenset[str], what: str
) -> None:
    unknown = [key for key in data if key not in allowed]
    if unknown:
        raise ValueError(
            f"unknown {what} key(s): "
            + ", ".join(sorted(str(key) for key in unknown))
        )


def _expect_bool(name: str, value: object) -> bool:
    if not isinstance(value, bool):
        raise ValueError(
            f"{name} must be a boolean, got {type(value).__name__}: {value!r}"
        )
    return value


def _expect_int(
    name: str,
    value: object,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(
            f"{name} must be an integer, got {type(value).__name__}: {value!r}"
        )
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{name} must be <= {maximum}, got {value}")
    return value


def _expect_number(
    name: str,
    value: object,
    *,
    minimum: float | None = None,
    exclusive_minimum: float | None = None,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(
            f"{name} must be a number, got {type(value).__name__}: {value!r}"
        )
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, got {value!r}")
    if minimum is not None and number < minimum:
        raise ValueError(f"{name} must be >= {minimum:g}, got {value!r}")
    if exclusive_minimum is not None and number <= exclusive_minimum:
        raise ValueError(
            f"{name} must be > {exclusive_minimum:g}, got {value!r}"
        )
    return number


def _expect_nonempty_str(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(
            f"{name} must be a non-empty string, got "
            f"{type(value).__name__}: {value!r}"
        )
    return value.strip()


def _expect_optional_str(name: str, value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(
            f"{name} must be a string or null, got {type(value).__name__}: "
            f"{value!r}"
        )
    text = value.strip()
    return text or None


def _expect_str_list(name: str, value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, (list, tuple)):
        values = list(value)
    else:
        raise ValueError(
            f"{name} must be a list of strings, got {type(value).__name__}"
        )
    out: list[str] = []
    for item in values:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{name} entries must be non-empty strings")
        out.append(item.strip())
    return out


def validate_job_id(job_id: object) -> str:
    if not isinstance(job_id, str):
        raise ValueError(f"job id must be a string, got {type(job_id).__name__}")
    if not JOB_ID_RE.match(job_id):
        raise ValueError(
            f"invalid job id {job_id!r}: must match {JOB_ID_RE.pattern}"
        )
    if ".." in job_id:
        raise ValueError(f"invalid job id {job_id!r}: '..' is not allowed")
    return job_id


def parse_window(value: object) -> tuple[str, str]:
    if not isinstance(value, str):
        raise ValueError(
            f"window must be a string HH:MM-HH:MM, got {type(value).__name__}"
        )
    text = value.strip()
    match = WINDOW_RE.match(text)
    if not match:
        raise ValueError(
            f"invalid window {value!r}: expected HH:MM-HH:MM"
        )
    start_h, start_m, end_h, end_m = (int(part) for part in match.groups())
    if start_h > 23 or end_h > 23 or start_m > 59 or end_m > 59:
        raise ValueError(f"invalid window {value!r}: hour/minute out of range")
    if (start_h, start_m) == (end_h, end_m):
        raise ValueError(f"invalid window {value!r}: start and end must differ")
    return f"{start_h:02d}:{start_m:02d}", f"{end_h:02d}:{end_m:02d}"


def window_to_dict(value: str | None) -> dict[str, str] | None:
    if value is None:
        return None
    start, end = parse_window(value)
    return {"start": start, "end": end}


def window_to_string(value: Mapping[str, Any] | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        start, end = parse_window(value)
        return f"{start}-{end}"
    data = _require_mapping(value, "window")
    unknown = [key for key in data if key not in {"start", "end"}]
    if unknown:
        raise ValueError(
            "unknown window key(s): "
            + ", ".join(sorted(str(key) for key in unknown))
        )
    start = _expect_nonempty_str("window.start", data.get("start"))
    end = _expect_nonempty_str("window.end", data.get("end"))
    start, end = parse_window(f"{start}-{end}")
    return f"{start}-{end}"


def resolve_tasks_file(repo: str | Path, tasks_file: object) -> str:
    if not isinstance(tasks_file, str) or not tasks_file.strip():
        raise ValueError("tasks_file must be a non-empty relative path")
    raw = tasks_file.strip()
    if (
        Path(raw).is_absolute()
        or raw.startswith(("/", "\\"))
        or re.match(r"^[A-Za-z]:", raw)
    ):
        raise ValueError(
            f"tasks_file must be relative to the repo, got {tasks_file!r}"
        )
    parts = Path(raw).parts
    if ".." in parts:
        raise ValueError(
            f"tasks_file must not contain '..' path segments: {tasks_file!r}"
        )
    root = Path(repo).resolve()
    candidate = (root / raw).resolve(strict=False)
    try:
        relative = candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError(
            f"tasks_file escapes repo: {tasks_file!r} -> {candidate}"
        ) from exc
    return relative.as_posix()


@dataclass(frozen=True, slots=True)
class QueuePaths:
    repo: Path

    @property
    def spec_file(self) -> Path:
        return self.repo / QUEUE_SPEC_RELATIVE_PATH

    @property
    def root(self) -> Path:
        return self.repo / QUEUE_DIR_RELATIVE_PATH

    @property
    def state_file(self) -> Path:
        return self.root / "state.json"

    @property
    def manifest_file(self) -> Path:
        return self.root / "manifest.yaml"

    @property
    def events_file(self) -> Path:
        return self.root / "events.jsonl"

    @property
    def report_file(self) -> Path:
        return self.root / "report.md"

    @property
    def lock_file(self) -> Path:
        return self.root / "queue.lock"

    @property
    def pause_request_file(self) -> Path:
        return self.root / "pause.request"

    @property
    def stop_request_file(self) -> Path:
        return self.root / "stop.request"

    def job_dir(self, job_id: str) -> Path:
        safe_id = validate_job_id(job_id)
        return self.root / "jobs" / safe_id

    def job_spec_file(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "spec.json"

    def job_contract_file(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "tasks.yaml"

    def job_lint_file(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "lint.json"


def queue_paths(repo: str | Path) -> QueuePaths:
    return QueuePaths(Path(repo).resolve())


@dataclass(frozen=True, slots=True)
class QueueSettings:
    default_profile: str = "overnight"
    adapter: str = "opencode"
    model: str | None = None
    test: str | None = None
    stop_on_failure: bool = True
    max_total_cost_usd: float = 0.0
    window: str | None = None
    max_jobs_per_night: int = 0
    poll_interval_sec: float = 2.0
    auto_resume_interrupted: bool = True
    max_auto_resumes: int = 2
    agent_command: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "default_profile": self.default_profile,
            "adapter": self.adapter,
            "agent_command": self.agent_command,
            "model": self.model,
            "test": self.test,
            "stop_on_failure": self.stop_on_failure,
            "max_total_cost_usd": self.max_total_cost_usd,
            "window": self.window,
            "max_jobs_per_night": self.max_jobs_per_night,
            "poll_interval_sec": self.poll_interval_sec,
            "auto_resume_interrupted": self.auto_resume_interrupted,
            "max_auto_resumes": self.max_auto_resumes,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "QueueSettings":
        base = cls()
        if data is None:
            return base
        mapping = _require_mapping(data, "queue settings")
        _check_unknown_keys(mapping, QUEUE_SETTINGS_KEYS, "queue settings")

        def raw(name: str) -> object:
            return mapping[name] if name in mapping else getattr(base, name)

        default_profile = _expect_nonempty_str(
            "default_profile", raw("default_profile")
        ).lower()
        if default_profile not in PROFILE_NAMES:
            raise ValueError(
                "default_profile must be one of "
                f"{', '.join(PROFILE_NAMES)}; got {default_profile!r}"
            )
        adapter = _expect_nonempty_str("adapter", raw("adapter"))
        agent_command_raw = raw("agent_command")
        agent_command = (
            None
            if agent_command_raw is None
            else _expect_nonempty_str("agent_command", agent_command_raw)
        )
        model = _expect_optional_str("model", raw("model"))
        test = _expect_optional_str("test", raw("test"))
        stop_on_failure = _expect_bool(
            "stop_on_failure", raw("stop_on_failure")
        )
        max_total_cost_usd = _expect_number(
            "max_total_cost_usd", raw("max_total_cost_usd"), minimum=0.0
        )
        window_value = raw("window")
        window = (
            None
            if window_value is None or window_value == ""
            else window_to_string(window_value)
        )
        max_jobs_per_night = _expect_int(
            "max_jobs_per_night", raw("max_jobs_per_night"), minimum=0
        )
        poll_interval_sec = _expect_number(
            "poll_interval_sec",
            raw("poll_interval_sec"),
            exclusive_minimum=0.0,
        )
        auto_resume_interrupted = _expect_bool(
            "auto_resume_interrupted", raw("auto_resume_interrupted")
        )
        max_auto_resumes = _expect_int(
            "max_auto_resumes", raw("max_auto_resumes"), minimum=0
        )
        return cls(
            default_profile=default_profile,
            adapter=adapter,
            agent_command=agent_command,
            model=model,
            test=test,
            stop_on_failure=stop_on_failure,
            max_total_cost_usd=max_total_cost_usd,
            window=window,
            max_jobs_per_night=max_jobs_per_night,
            poll_interval_sec=poll_interval_sec,
            auto_resume_interrupted=auto_resume_interrupted,
            max_auto_resumes=max_auto_resumes,
        )


@dataclass(frozen=True, slots=True)
class QueueJobSpec:
    id: str
    title: str = ""
    prompt: str | None = None
    tasks_file: str | None = None
    scope: list[str] = field(default_factory=list)
    verify: str | None = None
    via: str = "rules"
    phases: str = "auto"
    profile: str | None = None
    adapter: str | None = None
    agent_command: str | None = None
    model: str | None = None
    test: str | None = None
    max_cost_usd: float = 0.0
    max_kicks: int | None = None
    depends_on: list[str] = field(default_factory=list)
    on_failure: str = "stop"
    enabled: bool = True
    on_failure_explicit: bool = field(
        default=False, compare=False, repr=False
    )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "title": self.title,
            "via": self.via,
            "phases": self.phases,
            "max_cost_usd": self.max_cost_usd,
            "enabled": self.enabled,
        }
        if self.on_failure != "stop" or self.on_failure_explicit:
            data["on_failure"] = self.on_failure
        if self.prompt is not None:
            data["prompt"] = self.prompt
        if self.tasks_file is not None:
            data["tasks_file"] = self.tasks_file
        if self.scope:
            data["scope"] = list(self.scope)
        if self.verify is not None:
            data["verify"] = self.verify
        if self.profile is not None:
            data["profile"] = self.profile
        if self.adapter is not None:
            data["adapter"] = self.adapter
        if self.agent_command is not None:
            data["agent_command"] = self.agent_command
        if self.model is not None:
            data["model"] = self.model
        if self.test is not None:
            data["test"] = self.test
        if self.max_kicks is not None:
            data["max_kicks"] = self.max_kicks
        if self.depends_on:
            data["depends_on"] = list(self.depends_on)
        return data

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        repo: str | Path | None = None,
    ) -> "QueueJobSpec":
        mapping = _require_mapping(data, "queue job")
        _check_unknown_keys(mapping, QUEUE_JOB_SPEC_KEYS, "queue job")

        job_id = validate_job_id(mapping.get("id"))
        title_raw = mapping.get("title", "")
        if title_raw is None:
            title = ""
        elif isinstance(title_raw, str):
            title = title_raw.strip()
        else:
            raise ValueError(
                f"job {job_id}: title must be a string, got "
                f"{type(title_raw).__name__}"
            )

        prompt_raw = mapping.get("prompt")
        tasks_raw = mapping.get("tasks_file")
        if prompt_raw is not None and tasks_raw is not None:
            raise ValueError(
                f"job {job_id}: specify exactly one of prompt or tasks_file"
            )
        if prompt_raw is None and tasks_raw is None:
            raise ValueError(
                f"job {job_id}: one of prompt or tasks_file is required"
            )

        prompt: str | None = None
        tasks_file: str | None = None
        if prompt_raw is not None:
            prompt = _expect_nonempty_str(f"job {job_id}: prompt", prompt_raw)
        if tasks_raw is not None:
            if repo is not None:
                tasks_file = resolve_tasks_file(repo, tasks_raw)
            else:
                if not isinstance(tasks_raw, str) or not tasks_raw.strip():
                    raise ValueError(
                        f"job {job_id}: tasks_file must be a non-empty "
                        "relative path"
                    )
                raw_path = tasks_raw.strip()
                if (
                    Path(raw_path).is_absolute()
                    or raw_path.startswith(("/", "\\"))
                    or re.match(r"^[A-Za-z]:", raw_path)
                    or ".." in Path(raw_path).parts
                ):
                    raise ValueError(
                        f"job {job_id}: tasks_file must be a relative path "
                        "inside the repo"
                    )
                tasks_file = raw_path

        scope = _expect_str_list(f"job {job_id}: scope", mapping.get("scope"))
        verify = _expect_optional_str(
            f"job {job_id}: verify", mapping.get("verify")
        )
        via = _expect_nonempty_str(
            f"job {job_id}: via", mapping.get("via", "rules")
        )
        if via not in {"rules", "opencode"}:
            raise ValueError(
                f"job {job_id}: via must be rules or opencode, got {via!r}"
            )
        phases = _expect_nonempty_str(
            f"job {job_id}: phases", mapping.get("phases", "auto")
        )
        if phases not in {"none", "auto", "manual"}:
            raise ValueError(
                f"job {job_id}: phases must be none, auto or manual, got "
                f"{phases!r}"
            )
        profile = _expect_optional_str(
            f"job {job_id}: profile", mapping.get("profile")
        )
        if profile is not None:
            profile = profile.lower()
            if profile not in PROFILE_NAMES:
                raise ValueError(
                    f"job {job_id}: profile must be one of "
                    f"{', '.join(PROFILE_NAMES)}; got {profile!r}"
                )
        adapter = _expect_optional_str(
            f"job {job_id}: adapter", mapping.get("adapter")
        )
        agent_command_raw = mapping.get("agent_command")
        agent_command = (
            None
            if agent_command_raw is None
            else _expect_nonempty_str(
                f"job {job_id}: agent_command", agent_command_raw
            )
        )
        model = _expect_optional_str(
            f"job {job_id}: model", mapping.get("model")
        )
        test = _expect_optional_str(
            f"job {job_id}: test", mapping.get("test")
        )
        max_cost_usd = _expect_number(
            f"job {job_id}: max_cost_usd",
            mapping.get("max_cost_usd", 0.0),
            minimum=0.0,
        )
        max_kicks_raw = mapping.get("max_kicks")
        max_kicks = (
            None
            if max_kicks_raw is None
            else _expect_int(
                f"job {job_id}: max_kicks", max_kicks_raw, minimum=1
            )
        )
        depends_on = _expect_str_list(
            f"job {job_id}: depends_on", mapping.get("depends_on")
        )
        for dep in depends_on:
            validate_job_id(dep)
        if len(set(depends_on)) != len(depends_on):
            raise ValueError(f"job {job_id}: duplicate depends_on entry")
        on_failure = _expect_nonempty_str(
            f"job {job_id}: on_failure", mapping.get("on_failure", "stop")
        )
        if on_failure not in {"stop", "continue"}:
            raise ValueError(
                f"job {job_id}: on_failure must be stop or continue, got "
                f"{on_failure!r}"
            )
        enabled = _expect_bool(
            f"job {job_id}: enabled", mapping.get("enabled", True)
        )
        return cls(
            id=job_id,
            title=title,
            prompt=prompt,
            tasks_file=tasks_file,
            scope=scope,
            verify=verify,
            via=via,
            phases=phases,
            profile=profile,
            adapter=adapter,
            agent_command=agent_command,
            model=model,
            test=test,
            max_cost_usd=max_cost_usd,
            max_kicks=max_kicks,
            depends_on=depends_on,
            on_failure=on_failure,
            enabled=enabled,
            on_failure_explicit="on_failure" in mapping,
        )


@dataclass(frozen=True, slots=True)
class QueueSpec:
    version: int = SUPPORTED_QUEUE_VERSION
    settings: QueueSettings = field(default_factory=QueueSettings)
    jobs: list[QueueJobSpec] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "settings": self.settings.to_dict(),
            "jobs": [job.to_dict() for job in self.jobs],
        }

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        repo: str | Path | None = None,
    ) -> "QueueSpec":
        mapping = _require_mapping(data, "queue spec")
        _check_unknown_keys(mapping, QUEUE_SPEC_KEYS, "queue spec")
        if "version" not in mapping:
            raise ValueError("queue spec is missing version")
        version = mapping["version"]
        if (
            isinstance(version, bool)
            or not isinstance(version, int)
            or version != SUPPORTED_QUEUE_VERSION
        ):
            raise ValueError(
                f"unsupported queue spec version: {version!r} "
                f"(expected {SUPPORTED_QUEUE_VERSION})"
            )
        settings = QueueSettings.from_dict(mapping.get("settings"))
        jobs_raw = mapping.get("jobs")
        if jobs_raw is None:
            jobs_raw = []
        if not isinstance(jobs_raw, list):
            raise ValueError("queue spec jobs must be a list")
        jobs: list[QueueJobSpec] = []
        seen: set[str] = set()
        for index, item in enumerate(jobs_raw):
            job = QueueJobSpec.from_dict(
                _require_mapping(item, f"jobs[{index}]"), repo=repo
            )
            if job.id in seen:
                raise ValueError(f"duplicate job id {job.id!r}")
            seen.add(job.id)
            jobs.append(job)
        for job in jobs:
            for dep in job.depends_on:
                if dep not in seen:
                    raise ValueError(
                        f"job {job.id}: depends_on unknown job {dep!r}"
                    )
                if dep == job.id:
                    raise ValueError(f"job {job.id}: depends on itself")
        _validate_job_dependencies_acyclic(jobs)
        return cls(version=version, settings=settings, jobs=jobs)


def _validate_job_dependencies_acyclic(jobs: list[QueueJobSpec]) -> None:
    by_id = {job.id: job for job in jobs}
    state: dict[str, int] = {}

    def visit(job_id: str, trail: list[str]) -> None:
        color = state.get(job_id, 0)
        if color == 1:
            cycle = " -> ".join([*trail, job_id])
            raise ValueError(f"job dependency cycle: {cycle}")
        if color == 2:
            return
        state[job_id] = 1
        for dep in by_id[job_id].depends_on:
            visit(dep, [*trail, job_id])
        state[job_id] = 2

    for job in jobs:
        if state.get(job.id, 0) == 0:
            visit(job.id, [])


@dataclass(slots=True)
class QueueJobState:
    status: str = "draft"
    title: str = ""
    order: int = 0
    attempt: int = 0
    resume_count: int = 0
    tokens: int | None = None
    depends_on: list[str] = field(default_factory=list)
    contract_path: str | None = None
    contract_hash: str | None = None
    manifest_path: str | None = None
    spec_hash: str | None = None
    armed_by: str | None = None
    approved_at: str | None = None
    phase_count: int | None = None
    task_count: int | None = None
    run_id: str | None = None
    run_dir: str | None = None
    report_path: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    diagnosis: str | None = None
    exit_code: int | None = None
    cost_usd: float = 0.0
    kicks: int = 0
    effective_max_cost: float | None = None
    error: str | None = None
    lint_errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "title": self.title,
            "order": self.order,
            "attempt": self.attempt,
            "resume_count": self.resume_count,
            "tokens": self.tokens,
            "depends_on": list(self.depends_on),
            "contract_path": self.contract_path,
            "contract_hash": self.contract_hash,
            "manifest_path": self.manifest_path,
            "spec_hash": self.spec_hash,
            "armed_by": self.armed_by,
            "approved_at": self.approved_at,
            "phase_count": self.phase_count,
            "task_count": self.task_count,
            "run_id": self.run_id,
            "run_dir": self.run_dir,
            "report_path": self.report_path,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "diagnosis": self.diagnosis,
            "exit_code": self.exit_code,
            "cost_usd": self.cost_usd,
            "kicks": self.kicks,
            "effective_max_cost": self.effective_max_cost,
            "error": self.error,
            "lint_errors": list(self.lint_errors),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "QueueJobState":
        mapping = _require_mapping(data, "queue job state")
        _check_unknown_keys(mapping, QUEUE_JOB_STATE_KEYS, "queue job state")
        status = _expect_nonempty_str(
            "job state status", mapping.get("status", "draft")
        )
        if status not in JOB_STATUSES:
            raise ValueError(f"invalid queue job status: {status!r}")
        title_raw = mapping.get("title", "")
        if title_raw is None:
            title = ""
        elif isinstance(title_raw, str):
            title = title_raw
        else:
            raise ValueError("job state title must be a string")
        order = _expect_int(
            "job state order", mapping.get("order", 0), minimum=0
        )
        attempt = _expect_int(
            "job state attempt", mapping.get("attempt", 0), minimum=0
        )
        resume_count = _expect_int(
            "job state resume_count",
            mapping.get("resume_count", 0),
            minimum=0,
        )
        tokens_raw = mapping.get("tokens")
        tokens = (
            None
            if tokens_raw is None
            else _expect_int("job state tokens", tokens_raw, minimum=0)
        )
        depends_on = _expect_str_list(
            "job state depends_on", mapping.get("depends_on")
        )
        for dep in depends_on:
            validate_job_id(dep)
        phase_count_raw = mapping.get("phase_count")
        phase_count = (
            None
            if phase_count_raw is None
            else _expect_int(
                "job state phase_count", phase_count_raw, minimum=0
            )
        )
        task_count_raw = mapping.get("task_count")
        task_count = (
            None
            if task_count_raw is None
            else _expect_int("job state task_count", task_count_raw, minimum=0)
        )
        exit_code_raw = mapping.get("exit_code")
        exit_code = (
            None
            if exit_code_raw is None
            else _expect_int(
                "job state exit_code", exit_code_raw, minimum=-255, maximum=255
            )
        )
        cost_usd = _expect_number(
            "job state cost_usd",
            mapping.get("cost_usd", 0.0),
            minimum=0.0,
        )
        kicks = _expect_int(
            "job state kicks", mapping.get("kicks", 0), minimum=0
        )
        effective_raw = mapping.get("effective_max_cost")
        effective_max_cost = (
            None
            if effective_raw is None
            else _expect_number(
                "job state effective_max_cost",
                effective_raw,
                minimum=0.0,
            )
        )
        lint_errors = _expect_str_list(
            "job state lint_errors", mapping.get("lint_errors")
        )
        return cls(
            status=status,
            title=title,
            order=order,
            attempt=attempt,
            resume_count=resume_count,
            tokens=tokens,
            depends_on=depends_on,
            contract_path=_expect_optional_str(
                "job state contract_path", mapping.get("contract_path")
            ),
            contract_hash=_expect_optional_str(
                "job state contract_hash", mapping.get("contract_hash")
            ),
            manifest_path=_expect_optional_str(
                "job state manifest_path", mapping.get("manifest_path")
            ),
            spec_hash=_expect_optional_str(
                "job state spec_hash", mapping.get("spec_hash")
            ),
            armed_by=_expect_optional_str(
                "job state armed_by", mapping.get("armed_by")
            ),
            approved_at=_expect_optional_str(
                "job state approved_at", mapping.get("approved_at")
            ),
            phase_count=phase_count,
            task_count=task_count,
            run_id=_expect_optional_str(
                "job state run_id", mapping.get("run_id")
            ),
            run_dir=_expect_optional_str(
                "job state run_dir", mapping.get("run_dir")
            ),
            report_path=_expect_optional_str(
                "job state report_path", mapping.get("report_path")
            ),
            started_at=_expect_optional_str(
                "job state started_at", mapping.get("started_at")
            ),
            ended_at=_expect_optional_str(
                "job state ended_at", mapping.get("ended_at")
            ),
            diagnosis=_expect_optional_str(
                "job state diagnosis", mapping.get("diagnosis")
            ),
            exit_code=exit_code,
            cost_usd=cost_usd,
            kicks=kicks,
            effective_max_cost=effective_max_cost,
            error=_expect_optional_str(
                "job state error", mapping.get("error")
            ),
            lint_errors=lint_errors,
        )


@dataclass(slots=True)
class QueueState:
    version: int = SUPPORTED_STATE_VERSION
    queue_id: str = ""
    repo: str = ""
    status: str = "idle"
    pause_reason: str | None = None
    created_at: str = ""
    updated_at: str = ""
    started_at: str | None = None
    ended_at: str | None = None
    pid: int | None = None
    current_job_id: str | None = None
    current_run_id: str | None = None
    window: dict[str, str] | None = None
    total_cost_usd: float = 0.0
    tokens: int | None = None
    manifest_path: str | None = None
    spec_hash: str | None = None
    armed_by: str | None = None
    approved_at: str | None = None
    jobs: dict[str, QueueJobState] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "queue_id": self.queue_id,
            "repo": self.repo,
            "status": self.status,
            "pause_reason": self.pause_reason,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "pid": self.pid,
            "current_job_id": self.current_job_id,
            "current_run_id": self.current_run_id,
            "window": dict(self.window) if self.window is not None else None,
            "total_cost_usd": self.total_cost_usd,
            "tokens": self.tokens,
            "manifest_path": self.manifest_path,
            "spec_hash": self.spec_hash,
            "armed_by": self.armed_by,
            "approved_at": self.approved_at,
            "jobs": {job_id: job.to_dict() for job_id, job in self.jobs.items()},
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "QueueState":
        mapping = _require_mapping(data, "queue state")
        _check_unknown_keys(mapping, QUEUE_STATE_KEYS, "queue state")
        if "version" not in mapping:
            raise ValueError("queue state is missing version")
        version = mapping["version"]
        if (
            isinstance(version, bool)
            or not isinstance(version, int)
            or version != SUPPORTED_STATE_VERSION
        ):
            raise ValueError(
                f"unsupported queue state version: {version!r} "
                f"(expected {SUPPORTED_STATE_VERSION})"
            )
        status = _expect_nonempty_str(
            "queue state status", mapping.get("status", "idle")
        )
        if status not in QUEUE_STATUSES:
            raise ValueError(f"invalid queue status: {status!r}")
        pid_raw = mapping.get("pid")
        pid = (
            None
            if pid_raw is None
            else _expect_int("queue state pid", pid_raw, minimum=0)
        )
        tokens_raw = mapping.get("tokens")
        tokens = (
            None
            if tokens_raw is None
            else _expect_int("queue state tokens", tokens_raw, minimum=0)
        )
        total_cost_usd = _expect_number(
            "queue state total_cost_usd",
            mapping.get("total_cost_usd", 0.0),
            minimum=0.0,
        )
        window_value = mapping.get("window")
        if window_value is None:
            window: dict[str, str] | None = None
        else:
            window_text = window_to_string(window_value)
            assert window_text is not None
            start, end = window_text.split("-", 1)
            window = {"start": start, "end": end}
        jobs_raw = mapping.get("jobs")
        if jobs_raw is None:
            jobs_raw = {}
        jobs_mapping = _require_mapping(jobs_raw, "queue state jobs")
        jobs: dict[str, QueueJobState] = {}
        for job_id, job_state in jobs_mapping.items():
            safe_id = validate_job_id(job_id)
            jobs[safe_id] = QueueJobState.from_dict(
                _require_mapping(job_state, f"job state {safe_id}")
            )
        return cls(
            version=version,
            queue_id=_expect_optional_str(
                "queue state queue_id", mapping.get("queue_id")
            )
            or "",
            repo=_expect_optional_str(
                "queue state repo", mapping.get("repo")
            )
            or "",
            status=status,
            pause_reason=_expect_optional_str(
                "queue state pause_reason", mapping.get("pause_reason")
            ),
            created_at=_expect_optional_str(
                "queue state created_at", mapping.get("created_at")
            )
            or "",
            updated_at=_expect_optional_str(
                "queue state updated_at", mapping.get("updated_at")
            )
            or "",
            started_at=_expect_optional_str(
                "queue state started_at", mapping.get("started_at")
            ),
            ended_at=_expect_optional_str(
                "queue state ended_at", mapping.get("ended_at")
            ),
            pid=pid,
            current_job_id=_expect_optional_str(
                "queue state current_job_id", mapping.get("current_job_id")
            ),
            current_run_id=_expect_optional_str(
                "queue state current_run_id", mapping.get("current_run_id")
            ),
            window=window,
            total_cost_usd=total_cost_usd,
            tokens=tokens,
            manifest_path=_expect_optional_str(
                "queue state manifest_path", mapping.get("manifest_path")
            ),
            spec_hash=_expect_optional_str(
                "queue state spec_hash", mapping.get("spec_hash")
            ),
            armed_by=_expect_optional_str(
                "queue state armed_by", mapping.get("armed_by")
            ),
            approved_at=_expect_optional_str(
                "queue state approved_at", mapping.get("approved_at")
            ),
            jobs=jobs,
        )


def new_queue_id() -> str:
    return f"q-{secrets.token_hex(4)}"


def new_queue_state(repo: str | Path, spec: QueueSpec | None = None) -> QueueState:
    root = Path(repo).resolve()
    normalized = (
        QueueSpec.from_dict(spec.to_dict(), repo=root)
        if spec is not None
        else QueueSpec()
    )
    now = utcnow()
    jobs: dict[str, QueueJobState] = {}
    for index, job in enumerate(normalized.jobs, 1):
        jobs[job.id] = QueueJobState(
            status="draft",
            title=job.title,
            order=index,
            depends_on=list(job.depends_on),
        )
    return QueueState(
        version=SUPPORTED_STATE_VERSION,
        queue_id=new_queue_id(),
        repo=str(root),
        status="idle",
        created_at=now,
        updated_at=now,
        window=window_to_dict(normalized.settings.window),
        manifest_path=None,
        spec_hash=None,
        armed_by=None,
        approved_at=None,
        jobs=jobs,
    )


def load_queue_spec_file(
    path: str | Path,
    *,
    repo: str | Path | None = None,
) -> QueueSpec:
    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ValueError(f"cannot read queue spec {target}: {exc}") from exc
    if not text.strip():
        raise ValueError(f"queue spec {target} is empty")
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid YAML in queue spec {target}: {exc}") from exc
    if raw is None:
        raise ValueError(f"queue spec {target} is empty")
    return QueueSpec.from_dict(
        _require_mapping(raw, f"queue spec {target}"),
        repo=repo,
    )


def load_queue_spec(repo: str | Path) -> QueueSpec:
    paths = queue_paths(repo)
    if not paths.spec_file.exists():
        return QueueSpec()
    return load_queue_spec_file(paths.spec_file, repo=paths.repo)


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(text.encode("utf-8"))
    os.replace(tmp, path)


def save_queue_spec(repo: str | Path, spec: QueueSpec) -> None:
    paths = queue_paths(repo)
    normalized = QueueSpec.from_dict(spec.to_dict(), repo=paths.repo)
    payload = yaml.safe_dump(
        normalized.to_dict(),
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )
    _write_text_atomic(paths.spec_file, payload)


def load_queue_state(
    repo: str | Path,
    *,
    missing_ok: bool = False,
) -> QueueState | None:
    paths = queue_paths(repo)
    if not paths.state_file.exists():
        if missing_ok:
            return None
        raise FileNotFoundError(f"queue state not found: {paths.state_file}")
    try:
        raw = json.loads(paths.state_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(
            f"corrupt queue state {paths.state_file}: {exc}"
        ) from exc
    try:
        return QueueState.from_dict(
            _require_mapping(raw, f"queue state {paths.state_file}")
        )
    except ValueError as exc:
        raise ValueError(
            f"invalid queue state {paths.state_file}: {exc}"
        ) from exc


def save_queue_state(repo: str | Path, state: QueueState) -> None:
    paths = queue_paths(repo)
    normalized = QueueState.from_dict(state.to_dict())
    write_json_atomic(paths.state_file, normalized.to_dict())


def append_event(repo: str | Path, event: Mapping[str, Any] | str) -> None:
    paths = queue_paths(repo)
    if isinstance(event, str):
        line = event.strip()
        if not line:
            raise ValueError("event must not be empty")
    elif isinstance(event, Mapping):
        line = json.dumps(event, ensure_ascii=False)
    else:
        raise ValueError(
            f"event must be a mapping or JSON string, got "
            f"{type(event).__name__}"
        )
    paths.events_file.parent.mkdir(parents=True, exist_ok=True)
    with paths.events_file.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def load_events(repo: str | Path) -> list[dict[str, Any]]:
    paths = queue_paths(repo)
    if not paths.events_file.exists():
        return []
    events: list[dict[str, Any]] = []
    for line_no, line in enumerate(
        paths.events_file.read_text(encoding="utf-8").splitlines(), 1
    ):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"corrupt queue events {paths.events_file} line {line_no}: "
                f"{exc}"
            ) from exc
        if not isinstance(raw, Mapping):
            raise ValueError(
                f"queue event line {line_no} must be a JSON object"
            )
        events.append(dict(raw))
    return events


def contract_hash(path: str | Path) -> str:
    return file_sha256(path)


def spec_hash_for_manifest(manifest_bytes: bytes, order: list[str] | tuple[str, ...]) -> str:
    order_bytes = "\n".join(order).encode("utf-8")
    return sha256_bytes(manifest_bytes + b"\n" + order_bytes)


def snapshot_manifest(
    repo: str | Path,
    *,
    spec: QueueSpec | None = None,
) -> str:
    paths = queue_paths(repo)
    source = load_queue_spec(repo) if spec is None else spec
    normalized = QueueSpec.from_dict(source.to_dict(), repo=paths.repo)
    manifest_text = yaml.safe_dump(
        normalized.to_dict(),
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )
    manifest_bytes = manifest_text.encode("utf-8")
    _write_text_atomic(paths.manifest_file, manifest_text)
    return spec_hash_for_manifest(
        manifest_bytes, [job.id for job in normalized.jobs]
    )


def _manifest_bytes(manifest: str | Path | bytes) -> bytes | None:
    if isinstance(manifest, bytes):
        return manifest
    if isinstance(manifest, Path):
        try:
            return manifest.read_bytes()
        except OSError:
            return None
    if isinstance(manifest, str):
        path = Path(manifest)
        try:
            if path.exists():
                return path.read_bytes()
        except OSError:
            return None
        return manifest.encode("utf-8")
    return None


def verify_spec_hash(
    manifest: str | Path | bytes,
    state: QueueState | Mapping[str, Any] | str | None,
) -> bool:
    manifest_bytes = _manifest_bytes(manifest)
    if manifest_bytes is None:
        return False
    try:
        raw = yaml.safe_load(manifest_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, yaml.YAMLError):
        return False
    if not isinstance(raw, Mapping):
        return False
    jobs = raw.get("jobs")
    if not isinstance(jobs, list):
        return False
    order: list[str] = []
    for job in jobs:
        if not isinstance(job, Mapping):
            return False
        job_id = job.get("id")
        if not isinstance(job_id, str) or not job_id:
            return False
        order.append(job_id)
    expected: str | None
    if isinstance(state, QueueState):
        expected = state.spec_hash
    elif isinstance(state, Mapping):
        value = state.get("spec_hash")
        expected = value if isinstance(value, str) else None
    elif isinstance(state, str):
        expected = state
    else:
        expected = None
    if not expected:
        return False
    computed = spec_hash_for_manifest(manifest_bytes, order)
    return hmac.compare_digest(computed, expected)


@dataclass(frozen=True, slots=True)
class QueueLock:
    pid: int
    queue_id: str
    token: str
    started_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "pid": self.pid,
            "queue_id": self.queue_id,
            "token": self.token,
            "started_at": self.started_at,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "QueueLock":
        mapping = _require_mapping(data, "queue lock")
        return cls(
            pid=_expect_int("queue lock pid", mapping.get("pid"), minimum=1),
            queue_id=_expect_nonempty_str(
                "queue lock queue_id", mapping.get("queue_id")
            ),
            token=_expect_nonempty_str(
                "queue lock token", mapping.get("token")
            ),
            started_at=_expect_nonempty_str(
                "queue lock started_at", mapping.get("started_at")
            ),
        )


def read_queue_lock(repo: str | Path) -> QueueLock | None:
    paths = queue_paths(repo)
    if not paths.lock_file.exists():
        return None
    try:
        raw = json.loads(paths.lock_file.read_text(encoding="utf-8"))
        if not isinstance(raw, Mapping):
            return None
        return QueueLock.from_dict(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None


def is_queue_lock_alive(repo: str | Path) -> bool:
    lock = read_queue_lock(repo)
    return bool(lock and winproc.pid_alive(lock.pid))


def acquire_queue_lock(
    repo: str | Path,
    queue_id: str,
    *,
    pid: int | None = None,
    token: str | None = None,
    started_at: str | None = None,
) -> QueueLock:
    paths = queue_paths(repo)
    paths.root.mkdir(parents=True, exist_ok=True)
    lock = QueueLock(
        pid=os.getpid() if pid is None else _expect_int(
            "queue lock pid", pid, minimum=1
        ),
        queue_id=_expect_nonempty_str("queue_id", queue_id),
        token=token or secrets.token_hex(8),
        started_at=started_at or utcnow(),
    )
    payload = json.dumps(lock.to_dict(), ensure_ascii=False).encode("utf-8")
    for _ in range(2):
        try:
            fd = os.open(
                paths.lock_file,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                0o644,
            )
        except FileExistsError:
            existing = read_queue_lock(paths.repo)
            if existing and winproc.pid_alive(existing.pid):
                raise QueueLockBusy(
                    f"queue is already running: queue_id={existing.queue_id} "
                    f"pid={existing.pid}"
                )
            try:
                paths.lock_file.unlink()
            except FileNotFoundError:
                pass
            continue
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
        return lock
    raise QueueLockBusy(
        f"could not acquire queue lock at {paths.lock_file}"
    )


def release_queue_lock(
    repo: str | Path,
    token_or_lock: str | QueueLock,
) -> bool:
    token = (
        token_or_lock.token
        if isinstance(token_or_lock, QueueLock)
        else token_or_lock
    )
    paths = queue_paths(repo)
    existing = read_queue_lock(paths.repo)
    if existing is None:
        return False
    if not hmac.compare_digest(existing.token, token):
        return False
    try:
        paths.lock_file.unlink()
    except FileNotFoundError:
        return False
    return True


def acquire_queue_repo_lock(
    repo: str | Path,
    queue_id: str,
    *,
    run_id: str | None = None,
    token: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Acquire the shared repo lock with kind='queue' for a queue job."""

    return acquire_repo_lock(
        repo,
        "queue",
        owner_id=queue_id,
        run_id=run_id,
        queue_id=queue_id,
        token=token,
    )


def repo_lock_env(token: str) -> dict[str, str]:
    """Environment overlay to pass an adopted repo-lock token to a child."""

    return {REPO_LOCK_TOKEN_ENV: token}


# ---------------------------------------------------------------------------
# Window, manifest guard, reports and pause/stop helpers
# ---------------------------------------------------------------------------


def _parse_hhmm_to_seconds(value: str) -> float:
    hours, minutes = value.split(":", 1)
    return int(hours) * 3600 + int(minutes) * 60


def queue_window_bounds(
    now_ts: float, window: str
) -> tuple[bool, float, float]:
    """Return (inside, start_ts, end_ts) for the active/next local window.

    For overnight windows (start > end), the interval crosses midnight.
    ``start_ts``/``end_ts`` are the bounds of the active window when inside,
    or of the next occurrence when outside.
    """

    start_text, end_text = parse_window(window)
    now_dt = datetime.fromtimestamp(now_ts)
    current = (
        now_dt.hour * 3600
        + now_dt.minute * 60
        + now_dt.second
        + now_dt.microsecond / 1_000_000
    )
    start = _parse_hhmm_to_seconds(start_text)
    end = _parse_hhmm_to_seconds(end_text)
    midnight = datetime(now_dt.year, now_dt.month, now_dt.day).timestamp()

    if start < end:
        if start <= current < end:
            return True, midnight + start, midnight + end
        if current < start:
            return False, midnight + start, midnight + end
        return False, midnight + 86400 + start, midnight + 86400 + end

    # Overnight window: [start, 24:00) U [00:00, end).
    duration = (86400 - start) + end
    if current >= start:
        start_ts = midnight + start
        return True, start_ts, start_ts + duration
    if current < end:
        start_ts = midnight - 86400 + start
        return True, start_ts, start_ts + duration
    start_ts = midnight + start
    return False, start_ts, start_ts + duration


def queue_window_state(now_ts: float, window: str) -> tuple[bool, float]:
    """Return (inside_window, next_start_epoch) for a local-time window."""

    inside, start_ts, _end_ts = queue_window_bounds(now_ts, window)
    return inside, now_ts if inside else start_ts


def current_queue_spec_hash(repo: str | Path) -> str | None:
    try:
        spec = load_queue_spec(repo)
        manifest_text = yaml.safe_dump(
            spec.to_dict(),
            sort_keys=False,
            allow_unicode=True,
            default_flow_style=False,
        )
        return spec_hash_for_manifest(
            manifest_text.encode("utf-8"),
            [job.id for job in spec.jobs],
        )
    except (OSError, ValueError):
        return None


def _queue_iso_duration(started_at: str | None, ended_at: str | None) -> str:
    if not started_at or not ended_at:
        return "-"
    try:
        start = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
        end = datetime.fromisoformat(ended_at.replace("Z", "+00:00"))
    except ValueError:
        return "-"
    seconds = max(0, int((end - start).total_seconds()))
    if seconds < 60:
        return f"{seconds}s"
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {seconds}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m"


def _format_cost(value: float | None) -> str:
    if value is None:
        return "-"
    return f"${float(value):.4f}"


def collect_queue_report(repo: str | Path) -> dict[str, Any]:
    """Read-only report payload derived from state + frozen manifest."""

    paths = queue_paths(repo)
    state = load_queue_state(paths.repo, missing_ok=True)
    spec: QueueSpec | None = None
    if paths.manifest_file.exists():
        try:
            spec = load_queue_spec_file(paths.manifest_file, repo=paths.repo)
        except ValueError:
            spec = None
    if spec is None:
        try:
            spec = load_queue_spec(paths.repo)
        except ValueError:
            spec = None

    spec_by_id = {job.id: job for job in spec.jobs} if spec else {}
    state_jobs = state.jobs if state is not None else {}
    ordered_ids: list[str] = []
    if spec is not None:
        ordered_ids.extend(job.id for job in spec.jobs)
    ordered_ids.extend(
        job_id for job_id in state_jobs if job_id not in ordered_ids
    )

    rows: list[dict[str, Any]] = []
    counts: dict[str, int] = {
        key: 0
        for key in (
            "draft",
            "needs_input",
            "ready",
            "armed",
            "running",
            "done",
            "failed",
            "timeout",
            "cancelled",
            "interrupted",
            "blocked",
            "skipped",
        )
    }
    for order, job_id in enumerate(ordered_ids, 1):
        job_spec = spec_by_id.get(job_id)
        job_state = state_jobs.get(job_id)
        if job_state is not None:
            status = job_state.status
        elif job_spec is not None and not job_spec.enabled:
            status = "skipped"
        else:
            status = "draft"
        if job_spec is not None and not job_spec.enabled:
            status = "skipped"
        counts[status] = counts.get(status, 0) + 1
        title = (
            job_state.title
            if job_state is not None and job_state.title
            else (job_spec.title if job_spec is not None else "")
        )
        rows.append(
            {
                "order": (
                    job_state.order
                    if job_state is not None and job_state.order
                    else order
                ),
                "id": job_id,
                "title": title,
                "status": status,
                "diagnosis": (
                    job_state.diagnosis if job_state is not None else None
                ),
                "run_id": (
                    job_state.run_id if job_state is not None else None
                ),
                "duration": _queue_iso_duration(
                    job_state.started_at if job_state is not None else None,
                    job_state.ended_at if job_state is not None else None,
                ),
                "kicks": job_state.kicks if job_state is not None else 0,
                "cost_usd": (
                    job_state.cost_usd if job_state is not None else 0.0
                ),
                "tokens": (
                    job_state.tokens if job_state is not None else None
                ),
                "effective_max_cost": (
                    job_state.effective_max_cost
                    if job_state is not None
                    else None
                ),
                "contract_path": (
                    job_state.contract_path
                    if job_state is not None
                    else None
                ),
                "contract_hash": (
                    job_state.contract_hash
                    if job_state is not None
                    else None
                ),
                "report_path": (
                    job_state.report_path
                    if job_state is not None
                    else None
                ),
                "attempt": (
                    job_state.attempt if job_state is not None else 0
                ),
                "resume_count": (
                    job_state.resume_count if job_state is not None else 0
                ),
                "armed_by": (
                    job_state.armed_by if job_state is not None else None
                ),
                "approved_at": (
                    job_state.approved_at if job_state is not None else None
                ),
                "error": job_state.error if job_state is not None else None,
                "lint_errors": (
                    list(job_state.lint_errors)
                    if job_state is not None
                    else []
                ),
                "depends_on": (
                    list(job_spec.depends_on)
                    if job_spec is not None
                    else (
                        list(job_state.depends_on)
                        if job_state is not None
                        else []
                    )
                ),
            }
        )

    armed_remaining = sum(
        1 for row in rows if row["status"] == "armed"
    )
    blockers: list[str] = []
    spec_changed = False
    if state is not None and state.spec_hash:
        spec_changed = current_queue_spec_hash(paths.repo) != state.spec_hash
    if spec_changed:
        blockers.append(
            "queue.yaml changed after arm; frozen manifest snapshot is still "
            "in use — stop, prepare and arm to apply"
        )
    for row in rows:
        if (
            row["status"] in {"needs_input", "blocked", "interrupted"}
            or row.get("error")
            or row.get("lint_errors")
        ):
            detail = row.get("error") or "; ".join(row.get("lint_errors") or [])
            blockers.append(
                f"{row['id']} ({row['status']}): {detail or 'needs review'}"
            )
    if state is not None and state.status == "paused" and state.pause_reason:
        blockers.append(f"Queue paused: {state.pause_reason}")

    next_actions: list[str] = []
    if armed_remaining > 0 and state is not None and state.status in {
        "paused",
        "stopped",
        "failed",
    }:
        next_actions.append(
            f"Resume armed jobs: waker queue resume --repo {paths.repo}"
        )
    if spec_changed:
        next_actions.append(
            "Stop, then run `waker queue prepare` and `waker queue arm` "
            "to apply the updated queue.yaml"
        )
    if counts.get("needs_input"):
        next_actions.append(
            f"Fix needs_input jobs and run: waker queue prepare --all --repo {paths.repo}"
        )
    if armed_remaining == 0 and any(
        row["status"] in {"draft", "needs_input", "ready"} for row in rows
    ):
        next_actions.append(
            f"Prepare and arm queue jobs: waker queue prepare --repo {paths.repo}"
        )
    if not next_actions:
        next_actions.append(
            "Review run reports under .waker/runs/<run_id>/report.md"
        )

    return {
        "queue_id": state.queue_id if state is not None else None,
        "repo": str(paths.repo),
        "status": state.status if state is not None else "idle",
        "pause_reason": state.pause_reason if state is not None else None,
        "started_at": state.started_at if state is not None else None,
        "ended_at": state.ended_at if state is not None else None,
        "window": state.window if state is not None else None,
        "total_cost_usd": (
            state.total_cost_usd if state is not None else 0.0
        ),
        "tokens": state.tokens if state is not None else None,
        "total_kicks": sum(int(row.get("kicks") or 0) for row in rows),
        "counts": counts,
        "armed_remaining": armed_remaining,
        "jobs": rows,
        "blockers": blockers,
        "spec_changed": spec_changed,
        "next_actions": next_actions,
    }


def render_queue_report_md(payload: Mapping[str, Any]) -> str:
    counts = payload.get("counts") or {}
    status = payload.get("status") or "idle"
    reason = payload.get("pause_reason")
    window_raw = payload.get("window")
    if isinstance(window_raw, Mapping):
        window_text = f"{window_raw.get('start', '?')}-{window_raw.get('end', '?')}"
    elif window_raw:
        window_text = str(window_raw)
    else:
        window_text = "-"
    lines = [
        "# Night Queue Report",
        "",
        f"- Queue: `{payload.get('queue_id') or '-'}`",
        f"- Repo: `{payload.get('repo') or '-'}`",
        f"- Status: **{status}**" + (f" (reason: {reason})" if reason else ""),
        f"- Started: {payload.get('started_at') or '-'}",
        f"- Ended: {payload.get('ended_at') or '-'}",
        f"- Window: {window_text}",
        "- Totals: "
        + ", ".join(
            f"{key}={counts.get(key, 0)}"
            for key in (
                "done",
                "failed",
                "timeout",
                "cancelled",
                "interrupted",
                "blocked",
                "skipped",
                "armed",
            )
        ),
        f"- Cost: {_format_cost(payload.get('total_cost_usd'))}",
        f"- Total kicks: {payload.get('total_kicks', 0)}",
        "- Tokens: "
        + (
            str(payload.get("tokens"))
            if payload.get("tokens") is not None
            else "unknown"
        ),
        f"- Armed for next night: {payload.get('armed_remaining', 0)} job(s)",
        "- Next night: "
        f"{payload.get('armed_remaining', 0)} job(s) armed for the next night.",
        "",
        "## Jobs",
        "",
        "| # | Job | Title | Status | Diagnosis | Run | Attempt | Resumes | Duration | Kicks | Cost | Tokens | Max cost | Contract | Report |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in payload.get("jobs") or []:
        title = str(row.get("title") or "").replace("|", "\\|")
        diagnosis = str(row.get("diagnosis") or "-").replace("|", "\\|")
        contract = str(row.get("contract_path") or "-").replace("|", "\\|")
        report_path = str(row.get("report_path") or "-").replace("|", "\\|")
        tokens = "unknown" if row.get("tokens") is None else str(row.get("tokens"))
        lines.append(
            "| {order} | {id} | {title} | {status} | {diagnosis} | {run} | "
            "{attempt} | {resumes} | {duration} | {kicks} | {cost} | "
            "{tokens} | {max_cost} | {contract} | {report} |".format(
                order=row.get("order", ""),
                id=row.get("id", ""),
                title=title,
                status=row.get("status", ""),
                diagnosis=diagnosis,
                run=row.get("run_id") or "-",
                attempt=row.get("attempt", 0),
                resumes=row.get("resume_count", 0),
                duration=row.get("duration") or "-",
                kicks=row.get("kicks", 0),
                cost=_format_cost(row.get("cost_usd")),
                tokens=tokens,
                max_cost=(
                    _format_cost(row.get("effective_max_cost"))
                    if row.get("effective_max_cost") is not None
                    else "-"
                ),
                contract=contract,
                report=report_path,
            )
        )
    lines.extend(["", "## Blockers", ""])
    blockers = payload.get("blockers") or []
    if blockers:
        lines.extend(f"- {item}" for item in blockers)
    else:
        lines.append("- None.")
    lines.extend(["", "## Spec freeze", ""])
    if payload.get("spec_changed"):
        lines.append(
            "- WARNING: `.waker/queue.yaml` changed after arm. The daemon kept "
            "using `.waker/queue/manifest.yaml`; stop -> prepare -> arm to apply."
        )
    else:
        lines.append("- Manifest snapshot matches the armed queue spec.")
    lines.extend(["", "## Next actions", ""])
    actions = payload.get("next_actions") or []
    if actions:
        lines.extend(f"- {item}" for item in actions)
    else:
        lines.append("- None.")
    lines.append("")
    return "\n".join(lines)


def write_queue_report(
    repo: str | Path,
    state: QueueState | None = None,
) -> dict[str, Any]:
    payload = collect_queue_report(repo)
    paths = queue_paths(repo)
    try:
        _write_text_atomic(paths.report_file, render_queue_report_md(payload))
    except OSError:
        pass
    return payload


def _queue_marker_state(paths: QueuePaths) -> str | None:
    if paths.stop_request_file.exists():
        return "stop"
    if paths.pause_request_file.exists():
        return "pause"
    return None


def _queue_consume_marker(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def stop_queue_active_run(
    repo: str | Path,
    run_id: str,
) -> tuple[bool, bool]:
    """Stop one Waker run; returns (stopped, used_run_lock_fallback)."""

    root = queue_paths(repo).repo
    record_path = root / ".waker" / "daemon" / f"{run_id}.json"
    run_paths = RunPaths(root, run_id)
    lock_pid = run_lock_pid(run_paths)
    fallback = (
        not record_path.exists()
        and bool(lock_pid and winproc.pid_alive(lock_pid))
    )
    from .daemon import stop_run

    stopped = stop_run(root, run_id)
    if not stopped and lock_pid and winproc.pid_alive(lock_pid):
        kill_tree(lock_pid)
        stopped = True
        fallback = True
    if fallback:
        try:
            append_event(
                root,
                {
                    "ts": utcnow(),
                    "event": "queue.stop_fallback_lock",
                    "run_id": run_id,
                    "pid": lock_pid,
                },
            )
        except OSError:
            pass
    return stopped, fallback


def request_queue_pause(repo: str | Path) -> tuple[str, QueueState]:
    paths = queue_paths(repo)
    state = load_queue_state(paths.repo)
    if state is None:
        raise ValueError("queue state is missing")
    lock = read_queue_lock(paths.repo)
    lock_alive = bool(lock and winproc.pid_alive(lock.pid))
    if lock_alive:
        paths.root.mkdir(parents=True, exist_ok=True)
        paths.pause_request_file.write_text(utcnow(), encoding="utf-8")
        try:
            append_event(
                paths.repo,
                {
                    "ts": utcnow(),
                    "event": "queue.pause_requested",
                    "queue_id": state.queue_id,
                },
            )
        except OSError:
            pass
        write_queue_report(paths.repo, state)
        return "requested", state
    state.status = "paused"
    state.pause_reason = "manual"
    state.current_job_id = None
    state.current_run_id = None
    state.pid = None
    state.ended_at = utcnow()
    state.updated_at = utcnow()
    save_queue_state(paths.repo, state)
    try:
        append_event(
            paths.repo,
            {
                "ts": utcnow(),
                "event": "queue.paused",
                "queue_id": state.queue_id,
                "reason": "manual",
            },
        )
    except OSError:
        pass
    write_queue_report(paths.repo, state)
    return "paused", state


def request_queue_stop(
    repo: str | Path,
    *,
    now: bool = False,
    timeout: float = 3.0,
) -> QueueState:
    paths = queue_paths(repo)
    state = load_queue_state(paths.repo)
    if state is None:
        raise ValueError("queue state is missing")
    paths.root.mkdir(parents=True, exist_ok=True)
    paths.stop_request_file.write_text(utcnow(), encoding="utf-8")
    lock = read_queue_lock(paths.repo)
    lock_alive = bool(lock and winproc.pid_alive(lock.pid))
    run_id = state.current_run_id
    if run_id:
        stop_queue_active_run(paths.repo, run_id)
        job_id = state.current_job_id
        if job_id and job_id in state.jobs:
            job_state = state.jobs[job_id]
            job_state.status = "cancelled"
            job_state.ended_at = utcnow()
            job_state.diagnosis = "ABORTED"
            job_state.error = "stopped by operator"
        try:
            append_event(
                paths.repo,
                {
                    "ts": utcnow(),
                    "event": "job.cancelled",
                    "job_id": state.current_job_id,
                    "run_id": run_id,
                },
            )
        except OSError:
            pass
    state.status = "stopped"
    state.pause_reason = None
    state.current_job_id = None
    state.current_run_id = None
    state.ended_at = utcnow()
    state.updated_at = utcnow()

    if now and lock_alive and lock is not None:
        deadline = time.monotonic() + max(0.0, float(timeout))
        while time.monotonic() < deadline:
            current = read_queue_lock(paths.repo)
            if current is None or not winproc.pid_alive(current.pid):
                break
            time.sleep(0.05)
        current = read_queue_lock(paths.repo)
        if current is not None and winproc.pid_alive(current.pid):
            kill_tree(current.pid)
        if current is not None:
            release_queue_lock(paths.repo, current.token)
        state.pid = None
        _queue_consume_marker(paths.stop_request_file)
    elif not lock_alive:
        if lock is not None:
            release_queue_lock(paths.repo, lock.token)
        state.pid = None
        _queue_consume_marker(paths.stop_request_file)

    save_queue_state(paths.repo, state)
    try:
        append_event(
            paths.repo,
            {
                "ts": utcnow(),
                "event": "queue.stopped",
                "queue_id": state.queue_id,
            },
        )
    except OSError:
        pass
    write_queue_report(paths.repo, state)
    return state


# ---------------------------------------------------------------------------
# Sequential queue daemon (M3a-2/M3a-3)
# ---------------------------------------------------------------------------


def spawn_queue_run(
    repo: str | Path,
    run_args: list[str],
    run_id: str,
    *,
    env_extra: Mapping[str, str] | None = None,
) -> Mapping[str, Any]:
    """Default job spawn hook; tests may monkeypatch this function."""

    from . import daemon

    return daemon.start_detached(
        repo,
        run_args,
        run_id,
        env_extra=env_extra,
    )


_ORIGINAL_SPAWN_QUEUE_RUN = spawn_queue_run


def _read_run_snapshot(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(raw, Mapping):
        return None
    return dict(raw)


def _extract_run_tokens(paths: RunPaths, raw: Mapping[str, Any]) -> int | None:
    total = 0
    found = False
    root = paths.root
    if root.exists():
        for result_file in root.glob("kick-*/result.json"):
            try:
                data = json.loads(result_file.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(data, Mapping):
                continue
            tokens = data.get("tokens")
            if isinstance(tokens, int) and not isinstance(tokens, bool):
                total += tokens
                found = True
    raw_tokens = raw.get("tokens")
    if not found and isinstance(raw_tokens, int) and not isinstance(
        raw_tokens, bool
    ):
        return raw_tokens
    return total if found else None


def _queue_map_terminal(raw: Mapping[str, Any]) -> str:
    status = str(raw.get("status") or "").strip().upper()
    diagnosis = str(raw.get("diagnosis") or "").strip().upper()
    if status in {"ABORTED", "CANCELLED"} or diagnosis in {
        "ABORTED",
        "CANCELLED",
    }:
        return "cancelled"
    if diagnosis == "DONE" or (status == "DONE" and not diagnosis):
        return "done"
    if diagnosis == "TIMEOUT" or status == "TIMEOUT":
        return "timeout"
    return "failed"


def _queue_should_continue(
    override: bool | None,
    job: QueueJobSpec,
    settings: QueueSettings,
) -> bool:
    if override is True:
        return True
    if job.on_failure == "continue":
        return True
    if job.on_failure_explicit and job.on_failure == "stop":
        return False
    return not settings.stop_on_failure


def _queue_mark_disabled(spec: QueueSpec, state: QueueState) -> bool:
    changed = False
    for index, job in enumerate(spec.jobs, 1):
        if job.enabled:
            continue
        job_state = state.jobs.get(job.id)
        if job_state is None:
            state.jobs[job.id] = QueueJobState(
                status="skipped",
                title=job.title,
                order=index,
                depends_on=list(job.depends_on),
            )
            changed = True
        elif job_state.status != "skipped":
            job_state.status = "skipped"
            changed = True
    return changed


def _queue_block_dependents(
    repo: Path,
    spec: QueueSpec,
    state: QueueState,
) -> bool:
    blocked_statuses = {
        "failed",
        "timeout",
        "cancelled",
        "interrupted",
        "blocked",
        "skipped",
        "needs_input",
    }
    changed = False
    while True:
        added = False
        for job in spec.jobs:
            job_state = state.jobs.get(job.id)
            if job_state is None or job_state.status != "armed":
                continue
            for dep in job.depends_on:
                dep_state = state.jobs.get(dep)
                dep_status = dep_state.status if dep_state else "draft"
                if dep_status in blocked_statuses:
                    job_state.status = "blocked"
                    job_state.error = f"dependency {dep} is {dep_status}"
                    try:
                        append_event(
                            repo,
                            {
                                "ts": utcnow(),
                                "event": "job.blocked",
                                "job_id": job.id,
                                "dependency": dep,
                                "dependency_status": dep_status,
                            },
                        )
                    except OSError:
                        pass
                    changed = True
                    added = True
                    break
        if not added:
            break
    return changed


def _queue_build_run_args(
    repo: Path,
    job: QueueJobSpec,
    settings: QueueSettings,
    paths: QueuePaths,
    *,
    effective_max_cost: float | None = None,
    profile_override: str | None = None,
) -> list[str]:
    args = [
        "--repo",
        str(repo),
        "--tasks",
        str(paths.job_contract_file(job.id)),
    ]
    adapter = job.adapter or settings.adapter
    if adapter:
        args.extend(["--adapter", adapter])
    agent_command = job.agent_command or settings.agent_command
    if agent_command:
        args.extend(["--agent", agent_command])
    model = job.model or settings.model
    if model:
        args.extend(["--model", model])
    test = job.test or settings.test
    if test:
        args.extend(["--test", test])
    profile = job.profile or profile_override or settings.default_profile
    if profile:
        args.extend(["--profile", profile])
    if job.max_kicks is not None:
        args.extend(["--max-kicks", str(job.max_kicks)])
    if effective_max_cost is not None and effective_max_cost > 0:
        args.extend(["--max-cost", str(effective_max_cost)])
    return args


def _queue_after_failure(
    repo: Path,
    spec: QueueSpec,
    state: QueueState,
    job: QueueJobSpec,
    settings: QueueSettings,
    override: bool | None,
    status: str,
) -> str:
    state.current_job_id = None
    state.current_run_id = None
    state.updated_at = utcnow()
    if _queue_should_continue(override, job, settings):
        _queue_block_dependents(repo, spec, state)
        save_queue_state(repo, state)
        write_queue_report(repo, state)
        return "continue"
    state.status = "failed"
    state.pause_reason = None
    save_queue_state(repo, state)
    try:
        append_event(
            repo,
            {
                "ts": utcnow(),
                "event": "queue.failure_stop",
                "job_id": job.id,
                "status": status,
            },
        )
    except OSError:
        pass
    write_queue_report(repo, state)
    return "stop"


def _queue_handle_stop_marker(
    repo: Path,
    paths: QueuePaths,
    state: QueueState,
    *,
    job_id: str | None = None,
    run_id: str | None = None,
) -> None:
    if run_id:
        stop_queue_active_run(repo, run_id)
        _queue_release_owned_repo_lock(repo, state, run_id=run_id)
    if job_id and job_id in state.jobs:
        job_state = state.jobs[job_id]
        job_state.status = "cancelled"
        job_state.ended_at = utcnow()
        job_state.diagnosis = "ABORTED"
        job_state.error = "stopped by operator"
    state.status = "stopped"
    state.pause_reason = None
    state.current_job_id = None
    state.current_run_id = None
    state.updated_at = utcnow()
    _queue_consume_marker(paths.stop_request_file)
    save_queue_state(repo, state)
    try:
        if job_id:
            append_event(
                repo,
                {
                    "ts": utcnow(),
                    "event": "job.cancelled",
                    "job_id": job_id,
                    "run_id": run_id,
                    "reason": "operator_stop",
                },
            )
        append_event(
            repo,
            {
                "ts": utcnow(),
                "event": "queue.stopped",
                "queue_id": state.queue_id,
            },
        )
    except OSError:
        pass
    write_queue_report(repo, state)


def _queue_execute_job(
    repo: Path,
    paths: QueuePaths,
    job: QueueJobSpec,
    settings: QueueSettings,
    spec: QueueSpec,
    state: QueueState,
    spawn_fn: Callable[..., Mapping[str, Any]],
    sleeper: Callable[[float], None],
    poll_interval: float | None,
    continue_override: bool | None,
    *,
    effective_max_cost: float | None = None,
    profile_override: str | None = None,
    resume_spawn_fn: Callable[..., Mapping[str, Any]] | None = None,
) -> str:
    job_state = state.jobs.get(job.id)
    if job_state is None:
        job_state = QueueJobState(
            status="armed",
            title=job.title,
            order=len(state.jobs) + 1,
            depends_on=list(job.depends_on),
        )
        state.jobs[job.id] = job_state

    contract_file = paths.job_contract_file(job.id)
    if not contract_file.exists():
        job_state.status = "needs_input"
        job_state.error = "missing frozen contract; run queue prepare again"
        job_state.lint_errors = [job_state.error]
        save_queue_state(repo, state)
        try:
            append_event(
                repo,
                {
                    "ts": utcnow(),
                    "event": "job.needs_input",
                    "job_id": job.id,
                    "message": job_state.error,
                },
            )
        except OSError:
            pass
        return _queue_after_failure(
            repo, spec, state, job, settings, continue_override, "needs_input"
        )
    try:
        actual_hash = contract_hash(contract_file)
    except OSError as exc:
        actual_hash = ""
        job_state.status = "needs_input"
        job_state.error = f"cannot hash contract: {exc}"
        save_queue_state(repo, state)
        return _queue_after_failure(
            repo, spec, state, job, settings, continue_override, "needs_input"
        )
    if job_state.contract_hash and actual_hash != job_state.contract_hash:
        job_state.status = "needs_input"
        job_state.error = "contract hash mismatch; run queue prepare again"
        job_state.lint_errors = [job_state.error]
        save_queue_state(repo, state)
        return _queue_after_failure(
            repo, spec, state, job, settings, continue_override, "needs_input"
        )

    run_id = state.current_run_id or new_run_id()
    try:
        repo_token, _lock_record = acquire_repo_lock(
            repo,
            kind="queue",
            owner_id=state.queue_id,
            run_id=run_id,
            queue_id=state.queue_id,
        )
    except RepoLockBusy as exc:
        state.status = "paused"
        state.pause_reason = "external_run"
        state.current_job_id = None
        state.current_run_id = None
        state.updated_at = utcnow()
        save_queue_state(repo, state)
        try:
            append_event(
                repo,
                {
                    "ts": utcnow(),
                    "event": "queue.paused",
                    "reason": "external_run",
                    "message": str(exc),
                },
            )
        except OSError:
            pass
        write_queue_report(repo, state)
        return "external"

    run_args = _queue_build_run_args(
        repo,
        job,
        settings,
        paths,
        effective_max_cost=effective_max_cost,
        profile_override=profile_override,
    )
    job_state.status = "running"
    job_state.run_id = run_id
    job_state.run_dir = f".waker/runs/{run_id}"
    job_state.report_path = f".waker/runs/{run_id}/report.md"
    job_state.started_at = utcnow()
    job_state.ended_at = None
    job_state.diagnosis = None
    job_state.exit_code = None
    job_state.error = None
    job_state.lint_errors = []
    job_state.effective_max_cost = effective_max_cost
    job_state.attempt += 1
    job_state.cost_usd = 0.0
    job_state.kicks = 0
    job_state.tokens = None
    state.status = "running"
    state.pause_reason = None
    state.current_job_id = job.id
    state.current_run_id = run_id
    state.pid = os.getpid()
    state.updated_at = utcnow()
    save_queue_state(repo, state)
    try:
        append_event(
            repo,
            {
                "ts": utcnow(),
                "event": "job.started",
                "job_id": job.id,
                "run_id": run_id,
                "attempt": job_state.attempt,
                "effective_max_cost": effective_max_cost,
            },
        )
    except OSError:
        pass

    try:
        record = spawn_fn(
            repo,
            run_args,
            run_id,
            env_extra=repo_lock_env(repo_token),
        )
        pid = 0
        if isinstance(record, Mapping):
            try:
                pid = int(record.get("pid") or 0)
            except (TypeError, ValueError):
                pid = 0
    except Exception as exc:
        release_repo_lock(repo, repo_token)
        job_state.status = "failed"
        job_state.diagnosis = "SPAWN_FAILED"
        job_state.error = f"spawn failed: {exc}"
        job_state.ended_at = utcnow()
        state.current_job_id = None
        state.current_run_id = None
        state.updated_at = utcnow()
        try:
            append_event(
                repo,
                {
                    "ts": utcnow(),
                    "event": "job.failed",
                    "job_id": job.id,
                    "status": "failed",
                    "diagnosis": "SPAWN_FAILED",
                    "message": str(exc),
                },
            )
        except OSError:
            pass
        return _queue_after_failure(
            repo, spec, state, job, settings, continue_override, "failed"
        )

    run_paths = RunPaths(repo, run_id)
    interval = (
        poll_interval
        if poll_interval is not None
        else settings.poll_interval_sec
    )
    terminal: dict[str, Any] | None = None
    pending_pause = False
    while True:
        # Stop takes effect immediately, even mid-run.
        if paths.stop_request_file.exists():
            release_repo_lock(repo, repo_token)
            _queue_handle_stop_marker(
                repo, paths, state, job_id=job.id, run_id=run_id
            )
            return "stopped"
        if paths.pause_request_file.exists() and not pending_pause:
            pending_pause = True
            try:
                append_event(
                    repo,
                    {
                        "ts": utcnow(),
                        "event": "queue.pause_requested",
                        "queue_id": state.queue_id,
                        "job_id": job.id,
                    },
                )
            except OSError:
                pass
        raw = _read_run_snapshot(run_paths.state)
        if (
            raw is not None
            and raw.get("ended_ts") is not None
            and raw.get("diagnosis") not in (None, "")
        ):
            terminal = raw
            break
        if pid and not winproc.pid_alive(pid):
            raw = _read_run_snapshot(run_paths.state)
            if (
                raw is not None
                and raw.get("ended_ts") is not None
                and raw.get("diagnosis") not in (None, "")
            ):
                terminal = raw
            break
        sleeper(interval)

    if terminal is None:
        release_repo_lock(repo, repo_token)
        resume_fn = resume_spawn_fn or spawn_queue_resume

        def _resume_with_configured_spawn(
            rid: str, env_extra: Mapping[str, str]
        ) -> Mapping[str, Any]:
            return resume_fn(repo, rid, env_extra=env_extra)

        return _queue_auto_resume_loop(
            repo,
            paths,
            spec,
            state,
            job.id,
            job,
            job_state,
            run_id,
            run_paths,
            continue_override=continue_override,
            sleeper=sleeper,
            interval=interval,
            start_resume=_resume_with_configured_spawn,
            profile_override=profile_override,
        )

    release_repo_lock(repo, repo_token)
    mapped = _queue_map_terminal(terminal)
    diagnosis = str(terminal.get("diagnosis") or "")
    try:
        cost = float(terminal.get("cost_usd") or 0.0)
    except (TypeError, ValueError):
        cost = 0.0
    try:
        kicks = int(terminal.get("kicks") or 0)
    except (TypeError, ValueError):
        kicks = 0
    tokens = _extract_run_tokens(run_paths, terminal)
    phase_statuses = terminal.get("phase_statuses")
    if not isinstance(phase_statuses, Mapping):
        phase_statuses = {}
    exit_code_raw = terminal.get("exit_code")
    exit_code = (
        exit_code_raw
        if isinstance(exit_code_raw, int) and not isinstance(exit_code_raw, bool)
        else None
    )

    job_state.status = mapped
    job_state.ended_at = utcnow()
    job_state.diagnosis = diagnosis
    job_state.cost_usd = cost
    job_state.kicks = kicks
    job_state.tokens = tokens
    job_state.exit_code = exit_code
    job_state.error = None
    state.total_cost_usd = round(state.total_cost_usd + cost, 6)
    if tokens is not None:
        state.tokens = (state.tokens or 0) + tokens
    state.current_job_id = None
    state.current_run_id = None
    state.updated_at = utcnow()

    event_name = {
        "done": "job.finished",
        "failed": "job.failed",
        "timeout": "job.timeout",
        "cancelled": "job.cancelled",
    }.get(mapped, "job.finished")
    try:
        append_event(
            repo,
            {
                "ts": utcnow(),
                "event": event_name,
                "job_id": job.id,
                "run_id": run_id,
                "status": mapped,
                "diagnosis": diagnosis,
                "cost_usd": cost,
                "kicks": kicks,
                "tokens": tokens,
                "phase_statuses": dict(phase_statuses),
            },
        )
    except OSError:
        pass

    if mapped == "done":
        if pending_pause:
            _queue_consume_marker(paths.pause_request_file)
            state.status = "paused"
            state.pause_reason = "manual"
            state.updated_at = utcnow()
            save_queue_state(repo, state)
            try:
                append_event(
                    repo,
                    {
                        "ts": utcnow(),
                        "event": "queue.paused",
                        "queue_id": state.queue_id,
                        "reason": "manual",
                    },
                )
            except OSError:
                pass
            write_queue_report(repo, state)
            return "paused"
        save_queue_state(repo, state)
        write_queue_report(repo, state)
        return "done"

    outcome = _queue_after_failure(
        repo, spec, state, job, settings, continue_override, mapped
    )
    if pending_pause:
        _queue_consume_marker(paths.pause_request_file)
        state.status = "paused"
        state.pause_reason = "manual"
        state.current_job_id = None
        state.current_run_id = None
        state.updated_at = utcnow()
        save_queue_state(repo, state)
        try:
            append_event(
                repo,
                {
                    "ts": utcnow(),
                    "event": "queue.paused",
                    "queue_id": state.queue_id,
                    "reason": "manual",
                },
            )
        except OSError:
            pass
        write_queue_report(repo, state)
        return "paused"
    return outcome


def _queue_pause_state(
    repo: Path,
    state: QueueState,
    reason: str,
    *,
    event: str = "queue.paused",
    **fields: Any,
) -> None:
    state.status = "paused"
    state.pause_reason = reason
    state.current_job_id = None
    state.current_run_id = None
    state.updated_at = utcnow()
    save_queue_state(repo, state)
    try:
        append_event(
            repo,
            {
                "ts": utcnow(),
                "event": event,
                "queue_id": state.queue_id,
                "reason": reason,
                **fields,
            },
        )
    except OSError:
        pass
    write_queue_report(repo, state)


def spawn_queue_resume(
    repo: str | Path,
    run_id: str,
    *,
    env_extra: Mapping[str, str] | None = None,
) -> Mapping[str, Any]:
    """Spawn detached ``waker run --resume <run_id>`` for auto-resume."""

    import inspect

    run_args = ["--repo", str(repo), "--resume", run_id]
    accepts_env = True
    try:
        params = inspect.signature(daemon.start_detached).parameters.values()
        accepts_env = any(
            param.name == "env_extra"
            or param.kind is inspect.Parameter.VAR_KEYWORD
            for param in params
        )
    except (TypeError, ValueError):
        accepts_env = True
    if accepts_env and env_extra is not None:
        return daemon.start_detached(
            repo,
            run_args,
            run_id,
            env_extra=env_extra,
        )
    return daemon.start_detached(repo, run_args, run_id)


def _queue_release_owned_repo_lock(
    repo: Path,
    state: QueueState,
    *,
    run_id: str | None = None,
    token: str | None = None,
) -> bool:
    info = repo_lock_info(repo)
    if info is None:
        return False
    if token:
        if info.get("token") != token:
            return False
        return release_repo_lock(repo, token)
    if info.get("kind") != "queue":
        return False
    if info.get("queue_id") != state.queue_id:
        return False
    if run_id is not None and info.get("run_id") != run_id:
        return False
    info_token = info.get("token")
    if not isinstance(info_token, str) or not info_token:
        return False
    return release_repo_lock(repo, info_token)


def _queue_clean_stale_run_lock(run_paths: RunPaths) -> bool:
    lock = run_paths.root / "run.lock"
    if not lock.exists():
        return False
    pid = run_lock_pid(run_paths)
    if pid and winproc.pid_alive(pid):
        return False
    try:
        lock.unlink()
        return True
    except OSError:
        return False


def _queue_run_record_pid(repo: Path, run_id: str) -> int:
    record = _read_run_snapshot(
        Path(repo) / ".waker" / "daemon" / f"{run_id}.json"
    )
    if not isinstance(record, Mapping):
        return 0
    try:
        return int(record.get("pid") or 0)
    except (TypeError, ValueError):
        return 0


def _queue_live_child_pid(repo: Path, run_id: str) -> int:
    run_paths = RunPaths(repo, run_id)
    lock_pid = run_lock_pid(run_paths)
    if lock_pid and winproc.pid_alive(lock_pid):
        return lock_pid
    record_pid = _queue_run_record_pid(repo, run_id)
    if record_pid and winproc.pid_alive(record_pid):
        return record_pid
    return 0


def _queue_terminal_snapshot(raw: Mapping[str, Any] | None) -> bool:
    return bool(
        isinstance(raw, Mapping)
        and raw.get("ended_ts") is not None
        and raw.get("diagnosis") not in (None, "")
    )


def _queue_resume_policy(
    repo: Path, settings: QueueSettings
) -> tuple[bool, int]:
    rules = load_night_rules(repo)
    auto_enabled = (
        rules.auto_resume_interrupted
        if rules.auto_resume_interrupted_explicit
        else settings.auto_resume_interrupted
    )
    max_resumes = (
        rules.max_auto_resumes
        if rules.max_auto_resumes_explicit
        else settings.max_auto_resumes
    )
    return bool(auto_enabled), max(0, int(max_resumes))


def _queue_verify_contract_snapshot(
    paths: QueuePaths,
    job_id: str,
    job_state: QueueJobState,
) -> str | None:
    contract_file = paths.job_contract_file(job_id)
    if not contract_file.exists():
        return "missing frozen contract; run queue prepare again"
    try:
        actual_hash = contract_hash(contract_file)
    except OSError as exc:
        return f"cannot hash contract: {exc}"
    if not job_state.contract_hash or actual_hash != job_state.contract_hash:
        return "contract hash mismatch; run queue prepare again"
    return None


def _queue_apply_terminal_to_job(
    repo: Path,
    state: QueueState,
    job_id: str,
    job_state: QueueJobState,
    run_id: str,
    run_paths: RunPaths,
    terminal: Mapping[str, Any],
) -> str:
    mapped = _queue_map_terminal(terminal)
    diagnosis = str(terminal.get("diagnosis") or "")
    try:
        cost = float(terminal.get("cost_usd") or 0.0)
    except (TypeError, ValueError):
        cost = 0.0
    try:
        kicks = int(terminal.get("kicks") or 0)
    except (TypeError, ValueError):
        kicks = 0
    tokens = _extract_run_tokens(run_paths, terminal)
    phase_statuses = terminal.get("phase_statuses")
    if not isinstance(phase_statuses, Mapping):
        phase_statuses = {}
    exit_code_raw = terminal.get("exit_code")
    exit_code = (
        exit_code_raw
        if isinstance(exit_code_raw, int) and not isinstance(exit_code_raw, bool)
        else None
    )
    job_state.status = mapped
    job_state.ended_at = utcnow()
    job_state.diagnosis = diagnosis
    job_state.cost_usd = cost
    job_state.kicks = kicks
    job_state.tokens = tokens
    job_state.exit_code = exit_code
    job_state.error = None
    state.total_cost_usd = round(state.total_cost_usd + cost, 6)
    if tokens is not None:
        state.tokens = (state.tokens or 0) + tokens
    state.current_job_id = None
    state.current_run_id = None
    state.updated_at = utcnow()
    event_name = {
        "done": "job.finished",
        "failed": "job.failed",
        "timeout": "job.timeout",
        "cancelled": "job.cancelled",
    }.get(mapped, "job.finished")
    try:
        append_event(
            repo,
            {
                "ts": utcnow(),
                "event": event_name,
                "job_id": job_id,
                "run_id": run_id,
                "status": mapped,
                "diagnosis": diagnosis,
                "cost_usd": cost,
                "kicks": kicks,
                "tokens": tokens,
                "phase_statuses": dict(phase_statuses),
            },
        )
    except OSError:
        pass
    save_queue_state(repo, state)
    return mapped


def _queue_finish_reconciled_job(
    repo: Path,
    paths: QueuePaths,
    spec: QueueSpec,
    state: QueueState,
    job_id: str,
    job_spec: QueueJobSpec | None,
    mapped: str,
    pending_pause: bool,
    continue_override: bool | None,
) -> str:
    if mapped == "done":
        if pending_pause:
            _queue_consume_marker(paths.pause_request_file)
            state.status = "paused"
            state.pause_reason = "manual"
            state.updated_at = utcnow()
            save_queue_state(repo, state)
            try:
                append_event(
                    repo,
                    {
                        "ts": utcnow(),
                        "event": "queue.paused",
                        "queue_id": state.queue_id,
                        "reason": "manual",
                    },
                )
            except OSError:
                pass
            write_queue_report(repo, state)
            return "paused"
        state.updated_at = utcnow()
        save_queue_state(repo, state)
        write_queue_report(repo, state)
        return "done"
    if job_spec is None:
        job_spec = QueueJobSpec(id=job_id)
    outcome = _queue_after_failure(
        repo,
        spec,
        state,
        job_spec,
        spec.settings,
        continue_override,
        mapped,
    )
    if pending_pause:
        _queue_consume_marker(paths.pause_request_file)
        state.status = "paused"
        state.pause_reason = "manual"
        state.current_job_id = None
        state.current_run_id = None
        state.updated_at = utcnow()
        save_queue_state(repo, state)
        try:
            append_event(
                repo,
                {
                    "ts": utcnow(),
                    "event": "queue.paused",
                    "queue_id": state.queue_id,
                    "reason": "manual",
                },
            )
        except OSError:
            pass
        write_queue_report(repo, state)
        return "paused"
    return outcome


def _queue_monitor_existing_run(
    repo: Path,
    paths: QueuePaths,
    state: QueueState,
    job_id: str,
    run_id: str,
    pid: int,
    interval: float,
    sleeper: Callable[[float], None],
    run_paths: RunPaths,
) -> tuple[str, dict[str, Any] | None, bool]:
    pending_pause = False
    while True:
        if paths.stop_request_file.exists():
            _queue_handle_stop_marker(
                repo, paths, state, job_id=job_id, run_id=run_id
            )
            return "stopped", None, pending_pause
        if paths.pause_request_file.exists() and not pending_pause:
            pending_pause = True
            try:
                append_event(
                    repo,
                    {
                        "ts": utcnow(),
                        "event": "queue.pause_requested",
                        "queue_id": state.queue_id,
                        "job_id": job_id,
                    },
                )
            except OSError:
                pass
        raw = _read_run_snapshot(run_paths.state)
        if _queue_terminal_snapshot(raw):
            return "terminal", raw, pending_pause
        if pid and not winproc.pid_alive(pid):
            raw = _read_run_snapshot(run_paths.state)
            if _queue_terminal_snapshot(raw):
                return "terminal", raw, pending_pause
            return "dead", raw, pending_pause
        sleeper(interval)


def _queue_pause_interrupted(
    repo: Path,
    state: QueueState,
    job_state: QueueJobState,
    message: str,
) -> None:
    job_state.status = "interrupted"
    job_state.ended_at = job_state.ended_at or utcnow()
    job_state.error = message
    state.status = "paused"
    state.pause_reason = "interrupted"
    state.current_job_id = None
    state.current_run_id = None
    state.pid = None
    state.updated_at = utcnow()
    save_queue_state(repo, state)
    try:
        append_event(
            repo,
            {
                "ts": utcnow(),
                "event": "queue.paused",
                "queue_id": state.queue_id,
                "reason": "interrupted",
                "message": message,
            },
        )
    except OSError:
        pass
    write_queue_report(repo, state)


def _queue_mark_interrupted_no_resume(
    repo: Path,
    state: QueueState,
    job_id: str,
    job_state: QueueJobState,
    message: str,
) -> None:
    job_state.status = "interrupted"
    job_state.ended_at = utcnow()
    job_state.diagnosis = None
    job_state.error = message
    state.status = "paused"
    state.pause_reason = "interrupted"
    state.current_job_id = None
    state.current_run_id = None
    state.pid = None
    state.updated_at = utcnow()
    save_queue_state(repo, state)
    try:
        append_event(
            repo,
            {
                "ts": utcnow(),
                "event": "job.interrupted",
                "job_id": job_id,
                "message": message,
            },
        )
        append_event(
            repo,
            {
                "ts": utcnow(),
                "event": "queue.paused",
                "queue_id": state.queue_id,
                "reason": "interrupted",
                "message": message,
            },
        )
    except OSError:
        pass
    write_queue_report(repo, state)


def _queue_mark_needs_input(
    repo: Path,
    paths: QueuePaths,
    state: QueueState,
    job_id: str,
    job_state: QueueJobState,
    message: str,
) -> None:
    job_state.status = "needs_input"
    job_state.ended_at = utcnow()
    job_state.error = message
    job_state.lint_errors = [message]
    state.status = "paused"
    state.pause_reason = "needs_input"
    state.current_job_id = None
    state.current_run_id = None
    state.pid = None
    state.updated_at = utcnow()
    save_queue_state(repo, state)
    try:
        append_event(
            repo,
            {
                "ts": utcnow(),
                "event": "job.needs_input",
                "job_id": job_id,
                "message": message,
            },
        )
        append_event(
            repo,
            {
                "ts": utcnow(),
                "event": "queue.paused",
                "queue_id": state.queue_id,
                "reason": "needs_input",
                "job_id": job_id,
                "message": message,
            },
        )
    except OSError:
        pass
    write_queue_report(repo, state)


def _queue_auto_resume_loop(
    repo: Path,
    paths: QueuePaths,
    spec: QueueSpec,
    state: QueueState,
    job_id: str,
    job_spec: QueueJobSpec | None,
    job_state: QueueJobState,
    run_id: str,
    run_paths: RunPaths,
    *,
    continue_override: bool | None,
    sleeper: Callable[[float], None],
    interval: float,
    start_resume: Callable[[str, Mapping[str, str]], Mapping[str, Any]],
    profile_override: str | None = None,
) -> str:
    auto_enabled, max_resumes = _queue_resume_policy(repo, spec.settings)
    while True:
        raw = _read_run_snapshot(run_paths.state)
        if _queue_terminal_snapshot(raw):
            assert raw is not None
            mapped = _queue_apply_terminal_to_job(
                repo, state, job_id, job_state, run_id, run_paths, raw
            )
            _queue_release_owned_repo_lock(repo, state, run_id=run_id)
            return _queue_finish_reconciled_job(
                repo,
                paths,
                spec,
                state,
                job_id,
                job_spec,
                mapped,
                False,
                continue_override,
            )
        if raw is None:
            _queue_release_owned_repo_lock(repo, state, run_id=run_id)
            _queue_mark_interrupted_no_resume(
                repo,
                state,
                job_id,
                job_state,
                "run state missing; cannot auto-resume",
            )
            return "interrupted"
        contract_error = _queue_verify_contract_snapshot(
            paths, job_id, job_state
        )
        if contract_error:
            _queue_release_owned_repo_lock(repo, state, run_id=run_id)
            _queue_mark_needs_input(
                repo, paths, state, job_id, job_state, contract_error
            )
            return "paused"
        job_state.status = "interrupted"
        job_state.ended_at = utcnow()
        job_state.diagnosis = None
        job_state.error = None
        state.updated_at = utcnow()
        save_queue_state(repo, state)
        try:
            append_event(
                repo,
                {
                    "ts": utcnow(),
                    "event": "job.interrupted",
                    "job_id": job_id,
                    "run_id": run_id,
                    "resume_count": job_state.resume_count,
                },
            )
        except OSError:
            pass
        write_queue_report(repo, state)
        if not auto_enabled:
            _queue_pause_interrupted(
                repo, state, job_state, "auto-resume is disabled"
            )
            return "interrupted"
        if job_state.resume_count >= max_resumes:
            _queue_pause_interrupted(
                repo,
                state,
                job_state,
                f"auto-resume limit reached ({max_resumes})",
            )
            return "interrupted"
        _queue_clean_stale_run_lock(run_paths)
        try:
            repo_token, _record = acquire_repo_lock(
                repo,
                kind="queue",
                owner_id=state.queue_id,
                run_id=run_id,
                queue_id=state.queue_id,
            )
        except RepoLockBusy as exc:
            job_state.error = f"repo lock busy during auto-resume: {exc}"
            state.status = "paused"
            state.pause_reason = "external_run"
            state.current_job_id = None
            state.current_run_id = None
            state.pid = None
            state.updated_at = utcnow()
            save_queue_state(repo, state)
            try:
                append_event(
                    repo,
                    {
                        "ts": utcnow(),
                        "event": "queue.paused",
                        "queue_id": state.queue_id,
                        "reason": "external_run",
                        "message": str(exc),
                    },
                )
            except OSError:
                pass
            write_queue_report(repo, state)
            return "external"
        except RepoLockError as exc:
            _queue_pause_interrupted(
                repo, state, job_state, f"cannot acquire repo lock: {exc}"
            )
            return "interrupted"
        try:
            record = start_resume(run_id, repo_lock_env(repo_token))
            pid = 0
            if isinstance(record, Mapping):
                try:
                    pid = int(record.get("pid") or 0)
                except (TypeError, ValueError):
                    pid = 0
            if pid:
                try:
                    adopt_repo_lock(repo, repo_token, pid=pid)
                except RepoLockError:
                    pass
        except Exception as exc:
            release_repo_lock(repo, repo_token)
            _queue_pause_interrupted(
                repo,
                state,
                job_state,
                f"auto-resume spawn failed: {exc}",
            )
            return "interrupted"
        job_state.resume_count += 1
        job_state.status = "running"
        job_state.ended_at = None
        job_state.diagnosis = None
        job_state.error = None
        state.status = "running"
        state.pause_reason = None
        state.pid = os.getpid()
        state.current_job_id = job_id
        state.current_run_id = run_id
        state.updated_at = utcnow()
        save_queue_state(repo, state)
        try:
            append_event(
                repo,
                {
                    "ts": utcnow(),
                    "event": "job.auto_resumed",
                    "job_id": job_id,
                    "run_id": run_id,
                    "resume_count": job_state.resume_count,
                    "pid": pid,
                },
            )
        except OSError:
            pass
        write_queue_report(repo, state)

        kind, terminal, pending_pause = _queue_monitor_existing_run(
            repo,
            paths,
            state,
            job_id,
            run_id,
            pid,
            interval,
            sleeper,
            run_paths,
        )
        if kind == "stopped":
            _queue_release_owned_repo_lock(
                repo, state, run_id=run_id, token=repo_token
            )
            return "stopped"
        if kind == "terminal":
            assert terminal is not None
            mapped = _queue_apply_terminal_to_job(
                repo, state, job_id, job_state, run_id, run_paths, terminal
            )
            _queue_release_owned_repo_lock(
                repo, state, run_id=run_id, token=repo_token
            )
            return _queue_finish_reconciled_job(
                repo,
                paths,
                spec,
                state,
                job_id,
                job_spec,
                mapped,
                pending_pause,
                continue_override,
            )
        _queue_release_owned_repo_lock(
            repo, state, run_id=run_id, token=repo_token
        )
        _queue_clean_stale_run_lock(run_paths)


def _queue_reconcile_current_job(
    repo: Path,
    paths: QueuePaths,
    spec: QueueSpec,
    state: QueueState,
    *,
    continue_override: bool | None,
    sleeper: Callable[[float], None],
    poll_interval: float | None,
    resume_spawn_fn: Callable[..., Mapping[str, Any]],
    profile_override: str | None = None,
) -> str:
    job_id = state.current_job_id
    run_id = state.current_run_id
    if not job_id or not run_id:
        state.current_job_id = None
        state.current_run_id = None
        return "continue"
    job_spec = next((job for job in spec.jobs if job.id == job_id), None)
    job_state = state.jobs.get(job_id)
    if job_state is None:
        job_state = QueueJobState(
            status="running",
            title=job_spec.title if job_spec else job_id,
            order=len(state.jobs) + 1,
            depends_on=list(job_spec.depends_on) if job_spec else [],
        )
        state.jobs[job_id] = job_state
    run_paths = RunPaths(repo, run_id)
    interval = (
        poll_interval
        if poll_interval is not None
        else spec.settings.poll_interval_sec
    )

    def start_resume(
        rid: str, env_extra: Mapping[str, str]
    ) -> Mapping[str, Any]:
        return resume_spawn_fn(repo, rid, env_extra=env_extra)

    raw = _read_run_snapshot(run_paths.state)
    if _queue_terminal_snapshot(raw):
        assert raw is not None
        mapped = _queue_apply_terminal_to_job(
            repo, state, job_id, job_state, run_id, run_paths, raw
        )
        _queue_release_owned_repo_lock(repo, state, run_id=run_id)
        return _queue_finish_reconciled_job(
            repo,
            paths,
            spec,
            state,
            job_id,
            job_spec,
            mapped,
            False,
            continue_override,
        )

    pid = _queue_live_child_pid(repo, run_id)
    if pid:
        state.status = "running"
        state.pause_reason = None
        state.pid = os.getpid()
        state.current_job_id = job_id
        state.current_run_id = run_id
        state.updated_at = utcnow()
        save_queue_state(repo, state)
        try:
            append_event(
                repo,
                {
                    "ts": utcnow(),
                    "event": "queue.reconciled_running",
                    "job_id": job_id,
                    "run_id": run_id,
                    "pid": pid,
                },
            )
        except OSError:
            pass
        write_queue_report(repo, state)
        kind, terminal, pending_pause = _queue_monitor_existing_run(
            repo,
            paths,
            state,
            job_id,
            run_id,
            pid,
            interval,
            sleeper,
            run_paths,
        )
        if kind == "stopped":
            _queue_release_owned_repo_lock(repo, state, run_id=run_id)
            return "stopped"
        if kind == "terminal":
            assert terminal is not None
            mapped = _queue_apply_terminal_to_job(
                repo, state, job_id, job_state, run_id, run_paths, terminal
            )
            _queue_release_owned_repo_lock(repo, state, run_id=run_id)
            return _queue_finish_reconciled_job(
                repo,
                paths,
                spec,
                state,
                job_id,
                job_spec,
                mapped,
                pending_pause,
                continue_override,
            )
        _queue_release_owned_repo_lock(repo, state, run_id=run_id)
        _queue_clean_stale_run_lock(run_paths)

    return _queue_auto_resume_loop(
        repo,
        paths,
        spec,
        state,
        job_id,
        job_spec,
        job_state,
        run_id,
        run_paths,
        continue_override=continue_override,
        sleeper=sleeper,
        interval=interval,
        start_resume=start_resume,
        profile_override=profile_override,
    )


def run_queue(
    repo: str | Path,
    *,
    continue_on_failure: bool | None = None,
    poll_interval: float | None = None,
    spawn: Callable[..., Mapping[str, Any]] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    window: str | None = None,
    bypass_window: bool = False,
    profile: str | None = None,
    now_fn: Callable[[], float] | None = None,
    spawn_resume: Callable[..., Mapping[str, Any]] | None = None,
    max_total_cost_usd: float | None = None,
) -> QueueState:
    """Run armed jobs sequentially using the frozen queue manifest/state."""

    if profile is not None:
        if profile not in PROFILE_NAMES:
            raise ValueError(
                f"unknown profile {profile!r}; expected one of "
                f"{', '.join(PROFILE_NAMES)}"
            )
    if max_total_cost_usd is not None:
        if (
            isinstance(max_total_cost_usd, bool)
            or not isinstance(max_total_cost_usd, (int, float))
            or not math.isfinite(float(max_total_cost_usd))
            or float(max_total_cost_usd) < 0
        ):
            raise ValueError(
                "max_total_cost_usd must be a finite number >= 0"
            )
    override_window: str | None = None
    if window is not None:
        start_text, end_text = parse_window(window)
        override_window = f"{start_text}-{end_text}"

    paths = queue_paths(repo)
    repo_path = paths.repo
    state = load_queue_state(repo_path)
    if state is None:
        raise ValueError("queue state is missing")
    clock = now_fn or time.time
    sleeper = sleep_fn or time.sleep
    queue_lock = acquire_queue_lock(repo_path, state.queue_id)
    custom_spawn = (
        spawn is not None
        or spawn_queue_run is not _ORIGINAL_SPAWN_QUEUE_RUN
    )
    spawn_fn = spawn or spawn_queue_run

    def _injected_resume_spawn(
        target_repo: str | Path,
        run_id: str,
        *,
        env_extra: Mapping[str, str] | None = None,
    ) -> Mapping[str, Any]:
        return spawn_fn(
            target_repo,
            ["--repo", str(Path(target_repo).resolve()), "--resume", run_id],
            run_id,
            env_extra=env_extra,
        )

    if spawn_resume is not None:
        resume_spawn_fn: Callable[..., Mapping[str, Any]] = spawn_resume
    elif (
        custom_spawn
        and daemon.start_detached is _ORIGINAL_START_DETACHED
    ):
        resume_spawn_fn = _injected_resume_spawn
    else:
        resume_spawn_fn = spawn_queue_resume
    try:
        def manifest_guard() -> tuple[QueueSpec | None, str | None, str | None]:
            if not paths.manifest_file.exists():
                return (
                    None,
                    "manifest_missing",
                    "queue manifest is missing; run `waker queue arm` first",
                )
            if not state.spec_hash:
                return (
                    None,
                    "manifest_mismatch",
                    "queue state has no spec_hash; re-arm the queue",
                )
            if not verify_spec_hash(paths.manifest_file, state.spec_hash):
                return (
                    None,
                    "manifest_mismatch",
                    "queue manifest spec_hash mismatch; re-arm the queue",
                )
            try:
                loaded = load_queue_spec_file(paths.manifest_file, repo=repo_path)
            except ValueError as exc:
                return None, "manifest_invalid", str(exc)
            return loaded, None, None

        spec, guard_reason, guard_message = manifest_guard()
        if spec is None or guard_reason is not None:
            state.status = "paused"
            state.pause_reason = guard_reason or "manifest_invalid"
            state.pid = None
            state.ended_at = utcnow()
            state.updated_at = utcnow()
            save_queue_state(repo_path, state)
            try:
                append_event(
                    repo_path,
                    {
                        "ts": utcnow(),
                        "event": "queue.manifest_invalid",
                        "queue_id": state.queue_id,
                        "reason": guard_reason,
                        "message": guard_message,
                    },
                )
                append_event(
                    repo_path,
                    {
                        "ts": utcnow(),
                        "event": "queue.paused",
                        "queue_id": state.queue_id,
                        "reason": guard_reason,
                        "message": guard_message,
                    },
                )
            except OSError:
                pass
            write_queue_report(repo_path, state)
            return state

        effective_window = override_window or spec.settings.window
        if effective_window is None and state.window is not None:
            effective_window = window_to_string(state.window)
        if effective_window is not None:
            effective_window = window_to_string(effective_window)
        interval = (
            poll_interval
            if poll_interval is not None
            else spec.settings.poll_interval_sec
        )
        previous_status = state.status
        should_reconcile = (
            previous_status in {"running", "waiting_window"}
            and bool(state.current_job_id)
            and bool(state.current_run_id)
        ) or (
            previous_status in {"paused", "stopped"}
            and state.pause_reason == "interrupted"
            and bool(state.current_job_id)
            and bool(state.current_run_id)
        )
        if should_reconcile:
            reconcile_outcome = _queue_reconcile_current_job(
                repo_path,
                paths,
                spec,
                state,
                continue_override=continue_on_failure,
                sleeper=sleeper,
                poll_interval=poll_interval,
                resume_spawn_fn=resume_spawn_fn,
                profile_override=profile,
            )
            if reconcile_outcome not in {"done", "continue"}:
                state.pid = None
                state.current_job_id = None
                state.current_run_id = None
                state.ended_at = state.ended_at or utcnow()
                state.updated_at = utcnow()
                save_queue_state(repo_path, state)
                write_queue_report(repo_path, state)
                return state

        if previous_status in {"paused", "stopped"} and state.pause_reason == "interrupted":
            if any(
                job_state.status == "interrupted"
                for job_state in state.jobs.values()
            ):
                state.pid = None
                state.updated_at = utcnow()
                save_queue_state(repo_path, state)
                write_queue_report(repo_path, state)
                return state

        state.window = window_to_dict(effective_window)
        state.pid = os.getpid()
        state.status = "running"
        state.pause_reason = None
        if previous_status not in {"running", "waiting_window"} or not state.started_at:
            state.started_at = utcnow()
        state.ended_at = None
        state.updated_at = utcnow()
        _queue_mark_disabled(spec, state)
        save_queue_state(repo_path, state)
        try:
            append_event(
                repo_path,
                {
                    "ts": utcnow(),
                    "event": "queue.run_started",
                    "queue_id": state.queue_id,
                    "pid": os.getpid(),
                    "window": effective_window,
                },
            )
            if previous_status in {"paused", "stopped"}:
                append_event(
                    repo_path,
                    {
                        "ts": utcnow(),
                        "event": "queue.resumed",
                        "queue_id": state.queue_id,
                        "previous_status": previous_status,
                    },
                )
        except OSError:
            pass
        write_queue_report(repo_path, state)

        window_end_ts: float | None = None
        if effective_window is not None and not bypass_window:
            inside, start_ts, end_ts = queue_window_bounds(
                clock(), effective_window
            )
            window_end_ts = end_ts
            if not inside:
                state.status = "waiting_window"
                state.updated_at = utcnow()
                save_queue_state(repo_path, state)
                try:
                    append_event(
                        repo_path,
                        {
                            "ts": utcnow(),
                            "event": "queue.waiting_window",
                            "queue_id": state.queue_id,
                            "window": effective_window,
                            "next_start": datetime.fromtimestamp(
                                start_ts
                            )
                            .astimezone()
                            .isoformat(timespec="seconds"),
                        },
                    )
                except OSError:
                    pass
                write_queue_report(repo_path, state)
                while True:
                    if paths.stop_request_file.exists():
                        _queue_consume_marker(paths.stop_request_file)
                        state.status = "stopped"
                        state.pause_reason = None
                        state.current_job_id = None
                        state.current_run_id = None
                        state.pid = None
                        state.ended_at = utcnow()
                        state.updated_at = utcnow()
                        save_queue_state(repo_path, state)
                        try:
                            append_event(
                                repo_path,
                                {
                                    "ts": utcnow(),
                                    "event": "queue.stopped",
                                    "queue_id": state.queue_id,
                                },
                            )
                        except OSError:
                            pass
                        write_queue_report(repo_path, state)
                        return state
                    if paths.pause_request_file.exists():
                        _queue_consume_marker(paths.pause_request_file)
                        _queue_pause_state(repo_path, state, "manual")
                        state.pid = None
                        state.ended_at = utcnow()
                        state.updated_at = utcnow()
                        save_queue_state(repo_path, state)
                        write_queue_report(repo_path, state)
                        return state
                    now_ts = clock()
                    inside, start_ts, end_ts = queue_window_bounds(
                        now_ts, effective_window
                    )
                    if inside:
                        window_end_ts = end_ts
                        break
                    remaining = max(0.0, start_ts - now_ts)
                    sleep_for = (
                        min(interval, remaining)
                        if remaining > 0
                        else min(interval, 1.0)
                    )
                    if sleep_for <= 0:
                        sleep_for = 0.001
                    sleeper(sleep_for)
                state.status = "running"
                state.updated_at = utcnow()
                save_queue_state(repo_path, state)
                write_queue_report(repo_path, state)

        started_jobs = 0
        spec_warned = False
        while True:
            if paths.stop_request_file.exists():
                _queue_handle_stop_marker(repo_path, paths, state)
                break
            if paths.pause_request_file.exists():
                _queue_consume_marker(paths.pause_request_file)
                _queue_pause_state(repo_path, state, "manual")
                break

            spec, guard_reason, guard_message = manifest_guard()
            if spec is None or guard_reason is not None:
                state.status = "paused"
                state.pause_reason = guard_reason or "manifest_invalid"
                state.pid = None
                state.ended_at = utcnow()
                state.updated_at = utcnow()
                save_queue_state(repo_path, state)
                try:
                    append_event(
                        repo_path,
                        {
                            "ts": utcnow(),
                            "event": "queue.manifest_invalid",
                            "queue_id": state.queue_id,
                            "reason": guard_reason,
                            "message": guard_message,
                        },
                    )
                    append_event(
                        repo_path,
                        {
                            "ts": utcnow(),
                            "event": "queue.paused",
                            "queue_id": state.queue_id,
                            "reason": guard_reason,
                            "message": guard_message,
                        },
                    )
                except OSError:
                    pass
                write_queue_report(repo_path, state)
                break

            if not spec_warned:
                current_hash = current_queue_spec_hash(repo_path)
                if current_hash != state.spec_hash:
                    spec_warned = True
                    try:
                        append_event(
                            repo_path,
                            {
                                "ts": utcnow(),
                                "event": "queue.spec_changed",
                                "queue_id": state.queue_id,
                                "message": (
                                    "queue.yaml changed after arm; frozen "
                                    "manifest snapshot is still in use"
                                ),
                            },
                        )
                    except OSError:
                        pass
                    write_queue_report(repo_path, state)

            if _queue_block_dependents(repo_path, spec, state):
                state.updated_at = utcnow()
                save_queue_state(repo_path, state)

            runnable: QueueJobSpec | None = None
            for job in spec.jobs:
                if not job.enabled:
                    continue
                job_state = state.jobs.get(job.id)
                if job_state is None or job_state.status != "armed":
                    continue
                deps_done = True
                for dep in job.depends_on:
                    dep_state = state.jobs.get(dep)
                    dep_status = dep_state.status if dep_state else "draft"
                    if dep_status != "done":
                        deps_done = False
                        break
                if deps_done:
                    runnable = job
                    break
            if runnable is None:
                break

            if effective_window is not None and not bypass_window:
                now_ts = clock()
                if window_end_ts is None:
                    _inside, _start, window_end_ts = queue_window_bounds(
                        now_ts, effective_window
                    )
                inside_now = queue_window_bounds(now_ts, effective_window)[0]
                if now_ts >= window_end_ts or not inside_now:
                    _queue_pause_state(
                        repo_path,
                        state,
                        "window_ended",
                        event="queue.window_ended",
                        window=effective_window,
                    )
                    break

            cap = (
                float(max_total_cost_usd)
                if max_total_cost_usd is not None
                else spec.settings.max_total_cost_usd
            )
            remaining: float | None = None
            if cap > 0:
                remaining = round(cap - state.total_cost_usd, 6)
                if remaining <= 0:
                    _queue_pause_state(
                        repo_path,
                        state,
                        "budget_exhausted",
                        event="queue.budget_exhausted",
                        total_cost_usd=state.total_cost_usd,
                        max_total_cost_usd=cap,
                    )
                    break

            if (
                spec.settings.max_jobs_per_night > 0
                and started_jobs >= spec.settings.max_jobs_per_night
            ):
                _queue_pause_state(
                    repo_path,
                    state,
                    "max_jobs_reached",
                    event="queue.paused",
                    started_jobs=started_jobs,
                )
                break

            effective_max_cost: float | None
            if cap > 0:
                rem = max(0.0, round(cap - state.total_cost_usd, 6))
                if rem <= 0:
                    _queue_pause_state(
                        repo_path,
                        state,
                        "budget_exhausted",
                        event="queue.budget_exhausted",
                        total_cost_usd=state.total_cost_usd,
                        max_total_cost_usd=cap,
                    )
                    break
                if runnable.max_cost_usd > 0:
                    effective_max_cost = round(
                        min(runnable.max_cost_usd, rem), 6
                    )
                else:
                    effective_max_cost = rem
            else:
                effective_max_cost = (
                    runnable.max_cost_usd if runnable.max_cost_usd > 0 else None
                )

            outcome = _queue_execute_job(
                repo_path,
                paths,
                runnable,
                spec.settings,
                spec,
                state,
                spawn_fn,
                sleeper,
                poll_interval,
                continue_on_failure,
                effective_max_cost=effective_max_cost,
                profile_override=profile,
                resume_spawn_fn=resume_spawn_fn,
            )
            if outcome in {
                "stop",
                "external",
                "interrupted",
                "stopped",
                "paused",
            }:
                break
            started_jobs += 1

        if state.status not in {"paused", "failed", "stopped"}:
            spec_ids = {job.id for job in spec.jobs}
            has_errors = any(
                job_state.status
                in {
                    "failed",
                    "timeout",
                    "interrupted",
                    "cancelled",
                    "blocked",
                    "needs_input",
                }
                for job_id, job_state in state.jobs.items()
                if job_id in spec_ids
            )
            state.status = (
                "completed_with_errors" if has_errors else "completed"
            )
            state.pause_reason = None
            try:
                append_event(
                    repo_path,
                    {
                        "ts": utcnow(),
                        "event": "queue.completed"
                        if not has_errors
                        else "queue.completed_with_errors",
                        "queue_id": state.queue_id,
                        "status": state.status,
                    },
                )
            except OSError:
                pass
        state.current_job_id = None
        state.current_run_id = None
        state.pid = None
        state.ended_at = utcnow()
        state.updated_at = utcnow()
        save_queue_state(repo_path, state)
        write_queue_report(repo_path, state)
        return state
    finally:
        release_queue_lock(repo_path, queue_lock)


def collect_queue_status(repo: str | Path) -> dict[str, Any]:
    """Read-only status payload for ``waker queue status``."""

    paths = queue_paths(repo)
    state = load_queue_state(paths.repo, missing_ok=True)
    lock = read_queue_lock(paths.repo)
    lock_alive = bool(lock and winproc.pid_alive(lock.pid))
    daemon_alive = lock_alive or bool(
        state
        and state.pid
        and winproc.pid_alive(state.pid)
    )
    current_run: dict[str, Any] | None = None
    if state is not None and state.current_run_id:
        raw = _read_run_snapshot(
            RunPaths(paths.repo, state.current_run_id).state
        )
        current_run = raw
    jobs: list[dict[str, Any]] = []
    if state is not None:
        ordered = sorted(
            state.jobs.items(),
            key=lambda item: (item[1].order or 0, item[0]),
        )
        for job_id, job_state in ordered:
            jobs.append(
                {
                    "id": job_id,
                    "title": job_state.title,
                    "status": job_state.status,
                    "order": job_state.order,
                    "attempt": job_state.attempt,
                    "resume_count": job_state.resume_count,
                    "run_id": job_state.run_id,
                    "cost_usd": job_state.cost_usd,
                    "kicks": job_state.kicks,
                    "tokens": job_state.tokens,
                    "armed_by": job_state.armed_by,
                    "approved_at": job_state.approved_at,
                    "diagnosis": job_state.diagnosis,
                    "exit_code": job_state.exit_code,
                    "effective_max_cost": job_state.effective_max_cost,
                    "report_path": job_state.report_path,
                    "contract_path": job_state.contract_path,
                    "started_at": job_state.started_at,
                    "ended_at": job_state.ended_at,
                    "error": job_state.error,
                    "lint_errors": list(job_state.lint_errors),
                    "depends_on": list(job_state.depends_on),
                }
            )
    return {
        "queue_id": state.queue_id if state is not None else None,
        "repo": str(paths.repo),
        "status": state.status if state is not None else "idle",
        "pause_reason": state.pause_reason if state is not None else None,
        "started_at": state.started_at if state is not None else None,
        "ended_at": state.ended_at if state is not None else None,
        "window": state.window if state is not None else None,
        "pid": state.pid if state is not None else None,
        "current_job_id": (
            state.current_job_id if state is not None else None
        ),
        "current_run_id": state.current_run_id if state is not None else None,
        "total_cost_usd": (
            state.total_cost_usd if state is not None else 0.0
        ),
        "tokens": state.tokens if state is not None else None,
        "report_path": str(paths.report_file),
        "lock": lock.to_dict() if lock is not None else None,
        "lock_alive": lock_alive,
        "daemon_alive": daemon_alive,
        "jobs": jobs,
        "current_run": current_run,
        "state": state.to_dict() if state is not None else None,
    }


def start_queue_detached(
    repo: str | Path,
    queue_id: str,
    extra_args: list[str] | None = None,
) -> dict[str, Any]:
    """Spawn ``waker queue run`` detached (stub-friendly for CLI/tests)."""

    root = Path(repo).resolve()
    log_dir = root / ".waker" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"queue-{queue_id}.log"
    argv = [
        sys.executable,
        "-m",
        "waker",
        "queue",
        "run",
        "--repo",
        str(root),
        *(extra_args or []),
    ]
    env = os.environ.copy()
    package_root = str(Path(__file__).resolve().parents[1])
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = package_root + (
        os.pathsep + existing if existing else ""
    )
    env.setdefault("PYTHONIOENCODING", "utf-8")
    kwargs: dict[str, Any] = {
        "cwd": str(root),
        "stdin": None,
        "stdout": None,
        "stderr": None,
        "env": env,
        "close_fds": True,
    }
    import subprocess

    if os.name == "nt":
        kwargs["creationflags"] = (
            subprocess.DETACHED_PROCESS
            | subprocess.CREATE_NEW_PROCESS_GROUP
        )
    else:
        kwargs["start_new_session"] = True
    with log_path.open("ab") as log:
        kwargs["stdin"] = subprocess.DEVNULL
        kwargs["stdout"] = log
        kwargs["stderr"] = subprocess.STDOUT
        process = winproc.popen(argv, **kwargs)
    record = {
        "pid": process.pid,
        "queue_id": queue_id,
        "log": str(log_path),
        "argv": argv,
    }
    return record
