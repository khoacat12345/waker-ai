"""All-Nighter queue deck for the sequential Night Queue.

The renderer deliberately reuses the existing Cyber-Deck ``BeamPanel`` and
watchdog/task/event panels. The queue board is only a new read model around
those pieces: one snake beam, queue header, night ladder, queue feed, and the
currently running Waker job rendered with the original deck panels.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import queue as queue_store
from . import winproc
from .state import RunPaths, repo_lock_info
from .ui import (
    SPINNER,
    _DECK_BLUE,
    _DECK_BORDER,
    _DECK_CYAN,
    _DECK_GREEN,
    _DECK_MINT,
    _DECK_MUTED,
    _DECK_ORANGE,
    _DECK_RED,
    _DECK_TEXT,
    _DECK_YELLOW,
    WakerViewModel,
    _event_time,
    _short,
    fmt_duration,
    fx_enabled,
)
from .ui_deck import BeamPanel, _deck_main, _event_panel, _phase_line

_JOB_ICON = {
    "done": "\u2713",
    "failed": "\u2717",
    "timeout": "\u2717",
    "interrupted": "!",
    "blocked": "\u23f8",
    "cancelled": "\u00d7",
    "skipped": "\u2013",
    "needs_input": "?",
    "ready": "\u25cb",
    "armed": "\u25cc",
    "draft": "\u00b7",
}

_JOB_COLOR = {
    "done": _DECK_MINT,
    "running": _DECK_BLUE,
    "failed": _DECK_RED,
    "timeout": _DECK_RED,
    "interrupted": _DECK_ORANGE,
    "blocked": _DECK_YELLOW,
    "cancelled": _DECK_MUTED,
    "skipped": _DECK_MUTED,
    "needs_input": _DECK_YELLOW,
    "ready": _DECK_CYAN,
    "armed": _DECK_CYAN,
    "draft": _DECK_MUTED,
}

_COUNT_STYLES = (
    ("done", "\u2713", _DECK_GREEN, "done", "done"),
    ("running", "\u25cf", _DECK_BLUE, "running", "run"),
    ("armed", "\u25cc", _DECK_CYAN, "armed", "armed"),
    ("failed", "\u2717", _DECK_RED, "failed", "fail"),
    ("timeout", "\u2717", _DECK_RED, "timeout", "timeout"),
    ("interrupted", "!", _DECK_ORANGE, "interrupted", "intr"),
    ("blocked", "\u23f8", _DECK_YELLOW, "blocked", "blocked"),
    ("needs_input", "?", _DECK_YELLOW, "needs_input", "input"),
    ("cancelled", "\u00d7", _DECK_MUTED, "cancelled", "cancel"),
    ("skipped", "\u2013", _DECK_MUTED, "skipped", "skip"),
)
_ALWAYS_COUNTED = frozenset({"done", "running", "armed"})


@dataclass(frozen=True)
class QueueJobView:
    id: str
    order: int
    title: str
    status: str
    diagnosis: str | None = None
    run_id: str | None = None
    attempt: int = 0
    resume_count: int = 0
    cost_usd: float = 0.0
    effective_max_cost: float | None = None
    depends_on: tuple[str, ...] = ()
    error: str | None = None
    tokens: int | None = None
    started_at: str | None = None
    ended_at: str | None = None

    @property
    def display_title(self) -> str:
        return self.title or self.id

    @property
    def has_run(self) -> bool:
        return bool(self.run_id) or self.attempt > 0


@dataclass(frozen=True)
class QueueEventView:
    timestamp: str
    event: str
    message: str


@dataclass(frozen=True)
class QueueViewModel:
    """Pure read model for the All-Nighter deck (never mutates the queue)."""

    repo: str
    queue_id: str | None
    status: str
    pause_reason: str | None = None
    window: str | None = None
    max_total_cost_usd: float | None = None
    total_cost_usd: float = 0.0
    tokens: int | None = None
    report_path: str = ""
    started_at: str | None = None
    ended_at: str | None = None
    daemon_alive: bool = False
    queue_lock_alive: bool = False
    repo_lock: dict[str, Any] | None = None
    repo_lock_alive: bool = False
    current_job_id: str | None = None
    current_run_id: str | None = None
    jobs: tuple[QueueJobView, ...] = ()
    events: tuple[QueueEventView, ...] = ()
    active_run: WakerViewModel | None = None

    @property
    def active_job(self) -> QueueJobView | None:
        if self.current_job_id:
            for job in self.jobs:
                if job.id == self.current_job_id:
                    return job
        if self.status == "running":
            for job in self.jobs:
                if job.status == "running":
                    return job
        return None

    @property
    def counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for job in self.jobs:
            counts[job.status] = counts.get(job.status, 0) + 1
        return counts

    @property
    def done(self) -> int:
        return self.counts.get("done", 0)

    @property
    def total(self) -> int:
        return len(self.jobs)

    @classmethod
    def from_repo(cls, repo: str | Path) -> "QueueViewModel":
        root = Path(repo).resolve()
        payload = queue_store.collect_queue_status(root)
        paths = queue_store.queue_paths(root)
        spec = _load_queue_spec(root)

        jobs: list[QueueJobView] = [
            _job_from_payload(item) for item in payload.get("jobs") or []
        ]
        if not jobs and spec is not None:
            jobs = [
                QueueJobView(
                    id=job.id,
                    order=order,
                    title=job.title,
                    status="skipped" if not job.enabled else "draft",
                    depends_on=tuple(job.depends_on),
                    tokens=None,
                )
                for order, job in enumerate(spec.jobs, 1)
            ]

        events: list[QueueEventView] = []
        try:
            events = [
                _event_from_payload(item)
                for item in queue_store.load_events(root)
            ]
        except (OSError, ValueError) as exc:
            events = [
                QueueEventView(
                    timestamp="--:--:--",
                    event="feed.error",
                    message=str(exc),
                )
            ]

        raw_window = payload.get("window")
        if not raw_window and spec is not None:
            raw_window = spec.settings.window
        max_total_cost = None
        if spec is not None and spec.settings.max_total_cost_usd > 0:
            max_total_cost = float(spec.settings.max_total_cost_usd)

        lock_raw = repo_lock_info(root)
        lock_pid = 0
        if isinstance(lock_raw, Mapping):
            try:
                lock_pid = int(lock_raw.get("pid") or 0)
            except (TypeError, ValueError):
                lock_pid = 0
        lock_alive = bool(lock_raw and winproc.pid_alive(lock_pid))

        active_run: WakerViewModel | None = None
        run_id = payload.get("current_run_id")
        if run_id:
            run_paths = RunPaths(root, str(run_id))
            if run_paths.state.exists():
                try:
                    active_run = WakerViewModel.from_paths(run_paths)
                except (OSError, ValueError, KeyError):
                    active_run = None

        return cls(
            repo=str(root),
            queue_id=payload.get("queue_id"),
            status=str(payload.get("status") or "idle"),
            pause_reason=payload.get("pause_reason"),
            window=_window_text(raw_window),
            max_total_cost_usd=max_total_cost,
            total_cost_usd=float(payload.get("total_cost_usd") or 0.0),
            tokens=payload.get("tokens"),
            report_path=str(payload.get("report_path") or ""),
            started_at=payload.get("started_at"),
            ended_at=payload.get("ended_at"),
            daemon_alive=bool(payload.get("daemon_alive")),
            queue_lock_alive=bool(payload.get("lock_alive")),
            repo_lock=dict(lock_raw) if isinstance(lock_raw, Mapping) else None,
            repo_lock_alive=lock_alive,
            current_job_id=payload.get("current_job_id"),
            current_run_id=payload.get("current_run_id"),
            jobs=tuple(jobs),
            events=tuple(events),
            active_run=active_run,
        )


def _load_queue_spec(repo: Path) -> queue_store.QueueSpec | None:
    paths = queue_store.queue_paths(repo)
    for candidate in (paths.manifest_file, paths.spec_file):
        if not candidate.exists():
            continue
        try:
            return queue_store.load_queue_spec_file(candidate, repo=paths.repo)
        except (OSError, ValueError):
            continue
    return None


def _job_from_payload(item: Mapping[str, Any]) -> QueueJobView:
    depends = item.get("depends_on") or []
    if not isinstance(depends, (list, tuple)):
        depends = []
    raw_tokens = item.get("tokens")
    tokens = int(raw_tokens) if isinstance(raw_tokens, int) else None
    raw_cost = item.get("cost_usd")
    try:
        cost = float(raw_cost or 0.0)
    except (TypeError, ValueError):
        cost = 0.0
    raw_attempt = item.get("attempt")
    try:
        attempt = int(raw_attempt or 0)
    except (TypeError, ValueError):
        attempt = 0
    raw_resumes = item.get("resume_count")
    try:
        resumes = int(raw_resumes or 0)
    except (TypeError, ValueError):
        resumes = 0
    raw_order = item.get("order")
    try:
        order = int(raw_order or 0)
    except (TypeError, ValueError):
        order = 0
    raw_limit = item.get("effective_max_cost")
    limit: float | None
    if raw_limit is None:
        limit = None
    else:
        try:
            limit = float(raw_limit)
        except (TypeError, ValueError):
            limit = None
    return QueueJobView(
        id=str(item.get("id") or "?"),
        order=order,
        title=str(item.get("title") or ""),
        status=str(item.get("status") or "draft"),
        diagnosis=(
            str(item.get("diagnosis")) if item.get("diagnosis") else None
        ),
        run_id=str(item["run_id"]) if item.get("run_id") else None,
        attempt=attempt,
        resume_count=resumes,
        cost_usd=cost,
        effective_max_cost=limit,
        depends_on=tuple(str(dep) for dep in depends),
        error=str(item.get("error")) if item.get("error") else None,
        tokens=tokens,
        started_at=(
            str(item.get("started_at")) if item.get("started_at") else None
        ),
        ended_at=(
            str(item.get("ended_at")) if item.get("ended_at") else None
        ),
    )


def _event_from_payload(raw: Mapping[str, Any]) -> QueueEventView:
    name = str(raw.get("event") or "event")
    return QueueEventView(
        timestamp=_event_time(raw.get("ts")),
        event=name,
        message=_describe_queue_event(raw, name),
    )


def _describe_queue_event(raw: Mapping[str, Any], name: str) -> str:
    job_id = str(raw.get("job_id") or "")
    run_id = str(raw.get("run_id") or "")
    status = str(raw.get("status") or "")
    diagnosis = str(raw.get("diagnosis") or "")
    message = str(raw.get("message") or "")
    reason = str(raw.get("reason") or "")
    if name == "job.started":
        parts = [job_id or "job"]
        if raw.get("attempt"):
            parts.append(f"attempt {raw.get('attempt')}")
        if run_id:
            parts.append(f"run {run_id}")
        return " \u00b7 ".join(parts)
    if name in {
        "job.finished",
        "job.failed",
        "job.timeout",
        "job.interrupted",
    }:
        parts = [job_id or "job", status or name.split(".", 1)[-1]]
        if diagnosis:
            parts.append(f"diag {diagnosis}")
        if raw.get("cost_usd") is not None:
            try:
                parts.append(f"cost ${float(raw['cost_usd']):.4f}")
            except (TypeError, ValueError):
                pass
        if raw.get("kicks"):
            parts.append(f"kicks {raw.get('kicks')}")
        if message:
            parts.append(message)
        return " \u00b7 ".join(parts)
    if name == "job.blocked":
        dependency = raw.get("dependency") or "?"
        dep_status = raw.get("dependency_status") or "?"
        return f"{job_id or 'job'} blocked by {dependency} ({dep_status})"
    if name == "job.cancelled":
        parts = [job_id or "job", "cancelled"]
        if reason:
            parts.append(reason)
        return " \u00b7 ".join(parts)
    if name == "job.retried":
        parts = [job_id or "job", f"retry attempt {raw.get('attempt', '?')}"]
        if status:
            parts.append(f"-> {status}")
        return " \u00b7 ".join(parts)
    if name == "job.needs_input":
        return f"{job_id or 'job'} needs input" + (
            f": {message}" if message else ""
        )
    if name == "queue.waiting_window":
        start = raw.get("start") or raw.get("window_start")
        end = raw.get("end") or raw.get("window_end")
        if start and end:
            return f"window {start}-{end}"
        return message or "waiting for run window"
    if name == "queue.paused":
        detail = reason or message
        return f"paused ({detail})" if detail else "paused"
    if name == "queue.budget_exhausted":
        return message or reason or "total cost budget exhausted"
    if name == "queue.failure_stop":
        return f"{job_id or 'job'} {status or 'failed'} \u2192 stop"
    if name == "queue.reconciled_running":
        return f"reconciled running {job_id or 'job'}" + (
            f" (run {run_id})" if run_id else ""
        )
    if name in {"queue.completed", "queue.completed_with_errors"}:
        return f"queue {status or name.split('.', 1)[-1]}"
    detail_parts = [
        value
        for value in (job_id, status, diagnosis, reason, message)
        if value
    ]
    if run_id:
        detail_parts.append(f"run {run_id}")
    return " \u00b7 ".join(detail_parts) or name


def _window_text(raw: Any) -> str | None:
    if isinstance(raw, Mapping):
        start = raw.get("start")
        end = raw.get("end")
        if start or end:
            return f"{start or '?'}-{end or '?'}"
        return None
    if raw:
        return str(raw)
    return None


def _parse_ts(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _elapsed_seconds(view: QueueViewModel) -> float:
    start = _parse_ts(view.started_at)
    if start is None:
        return 0.0
    end = _parse_ts(view.ended_at)
    if end is None:
        if view.status in {"running", "paused", "waiting_window"}:
            end = time.time()
        else:
            end = start
    return max(0.0, end - start)


def _repo_label(repo: str) -> str:
    path = Path(repo)
    return path.name or str(path)


def _fmt_cost(value: float) -> str:
    return f"${float(value):.4f}"


def _budget_text(view: QueueViewModel) -> str:
    if view.max_total_cost_usd and view.max_total_cost_usd > 0:
        return (
            f"{_fmt_cost(view.total_cost_usd)} / "
            f"${view.max_total_cost_usd:.2f}"
        )
    return _fmt_cost(view.total_cost_usd)


def _job_cost_text(job: QueueJobView) -> str:
    if not job.has_run and job.cost_usd <= 0:
        return "\u2014"
    return _fmt_cost(job.cost_usd)


def _status_color(view: QueueViewModel) -> str:
    if view.status == "completed":
        return _DECK_GREEN
    if view.status == "completed_with_errors":
        return _DECK_ORANGE
    if view.status in {"failed", "stopped"}:
        return _DECK_RED
    if view.status in {"paused", "waiting_window"}:
        return _DECK_YELLOW
    if view.status == "running":
        return _DECK_CYAN if view.daemon_alive else _DECK_YELLOW
    if view.status == "armed":
        return _DECK_CYAN
    return _DECK_MUTED


def _border_style(view: QueueViewModel) -> str:
    status = view.status
    if status == "completed":
        return _DECK_GREEN
    if status == "completed_with_errors":
        return _DECK_ORANGE
    if status in {"failed", "stopped"}:
        return _DECK_RED
    if status in {"paused", "waiting_window"}:
        return _DECK_YELLOW
    if status == "running":
        if not view.daemon_alive:
            return _DECK_YELLOW
        active = view.active_run
        if active is not None:
            active_status = str(active.state.status or "")
            if active_status in {"FAILED", "TIMEOUT"} or any(
                task.status == "failed" for task in active.tasks
            ):
                return _DECK_RED
            if active_status == "BLOCKED":
                return _DECK_YELLOW
            if (
                active.state.diagnosis == "SLOP"
                or active.errors
                or active.warnings
                or active.anti_slop
            ):
                return _DECK_ORANGE
        return _DECK_BORDER
    return _DECK_BORDER


def _beam_active(view: QueueViewModel, fx: bool) -> bool:
    if not fx:
        return False
    if view.status != "running" or not view.daemon_alive:
        return False
    active = view.active_run
    if active is not None:
        active_status = str(active.state.status or "")
        if active_status in {"DONE", "FAILED", "TIMEOUT", "BLOCKED"}:
            return False
        if any(task.status == "failed" for task in active.tasks):
            return False
        if active.phase_status == "timeout":
            return False
    return True


def _job_marker(job: QueueJobView, frame: int) -> tuple[str, str]:
    if job.status == "running":
        return SPINNER[frame % len(SPINNER)], _DECK_BLUE
    return _JOB_ICON.get(job.status, "?"), _JOB_COLOR.get(
        job.status, _DECK_MUTED
    )


def _counts_text(view: QueueViewModel, *, compact: bool = False) -> Text:
    line = Text()
    if not view.jobs:
        line.append("no jobs", style=_DECK_MUTED)
        return line
    counts = view.counts
    shown = False
    for key, icon, color, wide_label, compact_label in _COUNT_STYLES:
        count = counts.get(key, 0)
        if count <= 0 and key not in _ALWAYS_COUNTED:
            continue
        if shown:
            line.append("  ")
        label = compact_label if compact else wide_label
        line.append(f"{icon}{count} {label}", style=f"bold {color}")
        shown = True
    if not shown:
        line.append("no jobs", style=_DECK_MUTED)
    return line


def _daemon_state(view: QueueViewModel) -> tuple[str, str]:
    if view.daemon_alive:
        return "daemon alive", _DECK_GREEN
    if view.status == "running":
        return "DAEMON DEAD", _DECK_RED
    if view.status == "idle":
        return "daemon idle", _DECK_MUTED
    return "daemon stopped", _DECK_MUTED


def _lock_state(view: QueueViewModel) -> tuple[str, str]:
    if view.repo_lock_alive and view.repo_lock:
        kind = str(view.repo_lock.get("kind") or "held")
        style = _DECK_GREEN if kind == "queue" else _DECK_YELLOW
        return f"repo.lock {kind}", style
    if view.repo_lock:
        return "repo.lock stale", _DECK_YELLOW
    return "repo.lock free", _DECK_MUTED


def _header(view: QueueViewModel, compact: bool) -> Text:
    elapsed = fmt_duration(_elapsed_seconds(view))
    line = Text()
    line.append("\u2728 ALL-NIGHTER", style=f"bold {_DECK_CYAN}")
    line.append("  \u00b7  Night Queue", style=_DECK_MUTED)
    line.append(f"  \u00b7  {view.queue_id or 'no queue'}", style=_DECK_MUTED)
    line.append(
        f"  \u00b7  {view.status.upper()}",
        style=f"bold {_status_color(view)}",
    )
    line.append(f"  \u00b7  \u23f1 {elapsed}", style=_DECK_CYAN)
    line.append("\n")
    if compact:
        line.append(f"win {view.window or '-'}", style=_DECK_TEXT)
        line.append("  \u00b7  ", style=_DECK_MUTED)
        line.append(_budget_text(view), style=_DECK_ORANGE)
        daemon_text, daemon_color = _daemon_state(view)
        line.append("  \u00b7  ", style=_DECK_MUTED)
        line.append(daemon_text, style=daemon_color)
        if view.pause_reason:
            line.append("  \u00b7  ", style=_DECK_MUTED)
            line.append(
                _short(str(view.pause_reason), 12), style=_DECK_YELLOW
            )
    else:
        line.append("repo ", style=_DECK_MUTED)
        line.append(_short(_repo_label(view.repo), 38), style=_DECK_TEXT)
        line.append("  \u00b7  window ", style=_DECK_MUTED)
        line.append(view.window or "-", style=_DECK_TEXT)
        line.append("  \u00b7  budget ", style=_DECK_MUTED)
        line.append(_budget_text(view), style=_DECK_ORANGE)
        if view.tokens is not None:
            line.append("  \u00b7  tokens ", style=_DECK_MUTED)
            line.append(str(view.tokens), style=_DECK_TEXT)
    return line


def _ops_line(view: QueueViewModel) -> Text:
    line = Text()
    daemon_text, daemon_color = _daemon_state(view)
    line.append(daemon_text, style=f"bold {daemon_color}")
    line.append("  \u00b7  ", style=_DECK_MUTED)
    lock_text, lock_color = _lock_state(view)
    line.append(lock_text, style=lock_color)
    line.append("  \u00b7  ", style=_DECK_MUTED)
    line.append_text(_counts_text(view, compact=False))
    if view.pause_reason:
        line.append("  \u00b7  reason ", style=_DECK_MUTED)
        line.append(_short(str(view.pause_reason), 24), style=_DECK_YELLOW)
    if view.status == "running" and not view.daemon_alive:
        line.append("  \u00b7  stale state", style=f"bold {_DECK_RED}")
    return line


def _visible_ladder_jobs(
    view: QueueViewModel, limit: int | None
) -> tuple[list[QueueJobView], bool]:
    jobs = list(view.jobs)
    if limit is None or limit <= 0 or len(jobs) <= limit:
        return jobs, False
    active = view.active_job
    selected = jobs[:limit]
    if active is not None and all(job.id != active.id for job in selected):
        if limit == 1:
            selected = [active]
        else:
            selected = jobs[: limit - 1] + [active]
    return selected, True


def _job_meta(job: QueueJobView) -> str:
    parts: list[str] = []
    if job.attempt > 1:
        parts.append(f"try {job.attempt}")
    if job.resume_count:
        parts.append(f"resume {job.resume_count}")
    if job.depends_on and job.status in {
        "armed",
        "ready",
        "blocked",
        "needs_input",
    }:
        parts.append("dep " + ",".join(job.depends_on[:2]))
    if job.status in {"failed", "timeout", "interrupted"}:
        detail = job.diagnosis or job.error
        if detail:
            parts.append(_short(str(detail), 14))
    return " \u00b7 ".join(parts)


def _ladder_panel(
    view: QueueViewModel, frame: int, limit: int | None
) -> Panel:
    selected, truncated = _visible_ladder_jobs(view, limit)
    table = Table.grid(expand=True, padding=(0, 1))
    table.add_column(width=2)
    table.add_column(ratio=1)
    table.add_column(width=11)
    table.add_column(width=18)
    table.add_column(width=8)
    table.add_column(width=8, justify="right")
    active_id = view.active_job.id if view.active_job else None
    if not selected:
        table.add_row(
            Text("-", style=_DECK_MUTED),
            Text("No queue jobs", style=_DECK_MUTED),
            "",
            "",
            "",
            "",
        )
    for job in selected:
        icon, color = _job_marker(job, frame)
        is_active = job.id == active_id
        label = Text(
            f"{job.order:02d}  {job.id}",
            style=f"bold {_DECK_TEXT if is_active else color}",
        )
        title = _short(job.title, 26)
        if title:
            label.append(
                f"  {title}",
                style=_DECK_TEXT if is_active else _DECK_MUTED,
            )
        status_style = f"bold {color}" if is_active else color
        table.add_row(
            Text(icon, style=f"bold {color}"),
            label,
            Text(_short(job.status, 11), style=status_style),
            Text(_short(_job_meta(job), 18), style=_DECK_MUTED),
            Text(job.run_id or "\u2014", style=_DECK_MUTED),
            Text(
                _job_cost_text(job),
                style=_DECK_ORANGE if job.has_run else _DECK_MUTED,
            ),
        )
    title = "NIGHT LADDER"
    if truncated:
        title += f" \u00b7 showing {len(selected)}/{len(view.jobs)}"
    return Panel(
        table,
        title=f"[bold]{title}[/]",
        title_align="left",
        border_style=_DECK_BORDER,
        box=box.ROUNDED,
        padding=(0, 1),
    )


def _ladder_summary(view: QueueViewModel) -> Text:
    line = Text()
    line.append("LADDER  ", style=f"bold {_DECK_MUTED}")
    line.append_text(_counts_text(view, compact=True))
    if view.active_job is not None:
        line.append(
            f"  \u00b7  now {view.active_job.order:02d} {view.active_job.id}",
            style=_DECK_CYAN,
        )
    lock_text, lock_color = _lock_state(view)
    line.append("  \u00b7  ", style=_DECK_MUTED)
    line.append(lock_text, style=lock_color)
    return line


def _event_color(name: str) -> str:
    if name in {"job.finished", "queue.completed"}:
        return _DECK_GREEN
    if name in {
        "job.failed",
        "job.timeout",
        "queue.failed",
        "queue.failure_stop",
        "feed.error",
    }:
        return _DECK_RED
    if name in {
        "queue.completed_with_errors",
        "queue.budget_exhausted",
        "job.interrupted",
    }:
        return _DECK_ORANGE
    if name in {
        "queue.paused",
        "queue.waiting_window",
        "queue.window_ended",
        "job.blocked",
        "job.needs_input",
    }:
        return _DECK_YELLOW
    if name in {"job.started", "queue.resumed", "job.retried"}:
        return _DECK_CYAN
    return _DECK_BLUE


def _feed_panel(view: QueueViewModel) -> Panel:
    lines = Text()
    events = list(view.events[-2:])
    if not events:
        lines.append(
            "No night events yet \u2014 waiting for the queue daemon\u2026",
            style=_DECK_MUTED,
        )
    for index, event in enumerate(events):
        if index:
            lines.append("\n")
        lines.append(f"{event.timestamp}  ", style=_DECK_MUTED)
        lines.append(
            f"{_short(event.event, 22):<22}  ",
            style=f"bold {_event_color(event.event)}",
        )
        lines.append(_short(event.message, 66), style=_DECK_TEXT)
    return Panel(
        lines,
        title="[bold]NIGHT FEED[/]",
        title_align="left",
        border_style=_DECK_BORDER,
        box=box.ROUNDED,
        padding=(0, 1),
    )


def _active_heading(view: QueueViewModel, compact: bool) -> Text:
    line = Text()
    line.append("ACTIVE JOB  ", style=f"bold {_DECK_CYAN}")
    job = view.active_job
    if job is None:
        line.append("none", style=_DECK_MUTED)
    else:
        line.append(
            f"{job.order:02d}  {job.id}",
            style=f"bold {_DECK_TEXT}",
        )
        title = _short(job.title, 16 if compact else 38)
        if title:
            line.append(f"  {title}", style=_DECK_TEXT)
    run_id = view.current_run_id or (job.run_id if job else None)
    if run_id:
        line.append(f"  \u00b7  run {run_id}", style=_DECK_MUTED)
    active_run = view.active_run
    if active_run is not None:
        line.append(
            f"  \u00b7  {_short(active_run.agent, 12 if compact else 38)}",
            style=_DECK_MUTED,
        )
    return line


def _no_active_run_text(view: QueueViewModel) -> Text:
    message = Text()
    if view.status == "waiting_window":
        message.append(
            "Waiting for the configured run window.", style=_DECK_YELLOW
        )
    elif view.status == "armed":
        message.append(
            "Queue armed. Start it with `waker queue run --repo <repo>`.",
            style=_DECK_CYAN,
        )
    elif view.status == "running" and not view.daemon_alive:
        message.append(
            "Queue state says running but the daemon is not alive. "
            "Run `waker queue status` / `resume` to reconcile.",
            style=f"bold {_DECK_RED}",
        )
    elif view.status == "running":
        message.append(
            "Queue is running; waiting for Waker to create the next run\u2026",
            style=_DECK_CYAN,
        )
    elif view.status in {"completed", "completed_with_errors", "failed", "stopped", "paused"}:
        message.append(
            "No active job. See `waker queue report --morning` or the night feed.",
            style=_DECK_MUTED,
        )
    else:
        message.append(
            "No active job. Prepare and arm the queue, then run it.",
            style=_DECK_MUTED,
        )
    return message


def _active_items(
    view: QueueViewModel, compact: bool, frame: int, fx: bool
) -> list[Any]:
    active_run = view.active_run
    if active_run is None:
        return [
            Panel(
                _no_active_run_text(view),
                title="[bold]ACTIVE JOB[/]",
                title_align="left",
                border_style=_DECK_BORDER,
                box=box.ROUNDED,
                padding=(0, 1),
            )
        ]
    items: list[Any] = []
    if not compact and active_run.goal:
        goal = Text()
        goal.append("Goal: ", style=f"bold {_DECK_MUTED}")
        goal.append(_short(active_run.goal, 98), style=_DECK_TEXT)
        items.append(goal)
    phase = _phase_line(active_run, compact)
    if phase is not None:
        items.append(phase)
    items.append(_deck_main(active_run, compact, frame, fx))
    items.append(_event_panel(active_run, compact))
    return items


def _footer(compact: bool) -> Text:
    line = Text()
    if compact:
        line.append(
            "Ctrl+C quit  \u00b7  read-only  \u00b7  "
            "pause/stop: waker queue pause|stop",
            style=_DECK_MUTED,
        )
    else:
        line.append(
            "Ctrl+C quit  \u00b7  read-only view  \u00b7  "
            "pause/stop: waker queue pause|stop  \u00b7  "
            "report: .waker/queue/report.md",
            style=_DECK_MUTED,
        )
    return line


def build_night_queue_deck(
    view: QueueViewModel,
    *,
    compact: bool = False,
    frame: int = 0,
    fx: bool = True,
    ladder_limit: int | None = None,
):
    """Render the All-Nighter deck using the same BeamPanel as Cyber-Deck."""

    items: list[Any] = [_header(view, compact)]
    if not compact:
        items.append(_ops_line(view))
    if compact:
        items.append(_ladder_summary(view))
    else:
        items.append(_ladder_panel(view, frame, ladder_limit))
        items.append(_feed_panel(view))
    items.append(_active_heading(view, compact))
    items.extend(_active_items(view, compact, frame, fx))
    items.append(_footer(compact))
    return BeamPanel(
        Group(*items),
        border_style=_border_style(view),
        beam=_beam_active(view, fx),
        frame=frame,
    )


def mini_queue_line(view: QueueViewModel) -> str:
    """One-line plain-text fallback for pipes, SSH and chatboxes."""

    parts = [f"waker queue {view.queue_id or '-'}", view.status.upper()]
    if view.pause_reason:
        parts.append(str(view.pause_reason))
    counts = view.counts
    parts.append(f"{view.done}/{view.total} jobs done")
    running = counts.get("running", 0)
    if running:
        parts.append(f"{running} running")
    armed = counts.get("armed", 0)
    if armed:
        parts.append(f"{armed} armed")
    failed = counts.get("failed", 0)
    if failed:
        parts.append(f"{failed} failed")
    parts.append(f"cost {_budget_text(view)}")
    active = view.active_job
    if active is not None:
        parts.append(f"job {active.id} {active.status}")
    return " \u00b7 ".join(parts)


def _queue_watch_window_pid(marker: Path) -> int:
    try:
        payload = json.loads(marker.read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            return int(payload.get("pid") or 0)
    except (OSError, TypeError, ValueError):
        return 0
    return 0


def _queue_watch_window_command(
    root: Path, no_fx: bool, hold: bool
) -> list[str]:
    command = [
        "cmd.exe",
        "/c",
        "start",
        "Waker All-Nighter",
        "/wait",
        sys.executable,
        "-m",
        "waker",
        "queue",
        "watch",
        "--repo",
        str(root),
    ]
    if no_fx:
        command.append("--no-fx")
    if hold:
        command.append("--hold")
    return command


def open_queue_watch_window(
    repo: str | Path,
    *,
    no_fx: bool = False,
    hold: bool = True,
) -> str:
    """Open the single All-Nighter window for a repo queue (Windows only).

    Returns ``"opened"``, ``"already_open"``, or ``"unavailable"``.
    One window covers the whole queue/night; jobs and sub-phases never open
    additional windows.
    """

    if sys.platform != "win32":
        return "unavailable"
    root = Path(repo).resolve()
    paths = queue_store.queue_paths(root)
    marker = paths.root / "watch.window"
    if marker.exists():
        pid = _queue_watch_window_pid(marker)
        if pid and winproc.pid_alive(pid):
            return "already_open"
        try:
            marker.unlink()
        except OSError:
            return "unavailable"
    try:
        paths.root.mkdir(parents=True, exist_ok=True)
        process = winproc.popen_visible(
            _queue_watch_window_command(root, no_fx, hold),
            cwd=str(root),
        )
    except OSError:
        return "unavailable"
    try:
        marker.write_text(
            json.dumps(
                {
                    "pid": int(getattr(process, "pid", 0) or 0),
                    "started": time.time(),
                }
            ),
            encoding="utf-8",
        )
    except OSError:
        return "unavailable"
    return "opened"


def watch_queue(
    repo: str | Path,
    interval: float = 1.0,
    *,
    no_fx: bool = False,
    mini: bool = False,
    hold: bool = False,
) -> None:
    """Live read-only All-Nighter deck, mirroring ``waker watch`` semantics."""

    from rich.console import Console
    from rich.live import Live

    root = Path(repo).resolve()
    view = QueueViewModel.from_repo(root)
    stdout_tty = bool(sys.stdout.isatty())
    if mini or not stdout_tty:
        print(mini_queue_line(view))
        return

    console = Console()
    compact = console.width < 100 or console.height < 34
    fx = fx_enabled(no_fx)

    def ladder_limit() -> int | None:
        if compact:
            return None
        return max(2, min(6, console.height - 25))

    def wait_for_enter() -> None:
        if not hold or not stdout_tty:
            return
        try:
            input("Press Enter to close...")
        except (EOFError, KeyboardInterrupt):
            pass

    def render_static(target: QueueViewModel, frame: int = 0) -> None:
        console.print(
            build_night_queue_deck(
                target,
                compact=compact,
                frame=frame,
                fx=fx,
                ladder_limit=ladder_limit(),
            )
        )

    live_state = view.status == "running" and view.daemon_alive
    if not live_state:
        render_static(view)
        wait_for_enter()
        return

    paths = queue_store.queue_paths(root)
    last_poll = 0.0
    frame = 0
    try:
        with Live(
            build_night_queue_deck(
                view,
                compact=compact,
                frame=frame,
                fx=fx,
                ladder_limit=ladder_limit(),
            ),
            console=console,
            refresh_per_second=10,
            transient=False,
            screen=True,
            vertical_overflow="ellipsis",
        ) as live:
            while True:
                if not paths.state_file.exists():
                    break
                now = time.monotonic()
                if now - last_poll >= max(0.2, interval):
                    try:
                        view = QueueViewModel.from_repo(root)
                    except (OSError, ValueError):
                        pass
                    last_poll = now
                frame += 1
                live.update(
                    build_night_queue_deck(
                        view,
                        compact=compact,
                        frame=frame,
                        fx=fx,
                        ladder_limit=ladder_limit(),
                    ),
                    refresh=True,
                )
                if view.status != "running" or not view.daemon_alive:
                    break
                time.sleep(0.1)
    except KeyboardInterrupt:
        pass

    if paths.state_file.exists():
        try:
            view = QueueViewModel.from_repo(root)
        except (OSError, ValueError):
            pass
    render_static(view, frame=frame)
    wait_for_enter()
