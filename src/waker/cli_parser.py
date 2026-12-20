"""Argument parser construction for the waker CLI."""

from __future__ import annotations

import argparse

from . import __version__
from .budget import PROFILE_NAMES
from .skill_install import PROVIDERS



def _add_plan_lint(sub, funcs) -> None:
    cmd_plan = funcs["plan"]
    cmd_lint = funcs["lint"]
    plan = sub.add_parser("plan", help="turn a prompt into a contract (0 tokens)")
    plan.add_argument("--prompt")
    plan.add_argument("--file")
    plan.add_argument("--out", default=".waker/tasks.yaml")
    plan.add_argument("--repo", default=".")
    plan.add_argument("--via", "--planner", dest="via", choices=["rules", "opencode"], default="rules")
    plan.add_argument("--model", default=None)
    plan.add_argument("--binary", default=None)
    plan.add_argument(
        "--phases",
        choices=["none", "manual", "auto"],
        default="none",
        help="phase selection: none (one implicit P1), manual, or rule-based auto",
    )
    plan.add_argument(
        "--profile",
        choices=PROFILE_NAMES,
        default=None,
        help="timeout profile used for auto phase budgets",
    )
    plan.add_argument("--json", action="store_true", help="emit machine-readable plan JSON")
    plan.set_defaults(func=cmd_plan)

    lint = sub.add_parser("lint", help="validate the contract (0 tokens)")
    lint.add_argument("--tasks", required=True)
    lint.add_argument("--repo", default=".")
    lint.set_defaults(func=cmd_lint)


def _add_run(sub, funcs) -> None:
    _add_run_arguments = funcs["add_run_args"]
    cmd_run = funcs["run"]
    cmd_start = funcs["start"]
    cmd_resume = funcs["resume"]
    cmd_stop = funcs["stop"]
    cmd_serve = funcs["serve"]
    run = sub.add_parser("run", help="run the supervisor in the foreground")
    _add_run_arguments(run)
    run.set_defaults(func=cmd_run)

    start = sub.add_parser("start", help="run the supervisor in the background (detached)")
    _add_run_arguments(start)
    start.add_argument("--detach", action="store_true", help="run detached (default)")
    start.add_argument(
        "--watch-window",
        action="store_true",
        help="force open the Cyber-Deck in a separate Windows terminal",
    )
    start.add_argument(
        "--no-watch-window",
        action="store_true",
        help="do not auto-open the Cyber-Deck window",
    )
    start.set_defaults(func=cmd_start, detach=True)

    resume = sub.add_parser("resume", help="resume a timed-out run")
    resume.add_argument("run_id")
    resume.add_argument("--repo", default=".")
    resume.add_argument("--extend", default=None, help="extend the timed-out phase budget")
    resume.set_defaults(func=cmd_resume)

    stop = sub.add_parser("stop", help="stop the active run")
    stop.add_argument("--repo", default=".")
    stop.add_argument("--run")
    stop.set_defaults(func=cmd_stop)

    serve_parser = sub.add_parser(
        "serve", help="HTTP control plane (loopback by default)"
    )
    serve_parser.add_argument("--repo", default=".")
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=47821)
    serve_parser.add_argument(
        "--token",
        default=None,
        help="Bearer token for HTTP control; required outside loopback "
        "(or set WAKER_DAEMON_TOKEN)",
    )
    serve_parser.set_defaults(func=cmd_serve)


def _add_status(sub, funcs) -> None:
    cmd_status = funcs["status"]
    cmd_watch = funcs["watch"]
    cmd_report = funcs["report"]
    cmd_detect = funcs["detect"]
    status = sub.add_parser("status", help="progress table")
    status.add_argument("--repo", default=".")
    status.add_argument("--run")
    status.add_argument("--format", choices=["md", "json"], default="md")
    status.set_defaults(func=cmd_status)

    watch = sub.add_parser("watch", help="live TUI (Rich Live)")
    watch.add_argument("--repo", default=".")
    watch.add_argument("--run")
    watch.add_argument("--interval", type=float, default=1.0)
    watch.add_argument("--no-fx", action="store_true", help="disable cinema effects")
    watch.add_argument("--mini", action="store_true", help="print one plain status line and exit")
    watch.add_argument("--hold", action="store_true", help="wait for Enter after a completed static deck (TTY only)")
    watch.add_argument("--window", action="store_true", help="open the Cyber-Deck in a separate terminal (Windows)")
    watch.set_defaults(func=cmd_watch)

    report = sub.add_parser("report", help="in report.md")
    report.add_argument("--repo", default=".")
    report.add_argument("--run")
    report.set_defaults(func=cmd_report)

    detect_parser = sub.add_parser("detect", help="detect test runners in the repo")
    detect_parser.add_argument("--repo", default=".")
    detect_parser.add_argument("--json", action="store_true")
    detect_parser.set_defaults(func=cmd_detect)


def _audit_scan_args(audit) -> None:
    audit.add_argument(
        "--anti-slop",
        action="store_true",
        help="run the core anti-slop gate (default)",
    )
    audit.add_argument(
        "--all",
        action="store_true",
        help="scan every Python file instead of only changed files",
    )
    audit.add_argument(
        "--changed-only",
        action="store_true",
        help="scan changed files only (default)",
    )
    audit.add_argument(
        "--baseline",
        nargs="?",
        const="HEAD",
        default="HEAD",
        help="git revision for changed-file detection; a *.json value is treated as a baseline file",
    )
    audit.add_argument(
        "--baseline-file",
        default=None,
        help="baseline JSON path (default: .waker/anti-slop-baseline.json)",
    )
    audit.add_argument(
        "--no-baseline",
        action="store_true",
        help="ignore the baseline file",
    )
    audit.add_argument(
        "--write-baseline",
        action="store_true",
        help="write current findings to the baseline file",
    )


def _audit_gate_args(audit) -> None:
    audit.add_argument(
        "--tests",
        action="store_true",
        help="enable test-integrity rules (TEST001-008)",
    )
    audit.add_argument(
        "--types",
        action="store_true",
        help="enable type-evidence rules (TYPE001-012)",
    )
    audit.add_argument(
        "--comments",
        action="store_true",
        help="enable comment/suppression/stub rules",
    )
    audit.add_argument(
        "--arch",
        action="store_true",
        help="enable architecture/layer/import-cycle rules",
    )
    audit.add_argument(
        "--dead-code",
        action="store_true",
        help="enable dead-code and unused-import rules",
    )
    audit.add_argument(
        "--deps",
        action="store_true",
        help="enable package/dependency allowlist rules",
    )
    audit.add_argument(
        "--security",
        action="store_true",
        help="enable security rules",
    )
    audit.add_argument(
        "--all-gates",
        action="store_true",
        help="enable every anti-slop gate family",
    )


def _audit_output_args(audit) -> None:
    audit.add_argument(
        "--format",
        choices=["md", "json", "badge", "sarif"],
        default="md",
    )
    audit.add_argument(
        "--badge",
        action="store_true",
        help="print only the Markdown badge",
    )
    audit.add_argument(
        "--fix",
        action="store_true",
        help="apply safe auto-fixes (TYPE007 safety note, single unused imports)",
    )
    audit.add_argument(
        "--dry-run",
        action="store_true",
        help="show auto-fix results without writing files",
    )
    audit.add_argument(
        "--external",
        action="store_true",
        help="run optional installed oxlint/eslint adapters for JS/TS files",
    )
    audit.add_argument(
        "--strict",
        action="store_true",
        help="make warnings exit 2 as well",
    )
    audit.add_argument("--paths", action="append", default=None)
    audit.add_argument("--exclude", action="append", default=None)
    audit.add_argument("--max-function-lines", type=int, default=None)
    audit.add_argument("--max-module-lines", type=int, default=None)
    audit.add_argument("--max-complexity", type=int, default=None)
    audit.add_argument("--max-nesting", type=int, default=None)
    audit.add_argument("--max-parameters", type=int, default=None)
    audit.add_argument("--repo", default=".")


def _add_audit(sub, funcs) -> None:
    audit = sub.add_parser(
        "audit", help="read-only anti-slop audit and cleanliness score"
    )
    _audit_scan_args(audit)
    _audit_gate_args(audit)
    _audit_output_args(audit)
    audit.set_defaults(func=funcs["audit"])


def _add_vault(sub, funcs) -> None:
    cmd_vault_init = funcs["vault_init"]
    cmd_vault_add = funcs["vault_add"]
    cmd_vault_list = funcs["vault_list"]
    cmd_vault_rm = funcs["vault_rm"]
    cmd_vault_validate = funcs["vault_validate"]
    vault_parser = sub.add_parser("vault", help="Hidden test vault (blind evaluation)")
    vault_sub = vault_parser.add_subparsers(dest="vault_command", required=True)

    v_init = vault_sub.add_parser("init", help="create a vault outside the repo")
    v_init.add_argument("--repo", default=".")
    v_init.add_argument("--id", default=None)
    v_init.add_argument("--vault-dir", default=None)
    v_init.add_argument("--json", action="store_true")
    v_init.set_defaults(func=cmd_vault_init)

    v_add = vault_sub.add_parser("add", help="add test files to a suite")
    v_add.add_argument("--vault", required=True)
    v_add.add_argument("--suite", required=True)
    v_add.add_argument("--task", default=None)
    v_add.add_argument("--baseline", choices=["red", "green"], default="red")
    v_add.add_argument("--timeout", type=int, default=120)
    v_add.add_argument("--leak", choices=["minimal", "message"], default="message")
    v_add.add_argument("--vault-dir", default=None)
    v_add.add_argument("--json", action="store_true")
    v_add.add_argument("files", nargs="+")
    v_add.set_defaults(func=cmd_vault_add)

    v_list = vault_sub.add_parser("list", help="list suites in the vault")
    v_list.add_argument("--vault", required=True)
    v_list.add_argument("--vault-dir", default=None)
    v_list.add_argument("--json", action="store_true")
    v_list.set_defaults(func=cmd_vault_list)

    v_rm = vault_sub.add_parser("rm", help="remove a suite from the vault")
    v_rm.add_argument("--vault", required=True)
    v_rm.add_argument("--suite", required=True)
    v_rm.add_argument("--yes", action="store_true")
    v_rm.add_argument("--vault-dir", default=None)
    v_rm.set_defaults(func=cmd_vault_rm)

    v_val = vault_sub.add_parser("validate", help="validate the suite on the baseline")
    v_val.add_argument("--vault", required=True)
    v_val.add_argument("--repo", default=".")
    v_val.add_argument("--suite", default=None)
    v_val.add_argument("--runs", type=int, default=2)
    v_val.add_argument("--vault-dir", default=None)
    v_val.add_argument("--json", action="store_true")
    v_val.set_defaults(func=cmd_vault_validate)


def _add_misc(sub, funcs) -> None:
    cmd_doctor = funcs["doctor"]
    cmd_dashboard = funcs["dashboard"]
    cmd_install_skill = funcs["install_skill"]
    cmd_setup = funcs["setup"]
    doctor = sub.add_parser("doctor", help="check the environment and adapter tier")
    doctor.add_argument("--json", action="store_true")
    doctor.add_argument("--inject-test", action="store_true", help="self-test PTY keystroke injection")
    doctor.set_defaults(func=cmd_doctor)

    dash = sub.add_parser("dashboard", help="HTML dashboard (static or live)")
    dash.add_argument("--repo", default=".")
    dash.add_argument("--run")
    dash.add_argument("--out", default=None, help="write a static HTML file")
    dash.add_argument("--host", default="127.0.0.1")
    dash.add_argument("--port", type=int, default=47822)
    dash.add_argument("--open", dest="open_browser", action="store_true")
    dash.set_defaults(func=cmd_dashboard)

    skill = sub.add_parser("install-skill", help="install the skill for a chat CLI")
    skill.add_argument("--for", dest="provider", choices=list(PROVIDERS), required=True)
    skill.add_argument("--dir", default=".")
    skill.add_argument("--global", dest="global_", action="store_true")
    skill.set_defaults(func=cmd_install_skill)

    setup = sub.add_parser("setup", help="detect installed CLIs and install the skill (one command)")
    setup.add_argument("--for", dest="providers", action="append", choices=list(PROVIDERS))
    setup.add_argument("--dir", default=".")
    setup.add_argument("--local", action="store_true", help="install into the current repo instead of home")
    setup.add_argument("--dry-run", action="store_true")
    setup.set_defaults(func=cmd_setup)



def _add_queue(sub, funcs) -> None:
    queue = sub.add_parser("queue", help="Night Queue: add, import, prepare, list, show")
    queue_sub = queue.add_subparsers(dest="queue_command", required=True)

    add = queue_sub.add_parser("add", help="append one job to the queue")
    add.add_argument("--repo", default=".")
    add.add_argument("--id", default=None)
    add.add_argument("--title", default=None)
    add.add_argument("--prompt")
    add.add_argument("--tasks")
    add.add_argument("--scope", action="append", default=None)
    add.add_argument("--verify")
    add.add_argument("--via", choices=["rules", "opencode"], default="rules")
    add.add_argument(
        "--phases",
        choices=["none", "auto", "manual"],
        default="auto",
    )
    add.add_argument("--profile", choices=PROFILE_NAMES, default=None)
    add.add_argument("--adapter", default=None)
    add.add_argument("--model", default=None)
    add.add_argument("--test", default=None)
    add.add_argument("--max-cost", dest="max_cost", type=float, default=None)
    add.add_argument("--max-kicks", dest="max_kicks", type=int, default=None)
    add.add_argument("--depends-on", action="append", default=None)
    add.add_argument(
        "--on-failure",
        choices=["stop", "continue"],
        default="stop",
    )
    add.set_defaults(func=funcs["queue_add"])

    imp = queue_sub.add_parser("import", help="import jobs from a night-plan YAML")
    imp.add_argument("--file", required=True)
    imp.add_argument("--repo", default=".")
    imp.add_argument("--replace", action="store_true")
    imp.set_defaults(func=funcs["queue_import"])

    prepare = queue_sub.add_parser(
        "prepare", help="plan, lint and freeze job contracts"
    )
    prepare.add_argument("--repo", default=".")
    group = prepare.add_mutually_exclusive_group()
    group.add_argument("--job")
    group.add_argument("--all", action="store_true")
    prepare.set_defaults(func=funcs["queue_prepare"])

    queue_list = queue_sub.add_parser("list", help="list queue jobs")
    queue_list.add_argument("--repo", default=".")
    queue_list.add_argument("--json", action="store_true")
    queue_list.set_defaults(func=funcs["queue_list"])

    show = queue_sub.add_parser("show", help="show one queue job")
    show.add_argument("id")
    show.add_argument("--repo", default=".")
    show.add_argument("--json", action="store_true")
    show.set_defaults(func=funcs["queue_show"])

    arm = queue_sub.add_parser(
        "arm", help="approve ready jobs and snapshot the queue manifest"
    )
    arm.add_argument("ids", nargs="*")
    arm.add_argument("--all", action="store_true")
    arm.add_argument(
        "--ready-only",
        action="store_true",
        help="with --all: arm ready jobs and skip draft/needs_input",
    )
    arm.add_argument("--repo", default=".")
    arm.set_defaults(func=funcs["queue_arm"])

    unarm = queue_sub.add_parser("unarm", help="return an armed job to ready")
    unarm.add_argument("id")
    unarm.add_argument("--repo", default=".")
    unarm.set_defaults(func=funcs["queue_unarm"])

    remove = queue_sub.add_parser(
        "remove", help="remove a job that is not active"
    )
    remove.add_argument("id")
    remove.add_argument("--repo", default=".")
    remove.set_defaults(func=funcs["queue_remove"])

    retry = queue_sub.add_parser(
        "retry", help="retry a failed/timeout/interrupted job as a new attempt"
    )
    retry.add_argument("id")
    retry.add_argument("--repo", default=".")
    retry.add_argument(
        "--arm",
        action="store_true",
        help="also arm the retried job immediately",
    )
    retry.set_defaults(func=funcs["queue_retry"])

    queue_run = queue_sub.add_parser(
        "run", help="run armed jobs sequentially via Waker Supervisor"
    )
    queue_run.add_argument("--repo", default=".")
    queue_run.add_argument(
        "--detach",
        action="store_true",
        help="start the queue daemon in the background",
    )
    queue_run.add_argument(
        "--continue-on-failure",
        action="store_true",
        help="keep running independent jobs after a failure",
    )
    queue_run.add_argument(
        "--poll-interval",
        type=float,
        default=None,
        help="override queue poll interval in seconds",
    )
    queue_run.add_argument(
        "--window",
        default=None,
        help="run window HH:MM-HH:MM (supports crossing midnight)",
    )
    queue_run.add_argument(
        "--now",
        dest="bypass_window",
        action="store_true",
        help="ignore the configured window and run immediately",
    )
    queue_run.add_argument(
        "--profile",
        choices=PROFILE_NAMES,
        default=None,
        help="override default profile for queue jobs",
    )
    queue_run.add_argument(
        "--max-total-cost",
        dest="max_total_cost",
        type=float,
        default=None,
        help="override total cost cap for the whole queue (USD)",
    )
    queue_run.add_argument(
        "--watch-window",
        action="store_true",
        help="force open the All-Nighter deck in a separate Windows terminal",
    )
    queue_run.add_argument(
        "--no-watch-window",
        action="store_true",
        help="do not auto-open the All-Nighter window",
    )
    queue_run.set_defaults(func=funcs["queue_run"])

    queue_resume = queue_sub.add_parser(
        "resume",
        help="resume a paused/stopped queue and continue armed jobs",
    )
    queue_resume.add_argument("--repo", default=".")
    queue_resume.add_argument(
        "--detach",
        action="store_true",
        help="start the queue daemon in the background",
    )
    queue_resume.add_argument(
        "--continue-on-failure",
        action="store_true",
        help="keep running independent jobs after a failure",
    )
    queue_resume.add_argument(
        "--poll-interval",
        type=float,
        default=None,
        help="override queue poll interval in seconds",
    )
    queue_resume.add_argument("--window", default=None)
    queue_resume.add_argument(
        "--now",
        dest="bypass_window",
        action="store_true",
        help="ignore the configured window and run immediately",
    )
    queue_resume.add_argument(
        "--profile",
        choices=PROFILE_NAMES,
        default=None,
    )
    queue_resume.add_argument(
        "--max-total-cost",
        dest="max_total_cost",
        type=float,
        default=None,
        help="override total cost cap for the whole queue (USD)",
    )
    queue_resume.add_argument(
        "--watch-window",
        action="store_true",
        help="force open the All-Nighter deck in a separate Windows terminal",
    )
    queue_resume.add_argument(
        "--no-watch-window",
        action="store_true",
        help="do not auto-open the All-Nighter window",
    )
    queue_resume.set_defaults(func=funcs["queue_run"])

    queue_pause = queue_sub.add_parser(
        "pause", help="finish the current job, then pause the queue"
    )
    queue_pause.add_argument("--repo", default=".")
    queue_pause.set_defaults(func=funcs["queue_pause"])

    queue_stop = queue_sub.add_parser(
        "stop", help="stop the current job and the queue daemon"
    )
    queue_stop.add_argument("--repo", default=".")
    queue_stop.add_argument(
        "--now",
        action="store_true",
        help="force-kill an unresponsive queue daemon after timeout",
    )
    queue_stop.add_argument(
        "--timeout",
        type=float,
        default=3.0,
        help="seconds to wait for daemon shutdown with --now",
    )
    queue_stop.set_defaults(func=funcs["queue_stop"])

    queue_report = queue_sub.add_parser(
        "report", help="render the night queue report"
    )
    queue_report.add_argument("--repo", default=".")
    queue_report.add_argument(
        "--morning",
        action="store_true",
        help="print the morning report summary",
    )
    queue_report.add_argument("--json", action="store_true")
    queue_report.set_defaults(func=funcs["queue_report"])

    queue_status = queue_sub.add_parser(
        "status", help="show queue state, lock and current run"
    )
    queue_status.add_argument("--repo", default=".")
    queue_status.add_argument("--json", action="store_true")
    queue_status.set_defaults(func=funcs["queue_status"])

    queue_watch = queue_sub.add_parser(
        "watch", help="live All-Nighter deck for the night queue"
    )
    queue_watch.add_argument("--repo", default=".")
    queue_watch.add_argument("--interval", type=float, default=1.0)
    queue_watch.add_argument(
        "--no-fx", action="store_true", help="disable snake beam effect"
    )
    queue_watch.add_argument(
        "--mini",
        action="store_true",
        help="print one plain status line and exit",
    )
    queue_watch.add_argument(
        "--hold",
        action="store_true",
        help=(
            "wait for Enter after a completed static deck "
            "(TTY only)"
        ),
    )
    queue_watch.add_argument(
        "--window",
        action="store_true",
        help="open the All-Nighter deck in a separate Windows terminal",
    )
    queue_watch.set_defaults(func=funcs["queue_watch"])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="waker",
        description="Watchdog & supervisor for AI coding agents.",
    )
    parser.add_argument("--version", action="version", version=f"waker {__version__}")
    from .cli import (
        _add_run_arguments,
        cmd_audit,
        cmd_dashboard,
        cmd_detect,
        cmd_doctor,
        cmd_install_skill,
        cmd_lint,
        cmd_plan,
        cmd_queue_add,
        cmd_queue_arm,
        cmd_queue_import,
        cmd_queue_list,
        cmd_queue_pause,
        cmd_queue_prepare,
        cmd_queue_remove,
        cmd_queue_report,
        cmd_queue_retry,
        cmd_queue_run,
        cmd_queue_show,
        cmd_queue_status,
        cmd_queue_stop,
        cmd_queue_unarm,
        cmd_queue_watch,
        cmd_report,
        cmd_resume,
        cmd_run,
        cmd_serve,
        cmd_setup,
        cmd_start,
        cmd_status,
        cmd_stop,
        cmd_vault_add,
        cmd_vault_init,
        cmd_vault_list,
        cmd_vault_rm,
        cmd_vault_validate,
        cmd_watch,
    )
    funcs = {
        "add_run_args": _add_run_arguments,
        "audit": cmd_audit,
        "dashboard": cmd_dashboard,
        "detect": cmd_detect,
        "doctor": cmd_doctor,
        "install_skill": cmd_install_skill,
        "lint": cmd_lint,
        "plan": cmd_plan,
        "queue_add": cmd_queue_add,
        "queue_arm": cmd_queue_arm,
        "queue_import": cmd_queue_import,
        "queue_list": cmd_queue_list,
        "queue_pause": cmd_queue_pause,
        "queue_prepare": cmd_queue_prepare,
        "queue_remove": cmd_queue_remove,
        "queue_report": cmd_queue_report,
        "queue_retry": cmd_queue_retry,
        "queue_run": cmd_queue_run,
        "queue_show": cmd_queue_show,
        "queue_status": cmd_queue_status,
        "queue_stop": cmd_queue_stop,
        "queue_unarm": cmd_queue_unarm,
        "queue_watch": cmd_queue_watch,
        "report": cmd_report,
        "resume": cmd_resume,
        "run": cmd_run,
        "serve": cmd_serve,
        "setup": cmd_setup,
        "start": cmd_start,
        "status": cmd_status,
        "stop": cmd_stop,
        "vault_add": cmd_vault_add,
        "vault_init": cmd_vault_init,
        "vault_list": cmd_vault_list,
        "vault_rm": cmd_vault_rm,
        "vault_validate": cmd_vault_validate,
        "watch": cmd_watch,
    }
    sub = parser.add_subparsers(dest="command", required=True)
    _add_plan_lint(sub, funcs)
    _add_run(sub, funcs)
    _add_status(sub, funcs)
    _add_audit(sub, funcs)
    _add_vault(sub, funcs)
    _add_queue(sub, funcs)
    _add_misc(sub, funcs)
    return parser
