"""Cyber-Deck renderers and beam panel."""

from __future__ import annotations

from typing import Any

from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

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
    _deck_bar,
    _deck_rule_counts,
    _phase_color,
    WakerViewModel,
    _short,
    fmt_clock,
    fmt_duration,
)


class BeamPanel:
    """Rounded panel with an animated electric laser border beam.

    Rich's Panel applies one style to the whole border. This renderable
    keeps the child layout intact while styling an intense electric laser beam
    traveling smoothly along the entire 2D perimeter of the panel
    (top -> right -> bottom -> left) with a glowing comet gradient.
    """

    def __init__(
        self,
        renderable: Any,
        *,
        border_style: str = _DECK_BORDER,
        beam: bool = False,
        frame: int = 0,
    ) -> None:
        self.renderable = renderable
        self.border_style = border_style
        self.beam = beam
        self.frame = frame

    def _beam_style(self, p: int, P: int, phase: int) -> str:
        if not self.beam:
            return self.border_style
        # Forward-only comet tail: the beam never glows ahead of its head.
        behind = (phase - p) % P
        if behind == 0:
            return "bold white on #00ffff"  # 1-cell lightning head
        if behind == 1:
            return "bold #ffffff"  # blinding core
        if behind <= 3:
            return "bold #00ffff"  # neon cyan
        if behind <= 6:
            return "bold #7dcfff"  # Tokyo cyan
        if behind <= 9:
            return "#7aa2f7"  # electric blue
        if behind <= 12:
            return "#3d59a1"  # fading comet tail
        return self.border_style

    def __rich_console__(self, console: Any, options: Any):
        from rich.text import Text

        width = max(20, options.max_width)
        inner = max(1, width - 2)
        child_options = options.update(width=inner)
        lines = console.render_lines(self.renderable, child_options, pad=True)
        if not lines:
            lines = [[]]

        H = len(lines)
        P = max(1, 2 * (width + H))
        phase = (self.frame * 2) % P

        # 1. Top row: p travels 0 .. width - 1
        top = Text("╭", style=self._beam_style(0, P, phase))
        for index in range(inner):
            p = index + 1
            top.append("─", style=self._beam_style(p, P, phase))
        top.append("╮", style=self._beam_style(width - 1, P, phase))
        yield top

        # 2. Body rows: left wall travels UP (P - 1 - y), right wall travels DOWN (width + y)
        for y, row in enumerate(lines):
            p_left = P - 1 - y
            p_right = width + y
            left = Text("│", style=self._beam_style(p_left, P, phase))
            body = Text()
            for segment in row:
                text = getattr(segment, "text", "")
                if not text:
                    continue
                body.append(text, style=getattr(segment, "style", None))
            if body.cell_len < inner:
                body.append(" " * (inner - body.cell_len))
            left.append_text(body)
            left.append("│", style=self._beam_style(p_right, P, phase))
            yield left

        # 3. Bottom row: travels right to left
        p_bot_left = 2 * width + H - 1
        p_bot_right = width + H
        bottom = Text("╰", style=self._beam_style(p_bot_left, P, phase))
        for index in range(inner):
            x = index + 1
            p = width + H + (width - 1 - x)
            bottom.append("─", style=self._beam_style(p, P, phase))
        bottom.append("╯", style=self._beam_style(p_bot_right, P, phase))
        yield bottom


def _task_panel(view, frame: int) -> Panel:
    table = Table.grid(expand=True, padding=(0, 1))
    table.add_column(width=2)
    table.add_column(ratio=1)
    table.add_column(width=6, justify="right")
    table.add_column(width=8, justify="right")
    table.add_column(width=13, justify="right")
    if not view.tasks:
        table.add_row("○", Text("No tasks in contract", style=_DECK_MUTED), "")
    for task in view.tasks:
        if task.status == "done":
            icon = "✓"
            color = _DECK_MINT
        elif task.status == "failed":
            icon = "✖"
            color = _DECK_RED
        elif task.status == "blocked":
            icon = "⏸"
            color = _DECK_YELLOW
        else:
            icon = SPINNER[frame % len(SPINNER)]
            color = _DECK_BLUE
        grade = task.grade or "—"
        warn = f"{task.errors}err · {task.warnings}warn"
        label = Text(
            f"{task.id}  {_short(task.desc, 34)}", style=_DECK_TEXT
        )
        if task.diffs:
            path, added, deleted = max(task.diffs, key=lambda item: item[1])
            label.append(
                f"\n   {path.rsplit('/', 1)[-1]} +{added} -{deleted}"
                f" · {len(task.diffs)} files",
                style=_DECK_MUTED,
            )
        elif task.files:
            label.append(
                f"\n   {len(task.files)} files · +{task.added} -{task.deleted}",
                style=_DECK_MUTED,
            )
        table.add_row(
            Text(icon, style=f"bold {color}"),
            label,
            Text(f"{task.percent}%", style=_DECK_GREEN if task.percent == 100 else _DECK_YELLOW),
            Text(grade, style=_DECK_MUTED),
            Text(warn, style=_DECK_YELLOW if task.warnings else _DECK_MUTED),
        )
    return Panel(
        table,
        title="[bold]PIPELINE TASKS[/]",
        title_align="left",
        border_style=_DECK_BORDER,
        box=box.ROUNDED,
        padding=(0, 1),
    )



def _test_telemetry(test: dict) -> tuple[str, str]:
    exit_code = test.get("exit_code")
    if exit_code is None:
        return "\u2014", _DECK_MUTED
    if exit_code == 0:
        return f"PASS \u00b7 exit {exit_code}", _DECK_GREEN
    return f"FAIL \u00b7 exit {exit_code}", _DECK_RED


def _state_telemetry(view) -> tuple[str, str]:
    if view.state.status == "DONE":
        return "DONE", _DECK_GREEN
    if view.state.diagnosis == "SLOP":
        return "SLOP", _DECK_RED
    return view.state.status.upper(), _DECK_BLUE


def _cleanliness_text(view, frame: int, fx: bool) -> Text:
    style = (
        _DECK_GREEN
        if view.score >= 90
        else _DECK_YELLOW
        if view.score >= 70
        else _DECK_RED
    )
    quality = Text()
    quality.append_text(_deck_bar(view.score, frame=frame, fx=fx))
    quality.append(f"  {view.score}/100 [{view.grade}]", style=f"bold {style}")
    return quality


def _scope_text(view, compact: bool) -> Text | None:
    if view.out_of_scope:
        return Text(
            f"{len(view.out_of_scope)} out-of-scope", style=_DECK_RED
        )
    return None if compact else Text("0 out-of-scope", style=_DECK_GREEN)


def _compact_rules(rules: list[tuple[str, int]]) -> Text:
    summary = " \u00b7 ".join(
        f"{rule} x{count}" for rule, count in rules[:3]
    ) or "clean"
    return Text(
        f"ANTI-SLOP  {summary}",
        style=_DECK_YELLOW if rules else _DECK_GREEN,
    )


def _wide_rules(rules: list[tuple[str, int]]) -> Group:
    rule_text = Text()
    if rules:
        for index, (rule, count) in enumerate(rules[:4]):
            prefix = "\u25b8" if index < min(3, len(rules) - 1) else "\u2514"
            rule_text.append(
                f"{prefix} {rule}  x{count}\n", style=_DECK_YELLOW
            )
    else:
        rule_text.append("clean", style=_DECK_GREEN)
    return Group(
        Text("ANTI-SLOP SHIELD", style=f"bold {_DECK_MUTED}"), rule_text
    )


def _anti_slop_text(view, compact: bool):
    rules = _deck_rule_counts(view)
    return _compact_rules(rules) if compact else _wide_rules(rules)


def _telemetry_panel(view, compact: bool, frame: int, fx: bool) -> Panel:
    test_label, test_color = _test_telemetry(
        view.ledger.get("test") or {}
    )
    status, status_color = _state_telemetry(view)
    table = Table.grid(expand=True, padding=(0, 1))
    table.add_column(width=13)
    table.add_column(ratio=1)
    table.add_row(
        Text("CLEANLINESS", style=_DECK_MUTED),
        _cleanliness_text(view, frame, fx),
    )
    table.add_row(
        Text("KICKS", style=_DECK_MUTED),
        Text(
            f"{view.state.kicks}/{view.state.max_kicks}",
            style=_DECK_RED
            if view.state.diagnosis == "SLOP"
            else _DECK_GREEN,
        ),
    )
    table.add_row(
        Text("TEST SUITE", style=_DECK_MUTED),
        Text(test_label, style=f"bold {test_color}"),
    )
    table.add_row(
        Text("COST", style=_DECK_MUTED),
        Text(f"${view.state.cost_usd:.4f}", style=_DECK_ORANGE),
    )
    table.add_row(
        Text("STATUS", style=_DECK_MUTED),
        Text(status, style=f"bold {status_color}"),
    )
    scope = _scope_text(view, compact)
    if scope is not None:
        table.add_row(Text("SCOPE", style=_DECK_MUTED), scope)
    return Panel(
        Group(table, _anti_slop_text(view, compact)),
        title="[bold]WATCHDOG TELEMETRY[/]",
        title_align="left",
        border_style=_DECK_BORDER,
        box=box.ROUNDED,
        padding=(0, 1),
    )


def _event_panel(view, compact: bool) -> Panel:
    lines = Text()
    # Fixed row budget: wide shows 3 events; compact shows 2. One row is
    # reserved for the fail log so warnings can never push the footer off-screen.
    limit = 2 if compact else 3
    events = view.events[-limit:]
    if view.fail_log:
        events = events[-(limit - 1):] if limit > 1 else []
    if events:
        for index, event in enumerate(events):
            color = _DECK_GREEN if event.label == "DONE" else _DECK_RED
            if index:
                lines.append("\n")
            lines.append(f"{event.timestamp}  ", style=_DECK_MUTED)
            lines.append(f"{event.label:<5}", style=f"bold {color}")
            message = _short(event.message, 50 if compact else 100)
            lines.append(f"  {message}", style=_DECK_TEXT)
    else:
        lines.append("Waiting for the first event…", style=_DECK_MUTED)
    if view.fail_log:
        lines.append("\nFAIL LOG  ", style=f"bold {_DECK_RED}")
        fail = " · ".join(view.fail_log[:2])
        lines.append(_short(fail, 56 if compact else 96), style=_DECK_TEXT)
    return Panel(
        lines,
        title="[bold]⚡ REALTIME EVENT STREAM[/]",
        title_align="left",
        border_style=_DECK_BORDER,
        box=box.ROUNDED,
        padding=(0, 1),
    )



def _phase_line(view, compact: bool):
    if not view.phase_id:
        return None
    percent = view.phase_percent
    color = _phase_color(percent, view.phase_status)
    filled = int(round(10 * max(0.0, min(100.0, percent)) / 100))
    bar = "#" * filled + "-" * (10 - filled)
    line = Text()
    line.append(
        f"PHASE {view.phase_index}/{view.phase_total}  ",
        style=f"bold {color}",
    )
    line.append(
        _short(view.phase_name, 14 if compact else 28), style=_DECK_TEXT
    )
    if view.phase_budget is not None:
        line.append(
            f"  {fmt_clock(view.phase_elapsed)} / {fmt_clock(view.phase_budget)}  ",
            style=_DECK_MUTED,
        )
        line.append(f"[{bar}]", style=f"bold {color}")
    if view.phase_status == "timeout":
        line.append("  TIMEOUT", style=f"bold {_DECK_RED}")
    elif view.phase_remaining is not None:
        line.append(f"  LEFT {fmt_clock(view.phase_remaining)}", style=_DECK_MUTED)
    if view.phase_completed:
        done = ", ".join(view.phase_completed)
        line.append(
            f"  DONE: {_short(done, 12 if compact else 28)}",
            style=f"bold {_DECK_GREEN}",
        )
    return line



def _deck_header(view, compact: bool) -> Text:
    header = Text()
    header.append("\u2728 WAKER CYBER-DECK", style=f"bold {_DECK_CYAN}")
    header.append("  \u00b7  v2.2  \u00b7  ", style=_DECK_MUTED)
    header.append(f"run {view.state.run_id}", style=_DECK_MUTED)
    if compact:
        header.append(
            f"\n\u23f1 {fmt_duration(view.state.elapsed)}", style=_DECK_CYAN
        )
        header.append(f"  \u00b7  {_short(view.agent, 44)}", style=_DECK_MUTED)
    else:
        header.append(
            f"  \u00b7  \u23f1 {fmt_duration(view.state.elapsed)}",
            style=_DECK_CYAN,
        )
        header.append(
            f"  \u00b7  Agent: {_short(view.agent, 48)}", style=_DECK_MUTED
        )
    return header


def _deck_goal(view, compact: bool) -> Text:
    goal = Text()
    goal.append("Goal: ", style=f"bold {_DECK_MUTED}")
    goal.append(_short(view.goal, 62 if compact else 100), style=_DECK_TEXT)
    return goal


def _deck_footer() -> Text:
    footer = Text()
    footer.append("[q] Quit  ", style=_DECK_MUTED)
    footer.append("[p] Pause  ", style=_DECK_MUTED)
    footer.append("[v] Diff  ", style=_DECK_MUTED)
    footer.append("[l] Full Log", style=_DECK_MUTED)
    return footer


def _deck_main(view, compact: bool, frame: int, fx: bool) -> Table:
    main = Table.grid(expand=True, padding=(0, 1))
    if compact:
        main.add_column(ratio=1)
        main.add_row(_task_panel(view, frame))
        main.add_row(_telemetry_panel(view, compact, frame, fx))
    else:
        main.add_column(ratio=3)
        main.add_column(ratio=2)
        main.add_row(
            _task_panel(view, frame),
            _telemetry_panel(view, compact, frame, fx),
        )
    return main


def _deck_style(view) -> str:
    if view.state.status == "DONE":
        return _DECK_GREEN
    if view.state.status == "BLOCKED":
        return _DECK_YELLOW
    if (
        view.state.status in {"FAILED", "TIMEOUT"}
        or view.phase_status == "timeout"
        or any(task.status == "failed" for task in view.tasks)
    ):
        return _DECK_RED
    if (
        view.state.diagnosis == "SLOP"
        or view.errors
        or view.warnings
        or view.anti_slop
    ):
        return _DECK_ORANGE
    return _DECK_BORDER


def _deck_beam(view, fx: bool) -> bool:
    return (
        fx
        and view.state.status not in ("DONE", "FAILED", "BLOCKED")
        and not any(task.status == "failed" for task in view.tasks)
    )


def _deck_body(view, compact: bool, frame: int, fx: bool):
    body_items = [_deck_header(view, compact), _deck_goal(view, compact)]
    phase = _phase_line(view, compact)
    if phase is not None:
        body_items.append(phase)
    body_items.extend(
        [
            _deck_main(view, compact, frame, fx),
            _event_panel(view, compact),
            _deck_footer(),
        ]
    )
    return Group(*body_items), _deck_style(view), _deck_beam(view, fx)


def build_cyber_deck(
    view: WakerViewModel,
    *,
    compact: bool = False,
    frame: int = 0,
    fx: bool = True,
):
    body, border_style, beam_active = _deck_body(
        view, compact, frame, fx
    )
    return BeamPanel(
        body,
        border_style=border_style,
        beam=beam_active,
        frame=frame,
    )
