"""Renderers. The UI never computes state - it only draws the run truth."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from . import globs, winproc
from .models import PhaseSpec, Task
from .state import RunPaths, RunState, read_json
from .tui import quality_line

ICONS = {
    "done": "\u2705",
    "failed": "\U0001F534",
    "pending": "\u2b1c",
    "blocked": "\u23f8",
}

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
_FINDING_RE = re.compile(
    r"^(ERROR|WARNING)\s+([A-Z]+[0-9]+)\s+(.+?):(\d+)\s+-\s+(.*?)(?:\s+\|\s+Fix:\s+(.*))?$"
)
_DECK_BORDER = "#3b4261"
_DECK_TEXT = "#c0caf5"
_DECK_MUTED = "#565f89"
_DECK_BLUE = "#7aa2f7"
_DECK_CYAN = "#7dcfff"
_DECK_GREEN = "#9ece6a"
_DECK_MINT = "#73daca"
_DECK_RED = "#f7768e"
_DECK_YELLOW = "#e0af68"
_DECK_ORANGE = "#ff9e64"


def _grade_for_score(score: int) -> str:
    if score >= 90:
        return "A"
    if score >= 80:
        return "B"
    if score >= 70:
        return "C"
    if score >= 60:
        return "D"
    return "F"


def _short(value: str, limit: int) -> str:
    value = " ".join(value.split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def fx_enabled(no_fx: bool = False) -> bool:
    """FX are opt-out and automatically disabled on hostile terminals."""
    if no_fx:
        return False
    if "NO_COLOR" in os.environ:
        return False
    if any(os.environ.get(name) for name in ("SSH_CLIENT", "SSH_CONNECTION", "SSH_TTY")):
        return False
    return True


def mini_line(view: WakerViewModel) -> str:
    """One-line plain-text fallback for pipes, SSH and chatboxes."""
    status = view.state.status.upper()
    if view.state.diagnosis and view.state.diagnosis not in {"DONE", status}:
        status = f"{status}/{view.state.diagnosis}"
    return (
        f"waker {view.state.run_id} · {view.grade} {view.score}/100 · "
        f"{view.state.kicks}/{view.state.max_kicks} kicks · "
        f"{view.errors} err · {view.warnings} warn · {status}"
    )


def _watch_window_pid(marker: Path) -> int:
    try:
        payload = json.loads(marker.read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            return int(payload.get("pid") or 0)
    except (OSError, TypeError, ValueError):
        return 0
    return 0


def _watch_window_command(
    root: Path,
    resolved: str,
    no_fx: bool,
    hold: bool,
) -> list[str]:
    command = [
        "cmd.exe",
        "/c",
        "start",
        "Waker Cyber-Deck",
        "/wait",
        sys.executable,
        "-m",
        "waker",
        "watch",
        "--repo",
        str(root),
        "--run",
        str(resolved),
    ]
    if no_fx:
        command.append("--no-fx")
    if hold:
        command.append("--hold")
    return command


def open_watch_window(
    repo: str | Path,
    run_id: str | None = None,
    *,
    no_fx: bool = False,
    hold: bool = True,
) -> bool:
    """Open the Cyber-Deck in a separate Windows terminal, once per run.

    The marker stores the launcher PID, not a bare timestamp: a closed window
    can reopen immediately, while an actual live launcher still blocks
    duplicate windows.
    """
    if sys.platform != "win32":
        return False
    root = Path(repo).resolve()
    resolved = run_id
    if resolved is None:
        from .state import latest_run

        resolved = latest_run(root)
    if not resolved:
        return False
    paths = RunPaths(root, resolved)
    marker = paths.root / "watch.window"
    if marker.exists():
        pid = _watch_window_pid(marker)
        if pid and winproc.pid_alive(pid):
            return False
        try:
            marker.unlink()
        except OSError:
            return False
    paths.root.mkdir(parents=True, exist_ok=True)
    try:
        process = winproc.popen_visible(
            _watch_window_command(root, resolved, no_fx, hold),
            cwd=str(root),
        )
    except OSError:
        return False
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
        return False
    return True


@dataclass(frozen=True)
class DeckFinding:
    severity: str
    rule: str
    path: str
    line: int
    message: str
    suggestion: str = ""


@dataclass
class TaskView:
    id: str
    desc: str
    status: str
    percent: int
    grade: str | None
    errors: int
    warnings: int
    files: list[str] = field(default_factory=list)
    diffs: list[tuple[str, int, int]] = field(default_factory=list)
    scope: list[str] = field(default_factory=list)
    verify: str = "—"
    added: int = 0
    deleted: int = 0
    message: str = ""


@dataclass(frozen=True)
class DeckEvent:
    timestamp: str
    label: str
    message: str


@dataclass
class WakerViewModel:
    """Pure read model for the Cyber-Deck terminal UI.

    This deliberately does not run the gate or modify the run. It reads the
    same ledger/events/run files as every other UI surface, then derives a
    compact view model. Waker is still the source of truth.
    """

    state: RunState
    ledger: dict[str, Any]
    paths: RunPaths | None = None
    tasks: list[TaskView] = field(default_factory=list)
    events: list[DeckEvent] = field(default_factory=list)
    kick_log: list[str] = field(default_factory=list)
    fail_log: list[str] = field(default_factory=list)
    anti_slop: list[DeckFinding] = field(default_factory=list)
    agent: str = ""
    goal: str = ""
    quality: dict[str, Any] = field(default_factory=dict)
    out_of_scope: list[str] = field(default_factory=list)
    changed_files: list[str] = field(default_factory=list)
    phase_id: str | None = None
    phase_name: str = ""
    phase_index: int = 0
    phase_total: int = 0
    phase_elapsed: float = 0.0
    phase_budget: float | None = None
    phase_status: str = ""
    phase_remaining: float | None = None
    phase_timeout_reason: str = ""
    phase_completed: list[str] = field(default_factory=list)

    @property
    def done(self) -> int:
        return sum(1 for task in self.tasks if task.status == "done")

    @property
    def total(self) -> int:
        return len(self.tasks)

    @property
    def score(self) -> int:
        return int(self.quality.get("score", 100))

    @property
    def grade(self) -> str:
        return str(self.quality.get("grade") or _grade_for_score(self.score))

    @property
    def errors(self) -> int:
        return int(self.quality.get("errors", 0))

    @property
    def warnings(self) -> int:
        return int(self.quality.get("warnings", 0))

    @property
    def phase_percent(self) -> float:
        if not self.phase_budget or self.phase_budget <= 0:
            return 0.0
        return min(100.0, max(0.0, self.phase_elapsed / self.phase_budget * 100))

    @classmethod
    def from_paths(cls, paths: RunPaths) -> "WakerViewModel":
        state = RunState.load(paths.state)
        ledger = read_json(paths.ledger) if paths.ledger.exists() else {"tasks": {}}
        return cls.from_state(state, ledger, paths)

    @classmethod
    def from_state(
        cls,
        state: RunState,
        ledger: dict[str, Any],
        paths: RunPaths | None = None,
    ) -> "WakerViewModel":
        repo = Path(state.repo)
        quality = dict(ledger.get("quality") or {})
        result_payload = _read_latest_result(paths)
        findings = _findings_from_payload(result_payload)
        task_objects = state.task_objects()
        changed, diff_stats, additions, deletions = _git_changes(
            repo, state.baseline_commit
        )
        tasks = [
            _task_view(task, ledger, changed, findings, diff_stats)
            for task in task_objects
        ]
        kick_log, events = _event_views(paths)
        test = ledger.get("test") or {}
        fail_log = [str(item) for item in test.get("failed") or []][:5]
        out_of_scope = _out_of_scope(result_payload, task_objects, changed)
        _quality_view(quality, findings)
        phase_fields = _phase_view_fields(phase_snapshot(state, ledger))
        return cls(
            state=state,
            ledger=ledger,
            paths=paths,
            tasks=tasks,
            events=events[-5:],
            kick_log=kick_log[-5:],
            fail_log=fail_log,
            anti_slop=findings[-12:],
            agent=_agent_label(state),
            goal=_goal(state, task_objects),
            quality=quality,
            out_of_scope=out_of_scope,
            changed_files=changed,
            **phase_fields,
        )


def _task_quality(
    task_findings: list[DeckFinding],
) -> tuple[int, int, str | None]:
    errors = sum(1 for item in task_findings if item.severity == "ERROR")
    warnings = sum(
        1 for item in task_findings if item.severity == "WARNING"
    )
    if not task_findings:
        return errors, warnings, None
    score = max(0, 100 - 10 * errors - 3 * warnings)
    return errors, warnings, _grade_for_score(score)


def _task_percent(
    status: str,
    evidence: dict[str, Any],
    scoped: list[str],
    files: list[str],
) -> int:
    if status == "done" or evidence.get("gate") == "pass":
        return 100
    return 50 if scoped or files else 0


def _task_diff(
    scoped: list[str],
    diff_stats: dict[str, tuple[int, int]],
) -> tuple[int, int, list[tuple[str, int, int]]]:
    added = sum(diff_stats.get(path, (0, 0))[0] for path in scoped)
    deleted = sum(diff_stats.get(path, (0, 0))[1] for path in scoped)
    diffs = [
        (path, *diff_stats.get(path, (0, 0)))
        for path in scoped
        if path in diff_stats
    ]
    return added, deleted, diffs


def _task_view(
    task,
    ledger: dict[str, Any],
    changed: list[str],
    findings: list[DeckFinding],
    diff_stats: dict[str, tuple[int, int]],
) -> TaskView:
    record = ledger.get("tasks", {}).get(task.id, {})
    status = str(record.get("status", "pending"))
    evidence = record.get("evidence") or {}
    files = [str(item) for item in evidence.get("files") or []]
    scoped = [
        path
        for path in changed
        if task.scope and globs.matches_any(path, task.scope)
    ]
    task_findings = [
        finding
        for finding in findings
        if task.scope and globs.matches_any(finding.path, task.scope)
    ]
    task_errors, task_warnings, task_grade = _task_quality(task_findings)
    percent = _task_percent(status, evidence, scoped, files)
    added, deleted, diffs = _task_diff(scoped, diff_stats)
    return TaskView(
        id=task.id,
        desc=task.desc,
        status=status,
        percent=percent,
        grade=task_grade,
        errors=task_errors,
        warnings=task_warnings,
        files=list(dict.fromkeys([*scoped, *files]))[:12],
        diffs=diffs[:12],
        scope=list(task.scope),
        verify=str(evidence.get("gate") or "\u2014"),
        added=added,
        deleted=deleted,
        message=str(evidence.get("message") or ""),
    )


def _event_views(
    paths: RunPaths | None,
) -> tuple[list[str], list[DeckEvent]]:
    kick_log: list[str] = []
    events: list[DeckEvent] = []
    for item in _read_events(paths):
        kind = str(item.get("t", ""))
        timestamp = _event_time(item.get("ts"))
        if kind == "diagnose":
            label = str(item.get("label", "?"))
            kick_log.append(f"kick {item.get('kick', '?')} {label}")
            events.append(
                DeckEvent(timestamp, label, f"kick {item.get('kick', '?')}")
            )
        elif kind in {"slop_revert", "slop_abort"}:
            events.append(DeckEvent(timestamp, kind.upper(), "anti-slop policy"))
        elif kind == "terminal":
            label = str(item.get("diagnosis", "TERMINAL"))
            if events and events[-1].label == label:
                continue
            events.append(
                DeckEvent(timestamp, label, str(item.get("status", "")))
            )
    return kick_log, events


def _quality_view(
    quality: dict[str, Any],
    findings: list[DeckFinding],
) -> None:
    quality.setdefault("score", _score_from_findings(findings))
    quality.setdefault("grade", _grade_for_score(int(quality["score"])))
    quality.setdefault(
        "errors", sum(1 for finding in findings if finding.severity == "ERROR")
    )
    quality.setdefault(
        "warnings",
        sum(1 for finding in findings if finding.severity == "WARNING"),
    )


def _out_of_scope(
    result_payload: dict,
    task_objects: list,
    changed: list[str],
) -> list[str]:
    out_of_scope = [
        str(path) for path in result_payload.get("unscoped") or []
    ]
    if result_payload or not task_objects:
        return out_of_scope
    return [
        path
        for path in changed
        if not any(
            task.scope and globs.matches_any(path, task.scope)
            for task in task_objects
        )
    ]


def _phase_view_fields(
    phase: dict[str, Any] | None,
) -> dict[str, Any]:
    if phase is None:
        return {
            "phase_id": None,
            "phase_name": "",
            "phase_index": 0,
            "phase_total": 0,
            "phase_budget": None,
            "phase_elapsed": 0.0,
            "phase_status": "",
            "phase_remaining": None,
            "phase_timeout_reason": "",
            "phase_completed": [],
        }
    return {
        "phase_id": str(phase["id"]),
        "phase_name": str(phase["name"]),
        "phase_index": int(phase["index"]),
        "phase_total": int(phase["total"]),
        "phase_budget": phase["budget"],
        "phase_elapsed": float(phase["elapsed"]),
        "phase_status": str(phase["status"]),
        "phase_remaining": phase["remaining"],
        "phase_timeout_reason": str(phase["timeout_reason"]),
        "phase_completed": [
            str(item["id"])
            for item in phase["phases"]
            if item["status"] == "completed"
        ],
    }




def _event_time(value: Any) -> str:
    if not value:
        return "--:--:--"
    try:
        return datetime.fromisoformat(str(value)).strftime("%H:%M:%S")
    except ValueError:
        return str(value)[-8:]


def _agent_label(state: RunState) -> str:
    adapter = (state.adapter or "generic").lower()
    names = {
        "opencode": "OpenCode",
        "claude": "Claude",
        "generic": "Generic",
        "pty": "PTY",
    }
    name = names.get(adapter, state.adapter or "generic")
    model = state.model
    if not model and ":" in state.agent_command:
        model = state.agent_command.split(":", 1)[1]
    return f"{name} · {model}" if model else name


def _goal(state: RunState, tasks: list[Task]) -> str:
    prompt = " ".join((state.prompt or "").split())
    if prompt:
        return _short(prompt, 90)
    if tasks:
        return _short(tasks[0].desc, 90)
    return "(no goal recorded)"


def _score_from_findings(findings: list[DeckFinding]) -> int:
    errors = sum(1 for item in findings if item.severity == "ERROR")
    warnings = sum(1 for item in findings if item.severity == "WARNING")
    return max(0, 100 - errors * 10 - warnings * 3)


def _read_events(paths: RunPaths | None) -> list[dict[str, Any]]:
    if paths is None or not paths.events.exists():
        return []
    result: list[dict[str, Any]] = []
    try:
        for line in paths.events.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                result.append(item)
    except OSError:
        return []
    return result


def _read_latest_result(paths: RunPaths | None) -> dict[str, Any]:
    if paths is None:
        return {}
    candidates = sorted(
        paths.root.glob("kick-*/result.json"),
        key=lambda path: path.stat().st_mtime,
    )
    if not candidates:
        return {}
    try:
        payload = read_json(candidates[-1])
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _findings_from_payload(payload: dict[str, Any]) -> list[DeckFinding]:
    raw = (payload.get("slop") or {}).get("findings") or []
    findings: list[DeckFinding] = []
    for line in raw:
        match = _FINDING_RE.match(str(line))
        if not match:
            continue
        severity, rule, path, number, message, suggestion = match.groups()
        findings.append(
            DeckFinding(
                severity=severity,
                rule=rule,
                path=path,
                line=int(number),
                message=message.strip(),
                suggestion=(suggestion or "").strip(),
            )
        )
    return findings


def _git_changes(
    repo: Path,
    baseline: str,
) -> tuple[list[str], dict[str, tuple[int, int]], int, int]:
    """Read real numstat data; failures are non-fatal for the UI."""
    if not baseline:
        return [], {}, 0, 0
    try:
        result = winproc.run(
            ["git", "-C", str(repo), "diff", "--numstat", baseline, "--"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return [], {}, 0, 0
    if result.returncode != 0:
        return [], {}, 0, 0
    changed: list[str] = []
    stats: dict[str, tuple[int, int]] = {}
    total_added = total_deleted = 0
    for line in result.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        added, deleted, path = parts[0], parts[1], parts[2]
        if added == "-" or deleted == "-":
            continue
        try:
            additions, removals = int(added), int(deleted)
        except ValueError:
            continue
        path = globs.normalize(path)
        changed.append(path)
        stats[path] = (additions, removals)
        total_added += additions
        total_deleted += removals
    return changed, stats, total_added, total_deleted


def progress_bar(done: int, total: int, width: int = 16) -> str:
    if total <= 0:
        return "\u2591" * width
    filled = int(round(width * done / total))
    filled = max(0, min(width, filled))
    return "\u2588" * filled + "\u2591" * (width - filled)


def fmt_duration(seconds: float) -> str:
    seconds = int(max(0, seconds))
    minutes, sec = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h{minutes:02d}m"
    return f"{minutes:02d}:{sec:02d}"


def fmt_clock(seconds: float) -> str:
    """Render H:MM:SS for the phase budget line."""
    seconds = int(max(0, seconds))
    minutes, sec = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{sec:02d}"


def _all_task_objects(state: RunState) -> list[Task]:
    """Work tasks plus constraints, which also live in ledger phases."""
    tasks = state.task_objects()
    for item in getattr(state, "constraints", []) or []:
        if isinstance(item, dict):
            try:
                tasks.append(Task.from_dict(item))
            except (TypeError, ValueError):
                continue
    return tasks


def _phase_specs(state: RunState) -> list[PhaseSpec]:
    specs: list[PhaseSpec] = []
    for item in getattr(state, "phases", []) or []:
        if isinstance(item, dict):
            try:
                specs.append(PhaseSpec.from_dict(item))
            except (TypeError, ValueError):
                continue
    return specs


def _current_phase_id(
    specs: list[PhaseSpec],
    tasks: list[Task],
    records: dict[str, Any],
    state_phase_id: str | None,
    state_phase_status: str,
) -> str:
    # Match the engine: first phase with unfinished work, otherwise the last.
    for spec in specs:
        task_ids = [task.id for task in tasks if task.phase == spec.id]
        if task_ids and any(
            records.get(task_id, {}).get("status") != "done"
            for task_id in task_ids
        ):
            return spec.id
    if state_phase_id in {spec.id for spec in specs} and state_phase_status == "timeout":
        return state_phase_id
    return specs[-1].id


def _phase_status(
    spec_id: str,
    phase_tasks: list[Task],
    records: dict[str, Any],
    stored_statuses: dict[str, str],
    current_id: str,
    state_phase_id: str | None,
    state_phase_status: str,
    state_status: str,
) -> str:
    status = stored_statuses.get(spec_id)
    if status:
        return status
    if spec_id == current_id:
        if state_phase_id == spec_id and state_phase_status:
            return state_phase_status
        if state_status == "DONE":
            return "completed"
        return "running" if state_status == "running" else "pending"
    if phase_tasks and all(
        records.get(task.id, {}).get("status") == "done"
        for task in phase_tasks
    ):
        return "completed"
    return "pending"


def _phase_entry(
    spec: PhaseSpec,
    index: int,
    total: int,
    tasks: list[Task],
    records: dict[str, Any],
    stored_statuses: dict[str, str],
    current_id: str,
    state: RunState,
) -> dict[str, Any]:
    state_phase_id = getattr(state, "phase_id", None)
    state_phase_status = str(getattr(state, "phase_status", "") or "")
    phase_tasks = [task for task in tasks if task.phase == spec.id]
    passed = [
        task.id
        for task in phase_tasks
        if records.get(task.id, {}).get("status") == "done"
    ]
    pending = [task.id for task in phase_tasks if task.id not in passed]
    status = _phase_status(
        spec.id,
        phase_tasks,
        records,
        stored_statuses,
        current_id,
        state_phase_id,
        state_phase_status,
        state.status,
    )
    elapsed = state.phase_elapsed_for(spec.id)
    if total == 1 and state.phase_id is None and elapsed == 0:
        elapsed = state.elapsed
    try:
        budget = spec.budget_seconds
    except (TypeError, ValueError):
        budget = None
    return {
        "id": spec.id,
        "name": spec.name or spec.id,
        "index": index,
        "total": total,
        "status": status,
        "elapsed": round(elapsed, 3),
        "budget": round(budget, 3) if budget is not None else None,
        "remaining": (
            round(max(0.0, budget - elapsed), 3)
            if budget is not None
            else None
        ),
        "passed": passed,
        "pending": pending,
    }


def _phase_timeout_reason(state: RunState, status: str) -> str:
    if status != "timeout":
        return ""
    return str(getattr(state, "phase_timeout_reason", "") or "")


def phase_snapshot(state: RunState, ledger: dict[str, Any]) -> dict[str, Any] | None:
    """Return all-phase truth for report/status/UI consumers."""
    specs = _phase_specs(state)
    if not specs:
        return None
    tasks = _all_task_objects(state)
    records = ledger.get("tasks", {})
    state_phase_id = getattr(state, "phase_id", None)
    state_phase_status = str(getattr(state, "phase_status", "") or "")
    current_id = _current_phase_id(
        specs,
        tasks,
        records,
        state_phase_id,
        state_phase_status,
    )
    stored_statuses = dict(getattr(state, "phase_statuses", {}) or {})
    phases = [
        _phase_entry(
            spec,
            index,
            len(specs),
            tasks,
            records,
            stored_statuses,
            current_id,
            state,
        )
        for index, spec in enumerate(specs, start=1)
    ]
    selected = next(item for item in phases if item["id"] == current_id)
    return {
        **selected,
        "timeout_reason": _phase_timeout_reason(state, str(selected["status"])),
        "phases": phases,
    }


def _phase_color(percent: float, status: str | None = None) -> str:
    if status == "timeout":
        return _DECK_RED
    if percent >= 95:
        return _DECK_RED
    if percent >= 80:
        return _DECK_YELLOW
    return _DECK_GREEN


def _task_rows(state: RunState, ledger: dict[str, Any]) -> list[list[str]]:
    rows: list[list[str]] = []
    for task in state.task_objects():
        record = ledger.get("tasks", {}).get(task.id, {})
        status = record.get("status", "pending")
        evidence = record.get("evidence") or {}
        files = evidence.get("files") or []
        if files:
            shown = ", ".join(files[:2])
            if len(files) > 2:
                shown += f" (+{len(files) - 2})"
        else:
            shown = "\u2014 no diff yet"
        gate = evidence.get("gate") or ("\u2014" if status == "pending" else status)
        if evidence.get("message") and status != "done":
            gate = f"{gate} \u00b7 {evidence['message']}"
        rows.append([ICONS.get(status, "\u2b1c"), task.id, task.desc, shown, gate])
    return rows


def _phase_table_lines(phase: dict[str, Any]) -> list[str]:
    lines = ["", "| Phase | Status | Elapsed / Budget | Passed | Pending |",
             "|---|---|---|---|---|"]
    for item in phase["phases"]:
        budget = (
            fmt_clock(float(item["budget"]))
            if item["budget"] is not None
            else "\u2014"
        )
        time_text = f"{fmt_clock(float(item['elapsed']))} / {budget}"
        passed = ", ".join(item["passed"]) or "\u2014"
        pending = ", ".join(item["pending"]) or "\u2014"
        lines.append(
            f"| {item['id']} {_short(str(item['name']), 22)} | "
            f"{item['status']} | {time_text} | "
            f"{_short(passed, 18)} | {_short(pending, 18)} |"
        )
    return lines


def _phase_markdown_lines(phase: dict[str, Any]) -> list[str]:
    lines = [
        "",
        f"**Phase {phase['index']}/{phase['total']} \u00b7 {phase['name']} "
        f"\u00b7 {phase['status'].upper()}**",
    ]
    if phase["budget"] is not None:
        lines.append(
            f"budget: {fmt_clock(phase['elapsed'])} / {fmt_clock(phase['budget'])} "
            f"\u00b7 left {fmt_clock(phase['remaining'])}"
        )
    lines.append(
        f"passed: {', '.join(phase['passed']) or 'none'} \u00b7 "
        f"pending: {', '.join(phase['pending']) or 'none'}"
    )
    if phase["timeout_reason"]:
        lines.append(f"reason: {phase['timeout_reason']}")
    lines.extend(_phase_table_lines(phase))
    return lines


def _test_label(test_exit: int | None) -> str:
    if test_exit is None:
        return "\u2014"
    return "\u2705 PASS" if test_exit == 0 else "\u274c FAIL"


def _hidden_markdown_lines(hidden: dict[str, Any]) -> list[str]:
    if not hidden:
        return []
    summary = "  ".join(
        f"{name}: {record.get('passed', 0)}/{record.get('total', 0)}"
        for name, record in hidden.items()
    )
    return [f"hidden: {summary}"]


def _failure_markdown_lines(failures: list[str]) -> list[str]:
    if not failures:
        return []
    return ["", "Latest test failures:", *(f"- {failure}" for failure in failures[:5])]


def _final_markdown_lines(state: RunState) -> list[str]:
    if not state.diagnosis:
        return []
    return ["", f"Final diagnosis: **{state.diagnosis}** \u00b7 status: `{state.status}`"]


def render_markdown(state: RunState, ledger: dict[str, Any]) -> str:
    tasks = state.task_objects()
    task_ids = {task.id for task in tasks}
    total = len(tasks)
    done = len(
        [
            1
            for task_id, rec in ledger.get("tasks", {}).items()
            if task_id in task_ids and rec.get("status") == "done"
        ]
    )
    percent = int(round(100 * done / total)) if total else 0
    test = ledger.get("test", {})
    test_exit = test.get("exit_code")
    test_label = _test_label(test_exit)

    lines = [
        f"**waker \u00b7 run {state.run_id} \u00b7 {done}/{total} \u2014 {percent}%**",
        f"`{progress_bar(done, total)}`  \u23f1 {fmt_duration(state.elapsed)}  "
        f"\U0001F501 {state.kicks}/{state.max_kicks}  \U0001F9EA {test_label}"
        + (f"  \U0001F4B0 ${state.cost_usd:.4f}" if state.cost_usd else ""),
        f"timeouts: turn {fmt_duration(getattr(state, 'turn_timeout', 900.0))} \u00b7 "
        f"wall {fmt_duration(getattr(state, 'max_wall_clock', 5400.0))} \u00b7 "
        f"verify {fmt_duration(getattr(state, 'verify_timeout', 300.0))} \u00b7 "
        f"freeze {fmt_duration(getattr(state, 'freeze_after', 300.0))}",
    ]
    if ledger.get("quality"):
        lines.append(quality_line(ledger))
    phase = phase_snapshot(state, ledger)
    if phase:
        lines.extend(_phase_markdown_lines(phase))
    hidden = ledger.get("hidden") or {}
    lines.extend(_hidden_markdown_lines(hidden))
    lines.extend(["", "|   | Task | Work | Evidence | Gate |",
                  "|---|------|------|-----------|------|"])
    for icon, task_id, desc, evidence, gate in _task_rows(state, ledger):
        lines.append(f"| {icon} | {task_id} | {desc} | {evidence} | {gate} |")
    lines.extend(_failure_markdown_lines(test.get("failed") or []))
    lines.extend(_final_markdown_lines(state))
    return "\n".join(lines)


def build_rich(state: RunState, ledger: dict[str, Any]):
    """Return a Rich renderable (imported lazily so the dep stays optional)."""
    from rich import box
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text

    tasks = state.task_objects()
    task_ids = {task.id for task in tasks}
    total = len(tasks)
    done = len(
        [
            1
            for task_id, rec in ledger.get("tasks", {}).items()
            if task_id in task_ids and rec.get("status") == "done"
        ]
    )
    percent = int(round(100 * done / total)) if total else 0

    table = Table(box=box.SIMPLE_HEAD, expand=True)
    table.add_column("", width=2)
    table.add_column("Task", width=6)
    table.add_column("Work", overflow="fold")
    table.add_column("Evidence", overflow="fold")
    table.add_column("Gate", width=18)
    for icon, task_id, desc, evidence, gate in _task_rows(state, ledger):
        table.add_row(icon, task_id, desc, evidence, gate)

    test = ledger.get("test", {})
    test_exit = test.get("exit_code")
    test_label = "\u2014" if test_exit is None else ("PASS" if test_exit == 0 else "FAIL")
    header = Text(
        f"{progress_bar(done, total, 22)}  {done}/{total} \u00b7 {percent}%   "
        f"kick {state.kicks}/{state.max_kicks}   test {test_label}",
        style="bold",
    )
    body = Table.grid(padding=(0, 1))
    body.add_row(header)
    if ledger.get("quality"):
        body.add_row(Text(quality_line(ledger), style="bold green" if not ledger["quality"].get("errors") else "bold red"))
    hidden = ledger.get("hidden") or {}
    if hidden:
        summary = "  ".join(
            f"{name}: {record.get('passed', 0)}/{record.get('total', 0)}"
            for name, record in hidden.items()
        )
        body.add_row(Text(f"hidden: {summary}", style="cyan"))
    body.add_row(table)
    if state.diagnosis:
        body.add_row(Text(f"diagnosis: {state.diagnosis}", style="yellow"))
    return Panel(body, title=f"waker \u00b7 run {state.run_id}", border_style="cyan")


def _deck_bar(score: int, width: int = 10, *, frame: int = 0, fx: bool = True) -> Any:
    from rich.text import Text

    filled = int(round(width * max(0, min(100, score)) / 100))
    bar = Text()
    for index in range(width):
        if index < filled:
            style = _DECK_BLUE if score >= 70 else _DECK_YELLOW
            if fx and filled and index == frame % filled:
                style = f"bold {_DECK_CYAN}"
            bar.append("▰", style=style)
        else:
            bar.append("▱", style=_DECK_BORDER)
    return bar


def _deck_rule_counts(view: WakerViewModel) -> list[tuple[str, int]]:
    counts: dict[str, int] = {}
    for finding in view.anti_slop:
        counts[finding.rule] = counts.get(finding.rule, 0) + 1
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


from .ui_deck import BeamPanel, build_cyber_deck


def load_latest(repo: str | Path) -> tuple[RunState, dict[str, Any], RunPaths]:
    from .state import latest_run

    run_id = latest_run(repo)
    if not run_id:
        raise FileNotFoundError("no runs in .waker/runs")
    paths = RunPaths(repo, run_id)
    state = RunState.load(paths.state)
    ledger = read_json(paths.ledger) if paths.ledger.exists() else {"tasks": {}}
    return state, ledger, paths


def watch(
    repo: str | Path,
    run_id: str | None = None,
    interval: float = 1.0,
    *,
    no_fx: bool = False,
    mini: bool = False,
    hold: bool = False,
) -> None:
    from rich.console import Console
    from rich.live import Live

    paths = RunPaths(repo, run_id) if run_id else load_latest(repo)[2]
    view = WakerViewModel.from_paths(paths)
    stdout_tty = bool(sys.stdout.isatty())
    if mini or not stdout_tty:
        print(mini_line(view))
        return

    console = Console()
    compact = console.width < 100 or console.height < 24
    fx = fx_enabled(no_fx)

    def wait_for_enter() -> None:
        if not hold or not stdout_tty:
            return
        try:
            input("Press Enter to close...")
        except (EOFError, KeyboardInterrupt):
            pass

    def render_static(target: WakerViewModel, frame: int = 0) -> None:
        # No alternate screen here. This is the path that keeps a completed
        # deck visible after watch exits.
        console.print(build_cyber_deck(target, compact=compact, frame=frame, fx=fx))

    # A completed/failed run is not a live view. Print it once in the normal
    # terminal buffer and return; using Live(screen=True) would erase it.
    if view.state.status != "running":
        render_static(view)
        wait_for_enter()
        return

    last_poll = 0.0
    frame = 0
    try:
        with Live(
            build_cyber_deck(view, compact=compact, frame=frame, fx=fx),
            console=console,
            refresh_per_second=10,
            transient=False,
            screen=True,
            vertical_overflow="ellipsis",
        ) as live:
            while True:
                if not paths.state.exists():
                    break
                now = time.monotonic()
                if now - last_poll >= max(0.2, interval):
                    view = WakerViewModel.from_paths(paths)
                    last_poll = now
                frame += 1
                live.update(
                    build_cyber_deck(view, compact=compact, frame=frame, fx=fx),
                    refresh=True,
                )
                if view.state.status != "running":
                    break
                time.sleep(0.1)
    except KeyboardInterrupt:
        pass

    # Live(screen=True) restores/clears the alternate screen on exit. Render
    # the final frame in the normal buffer so the last state survives.
    if paths.state.exists():
        render_static(WakerViewModel.from_paths(paths), frame=frame)
    wait_for_enter()
