"""Run state, ledger, audit trail and git checkpoints.

Everything that matters is written to disk under ``.waker/runs/<run_id>/`` so a
crash never loses the truth. The UI is only ever a renderer of these files.
"""

from __future__ import annotations

from . import winproc

import hashlib
import hmac
import json
import os
import secrets
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import Task


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_run_id() -> str:
    return secrets.token_hex(4)


def write_json_atomic(path: str | Path, payload: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def read_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha256(path: str | Path) -> str:
    return sha256_bytes(Path(path).read_bytes())


def is_git_repo(repo: str | Path) -> bool:
    result = winproc.run(
        ["git", "-C", str(repo), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0 and result.stdout.strip() == "true"


def git_head(repo: str | Path) -> str:
    result = winproc.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip()


def git_dirty(repo: str | Path) -> bool:
    result = winproc.run(
        ["git", "-C", str(repo), "status", "--porcelain"],
        capture_output=True,
        text=True,
        check=False,
    )
    return bool(result.stdout.strip())


def ensure_runtime_excluded(repo: str | Path) -> None:
    """Keep ``.waker/`` out of commits without touching the user's .gitignore.

    Uses the common git dir so this also works inside ``git worktree`` (where
    ``.git`` is a file, not a directory).
    """
    common = winproc.run(
        ["git", "-C", str(repo), "rev-parse", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    if not common:
        return
    common_dir = Path(common)
    if not common_dir.is_absolute():
        common_dir = (Path(repo) / common_dir).resolve()
    exclude = common_dir / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    try:
        text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    except OSError:  # pragma: no cover - exotic filesystem
        return
    if ".waker/" not in text:
        with exclude.open("a", encoding="utf-8") as handle:
            handle.write("\n# waker runtime\n.waker/\n")


@dataclass(frozen=True)
class CheckpointResult:
    commit: str | None
    changed: bool
    error: str = ""


class CheckpointError(RuntimeError):
    """A checkpoint could not be created and the run must stop."""


def _checkpoint_error(result) -> str:
    text = ((result.stdout or "") + (result.stderr or "")).strip()
    return text[:500] or f"git exit {result.returncode}"


def checkpoint_result(repo: str | Path, message: str) -> CheckpointResult:
    """Add and commit the working tree with an explicit result.

    ``checkpoint`` remains the compatibility wrapper returning only the commit
    hash. The engine uses this function so a failed commit is never silent.
    """
    root = str(repo)
    try:
        added = winproc.run(
            ["git", "-C", root, "add", "-A"],
            capture_output=True,
            text=True,
            check=False,
        )
        if added.returncode != 0:
            return CheckpointResult(None, False, _checkpoint_error(added))
        status = winproc.run(
            ["git", "-C", root, "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=False,
        )
        if status.returncode != 0:
            return CheckpointResult(None, False, _checkpoint_error(status))
        if not status.stdout.strip():
            return CheckpointResult(None, False, "")
        committed = winproc.run(
            [
                "git",
                "-C",
                root,
                "-c",
                "user.name=waker",
                "-c",
                "user.email=waker@local",
                "commit",
                "-q",
                "-m",
                message,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if committed.returncode != 0:
            return CheckpointResult(None, True, _checkpoint_error(committed))
        return CheckpointResult(git_head(root), True, "")
    except OSError as exc:
        return CheckpointResult(None, False, str(exc))


def checkpoint(repo: str | Path, message: str) -> str | None:
    """Compatibility wrapper: commit the tree and return the new HEAD."""
    return checkpoint_result(repo, message).commit


@dataclass
class RunState:
    run_id: str
    repo: str
    prompt: str
    agent_command: str
    test_command: str | None
    baseline_commit: str
    baseline_test_hash: str
    test_globs: list[str]
    started_at: str
    tasks: list[dict[str, Any]]
    session_id: str
    agent_session_id: str | None = None
    constraints: list[dict[str, Any]] = field(default_factory=list)
    phases: list[dict[str, Any]] = field(default_factory=list)
    phase_id: str | None = None
    phase_started_ts: float | None = None
    phase_elapsed: dict[str, float] = field(default_factory=dict)
    phase_status: str | None = None
    phase_statuses: dict[str, str] = field(default_factory=dict)
    phase_started_at: dict[str, float] = field(default_factory=dict)
    phase_completed_at: dict[str, float] = field(default_factory=dict)
    phase_timeout_reason: str | None = None
    adapter: str = "generic"
    model: str | None = None
    permission_mode: str = "acceptEdits"
    binary: str | None = None
    contract_path: str | None = None
    vault_id: str | None = None
    vault_hash: str | None = None
    vault_dir: str | None = None
    generation: int = 0
    elapsed_offset: float = 0.0
    max_kicks: int = 5
    kicks: int = 0
    profile: str | None = None
    turn_timeout: float = 900.0
    verify_timeout: float = 300.0
    freeze_after: float = 300.0
    alive_threshold: float = 120.0
    max_wall_clock: float = 5400.0
    status: str = "running"
    diagnosis: str | None = None
    last_fingerprint: str | None = None
    prev_fingerprint: str | None = None
    fingerprint_streak: int = 0
    last_diff_hash: str | None = None
    contract_hash: str = ""
    cost_usd: float = 0.0
    max_cost_usd: float = 0.0
    started_ts: float = field(default_factory=time.time)
    ended_ts: float | None = None
    test_config_globs: list[str] = field(default_factory=list)
    baseline_test_config_hash: str = ""

    def __post_init__(self) -> None:
        """Normalise phase maps and migrate old run.json files.

        v2.3.1 added the per-phase maps. Old states only had the singular
        ``phase_id`` / ``phase_status`` pair, so mirror that pair into the new
        maps instead of dropping the active phase.
        """
        self.phase_statuses = dict(self.phase_statuses or {})
        self.phase_started_at = dict(self.phase_started_at or {})
        self.phase_completed_at = dict(self.phase_completed_at or {})
        self.test_config_globs = list(self.test_config_globs or [])
        self.baseline_test_config_hash = str(
            self.baseline_test_config_hash or ""
        )
        if not self.phase_id:
            return
        if self.phase_id not in self.phase_statuses and self.phase_status:
            self.phase_statuses[self.phase_id] = self.phase_status
        if (
            self.phase_id not in self.phase_started_at
            and self.phase_started_ts is not None
        ):
            self.phase_started_at[self.phase_id] = self.phase_started_ts
        if self.phase_status is None and self.phase_id in self.phase_statuses:
            self.phase_status = self.phase_statuses[self.phase_id]

    def phase_status_for(self, phase_id: str) -> str:
        """Return a phase status, falling back to legacy fields."""
        status = self.phase_statuses.get(phase_id)
        if status:
            return status
        if self.phase_id == phase_id and self.phase_status:
            return self.phase_status
        return "pending"

    def mark_phase(
        self,
        phase_id: str,
        status: str,
        *,
        started_at: float | None = None,
        completed_at: float | None = None,
    ) -> None:
        """Update the per-phase map and the active-phase compatibility mirror."""
        self.phase_statuses[phase_id] = status
        if started_at is not None:
            self.phase_started_at[phase_id] = started_at
        if completed_at is not None:
            self.phase_completed_at[phase_id] = completed_at
        elif status != "completed":
            self.phase_completed_at.pop(phase_id, None)
        if self.phase_id == phase_id:
            self.phase_status = status

    @property
    def elapsed(self) -> float:
        end = self.ended_ts if self.ended_ts is not None else time.time()
        return max(0.0, self.elapsed_offset + end - self.started_ts)

    def phase_elapsed_for(self, phase_id: str, now: float | None = None) -> float:
        """Elapsed seconds for a phase, including its live clock when active."""
        elapsed = float(self.phase_elapsed.get(phase_id, 0.0))
        started = self.phase_started_ts
        if (
            started is None
            and self.ended_ts is None
            and self.phase_id == phase_id
            and self.phase_status_for(phase_id) == "running"
        ):
            started = self.phase_started_at.get(phase_id)
        if self.phase_id == phase_id and started is not None:
            timestamp = time.time() if now is None else now
            elapsed += max(0.0, timestamp - started)
        return elapsed

    def task_objects(self) -> list[Task]:
        return [Task.from_dict(item) for item in self.tasks]

    def save(self, path: str | Path) -> None:
        write_json_atomic(path, asdict(self))

    @classmethod
    def load(cls, path: str | Path) -> "RunState":
        data = read_json(path)
        return cls(**data)


class RunPaths:
    """Canonical layout of one run."""

    def __init__(self, repo: str | Path, run_id: str) -> None:
        self.repo = Path(repo)
        self.run_id = run_id
        self.root = self.repo / ".waker" / "runs" / run_id
        self.state = self.root / "run.json"
        self.ledger = self.root / "ledger.json"
        self.events = self.root / "events.jsonl"
        self.report = self.root / "report.md"

    def kick_dir(self, index: int, generation: int = 0) -> Path:
        name = f"kick-{index}" if generation == 0 else f"kick-{index}-g{generation}"
        path = self.root / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def kick_prompt(self, index: int, generation: int = 0) -> Path:
        return self.kick_dir(index, generation) / "prompt.txt"

    def kick_result(self, index: int, generation: int = 0) -> Path:
        return self.kick_dir(index, generation) / "result.json"


class EventLog:
    """Append-only audit trail. Written before actions, not after."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, event: str, **fields: Any) -> dict[str, Any]:
        record = {"ts": utcnow(), "t": event, **fields}
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        return record


def new_ledger(tasks: list[Task]) -> dict[str, Any]:
    return {
        "tasks": {
            task.id: {"status": "pending", "evidence": None, "since_kick": None}
            for task in tasks
        },
        "test": {"exit_code": None, "failed": [], "signature": ""},
        "kicks": 0,
        "updated_at": utcnow(),
    }


def set_task(
    ledger: dict[str, Any],
    task_id: str,
    status: str,
    evidence: dict[str, Any] | None,
    kick: int,
) -> None:
    record = ledger.setdefault("tasks", {}).setdefault(
        task_id, {"status": "pending", "evidence": None, "since_kick": None}
    )
    if record.get("status") != status:
        record["since_kick"] = kick
    record["status"] = status
    record["evidence"] = evidence
    ledger["updated_at"] = utcnow()


def done_ids(ledger: dict[str, Any]) -> list[str]:
    return [tid for tid, rec in ledger.get("tasks", {}).items() if rec.get("status") == "done"]


def pending_ids(ledger: dict[str, Any]) -> list[str]:
    return [tid for tid, rec in ledger.get("tasks", {}).items() if rec.get("status") != "done"]


def latest_run(repo: str | Path) -> str | None:
    root = Path(repo) / ".waker" / "runs"
    if not root.is_dir():
        return None
    candidates = [p for p in root.iterdir() if (p / "run.json").exists()]
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime).name


def run_lock_pid(paths: RunPaths) -> int | None:
    lock = paths.root / "run.lock"
    try:
        first = lock.read_text(encoding="utf-8").splitlines()[0]
        return int(first)
    except (OSError, ValueError, IndexError):
        return None


def run_is_active(paths: RunPaths) -> bool:
    pid = run_lock_pid(paths)
    return bool(pid and winproc.pid_alive(pid))


def acquire_run_lock(paths: RunPaths, run_id: str) -> None:
    """One supervisor per run. A stale lock (dead pid) is replaced."""
    lock = paths.root / "run.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            pid = run_lock_pid(paths)
            if pid and winproc.pid_alive(pid):
                raise RuntimeError(
                    f"run {run_id} is already active (pid {pid})"
                )
            try:
                lock.unlink()
            except FileNotFoundError:
                pass
            continue
        try:
            os.write(handle, f"{os.getpid()}\n{utcnow()}\n{run_id}\n".encode("utf-8"))
        finally:
            os.close(handle)
        return
    raise RuntimeError(f"could not acquire run lock for {run_id}")


def release_run_lock(paths: RunPaths) -> None:
    if run_lock_pid(paths) != os.getpid():
        return
    try:
        (paths.root / "run.lock").unlink()
    except FileNotFoundError:
        pass


# ---------------------------------------------------------------------------
# Repo-level advisory lock (.waker/repo.lock)
# ---------------------------------------------------------------------------

REPO_LOCK_TOKEN_ENV = "WAKER_REPO_LOCK_TOKEN"
REPO_LOCK_KINDS = frozenset({"manual", "queue"})


class RepoLockError(RuntimeError):
    """Base error for invalid/conflicting repo-level locks."""


class RepoLockBusy(RepoLockError):
    """Another live manual/queue owner already holds ``.waker/repo.lock``."""


def repo_lock_path(repo: str | Path) -> Path:
    return Path(repo) / ".waker" / "repo.lock"


def repo_lock_info(repo: str | Path) -> dict[str, Any] | None:
    path = repo_lock_path(repo)
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(raw, Mapping):
        return None
    return dict(raw)


def _normalize_repo_lock_options(
    kind: object,
    owner_id: object,
    run_id: object,
    queue_id: object,
    token: object,
) -> tuple[str, str, str | None, str | None, str]:
    if isinstance(kind, Mapping):
        options = kind
        kind = options.get("kind", "manual")
        owner_id = options.get("owner_id", "")
        run_id = options.get("run_id")
        queue_id = options.get("queue_id")
        token = options.get("token")
    if not isinstance(kind, str) or kind not in REPO_LOCK_KINDS:
        raise RepoLockError(
            f"invalid repo lock kind: {kind!r}; expected manual or queue"
        )
    if not isinstance(owner_id, str) or not owner_id.strip():
        raise RepoLockError("repo lock owner_id must be a non-empty string")
    owner_id = owner_id.strip()

    def optional_id(name: str, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            raise RepoLockError(
                f"repo lock {name} must be a non-empty string or null"
            )
        return value.strip()

    run_text = optional_id("run_id", run_id)
    queue_text = optional_id("queue_id", queue_id)
    if token is None:
        token_text = secrets.token_hex(16)
    elif isinstance(token, str) and token.strip():
        token_text = token.strip()
    else:
        raise RepoLockError("repo lock token must be a non-empty string")
    return kind, owner_id, run_text, queue_text, token_text


def acquire_repo_lock(
    repo: str | Path,
    kind: object = "manual",
    owner_id: object = "",
    *,
    run_id: object = None,
    queue_id: object = None,
    token: object = None,
) -> tuple[str, dict[str, Any]]:
    """Acquire ``.waker/repo.lock`` atomically and return (token, record)."""

    kind_text, owner_text, run_text, queue_text, token_text = (
        _normalize_repo_lock_options(
            kind, owner_id, run_id, queue_id, token
        )
    )
    path = repo_lock_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {
        "pid": os.getpid(),
        "kind": kind_text,
        "owner_id": owner_text,
        "run_id": run_text,
        "queue_id": queue_text,
        "token": token_text,
        "created_at": utcnow(),
    }
    payload = json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8")

    for _ in range(2):
        try:
            handle = os.open(
                path,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                0o644,
            )
        except FileExistsError:
            existing = repo_lock_info(repo)
            if existing:
                pid = existing.get("pid")
                if (
                    isinstance(pid, int)
                    and not isinstance(pid, bool)
                    and winproc.pid_alive(pid)
                ):
                    owner = existing.get("owner_id", "?")
                    kind_name = existing.get("kind", "?")
                    queue_name = existing.get("queue_id")
                    run_name = existing.get("run_id")
                    extra = ""
                    if queue_name:
                        extra += f" queue={queue_name}"
                    if run_name:
                        extra += f" run={run_name}"
                    raise RepoLockBusy(
                        f"repo is locked by {kind_name} owner={owner} "
                        f"pid={pid}{extra}"
                    )
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            continue
        try:
            os.write(handle, payload)
        finally:
            os.close(handle)
        return token_text, record
    raise RepoLockError(f"could not acquire repo lock {path}")


def adopt_repo_lock(
    repo: str | Path,
    token: str,
    pid: int | None = None,
) -> dict[str, Any]:
    """Verify *token* and rewrite the lock PID to this/current child pid."""

    if not isinstance(token, str) or not token:
        raise RepoLockError("repo lock token must be a non-empty string")
    existing = repo_lock_info(repo)
    if existing is None:
        raise RepoLockError("repo lock is missing or unreadable")
    existing_token = existing.get("token")
    if not isinstance(existing_token, str) or not hmac.compare_digest(
        existing_token, token
    ):
        raise RepoLockError("repo lock token mismatch")
    new_pid = os.getpid() if pid is None else pid
    if isinstance(new_pid, bool) or not isinstance(new_pid, int) or new_pid < 1:
        raise RepoLockError(f"invalid repo lock pid: {new_pid!r}")
    updated = dict(existing)
    updated["pid"] = new_pid
    write_json_atomic(repo_lock_path(repo), updated)
    return updated


def release_repo_lock(repo: str | Path, token: str) -> bool:
    """Release ``.waker/repo.lock`` only when *token* matches."""

    if not isinstance(token, str) or not token:
        return False
    existing = repo_lock_info(repo)
    if existing is None:
        return False
    existing_token = existing.get("token")
    if not isinstance(existing_token, str) or not hmac.compare_digest(
        existing_token, token
    ):
        return False
    try:
        repo_lock_path(repo).unlink()
    except FileNotFoundError:
        return False
    return True
