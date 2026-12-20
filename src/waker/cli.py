"""CLI entrypoint.

Commands: plan | lint | run | start | stop | serve | status | watch | report |
install-skill
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import sys
from pathlib import Path

import yaml

from . import __version__, planner, update
from . import doctor as doctor_module
from . import queue as queue_store
from . import queue_rules
from .budget import PROFILE_NAMES, parse_duration, resolve_profile
from .adapters.claude import ClaudeAdapter
from .adapters.generic import GenericProcessAdapter
from .adapters.opencode import OpenCodeAdapter
from .adapters.pty import PtyAdapter
from .daemon import serve, start_detached, stop_run
from .dashboard import serve_dashboard, write_static
from .engine import Engine, EngineConfig
from .engine_support import DEFAULT_TEST_CONFIG_GLOBS, DEFAULT_TEST_GLOBS
from .gate import AntiSlopConfig, baseline_path, scan_paths, write_baseline
from .gate.sarif import to_sarif
from .models import Task
from .skill_install import PROVIDERS, install_skill
from .state import (
    REPO_LOCK_TOKEN_ENV,
    RepoLockError,
    RunPaths,
    RunState,
    acquire_repo_lock,
    adopt_repo_lock,
    latest_run,
    new_run_id,
    read_json,
    release_repo_lock,
    repo_lock_info,
    run_is_active,
    run_lock_pid,
    utcnow,
    write_json_atomic,
)
from .cli_parser import build_parser
from .ui import load_latest, phase_snapshot, render_markdown, watch as watch_run
from .vault import Vault
from .vault_validate import validate_vault


def _parse_bundle(args) -> planner.PlanBundle:
    if args.file:
        text = Path(args.file).read_text(encoding="utf-8-sig")
    elif args.prompt:
        text = args.prompt
    else:
        raise SystemExit("requires --prompt or --file")
    if args.via == "rules":
        return planner.parse_prompt(text)
    from .llm_plan import generate_contract

    try:
        return generate_contract(
            text, args.repo, model=args.model, binary=args.binary
        )
    except (RuntimeError, ValueError) as exc:
        raise SystemExit(f"planner error: {exc}")


def _runtime_settings(args) -> dict[str, float | int | str]:
    """Resolve a profile and let explicit CLI values win."""
    profile_name = getattr(args, "profile", None) or "medium"
    profile = resolve_profile(profile_name)

    def pick(field: str) -> float | int:
        raw = getattr(args, field, None)
        return getattr(profile, field) if raw is None else raw

    return {
        "profile": profile.name,
        "max_kicks": pick("max_kicks"),
        "turn_timeout": pick("turn_timeout"),
        "verify_timeout": pick("verify_timeout"),
        "freeze_after": pick("freeze_after"),
        "max_wall_clock": pick("max_wall_clock"),
    }


def _load_contract(args) -> planner.PlanBundle:
    if not getattr(args, "tasks", None) and not getattr(args, "prompt", None):
        raise SystemExit("requires --tasks or --prompt")
    return planner.load_contract(getattr(args, "tasks", None), getattr(args, "prompt", None))


def _lint_or_fail(args, bundle: planner.PlanBundle) -> int | None:
    issues = planner.lint_contract(bundle, repo=args.repo)
    if issues:
        print(planner.format_issues(issues), file=sys.stderr)
    if issues and not getattr(args, "no_lint", False) and planner.has_errors(issues):
        print("Invalid contract - stopping (fail closed).", file=sys.stderr)
        return 2
    return None


def _build_adapter(args):
    adapter = args.adapter or "generic"
    if adapter == "opencode":
        return OpenCodeAdapter(model=args.model, binary=args.binary or "opencode")
    if adapter == "claude":
        return ClaudeAdapter(
            binary=args.binary or "claude",
            permission_mode=args.permission_mode or "acceptEdits",
        )
    if adapter == "pty":
        if not args.agent:
            raise SystemExit("--agent is required with --adapter pty")
        return PtyAdapter(args.agent)
    if not args.agent:
        raise SystemExit("--agent is required with --adapter generic")
    return GenericProcessAdapter(args.agent)


def cmd_plan(args) -> int:
    bundle = planner.apply_phase_mode(
        _parse_bundle(args),
        getattr(args, "phases", "none"),
        getattr(args, "profile", None),
    )
    if getattr(args, "via", "rules") == "rules":
        work = [task for task in bundle.tasks if task.kind == "work"]
        if len(work) >= 6 and not any(task.scope for task in work):
            print(
                "\n# Hint: this prompt looks like prose/an instruction, not a "
                "task list. Use `--via opencode` to let a model fill scope/verify.",
                file=sys.stderr,
            )
    out = Path(args.out)
    planner.write_tasks(out, bundle)
    if args.json:
        print(json.dumps(bundle.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(planner.render_yaml(bundle))
    issues = planner.lint_contract(bundle, repo=args.repo)
    if issues:
        print("\n# lint", file=sys.stderr)
        print(planner.format_issues(issues), file=sys.stderr)
    print(f"\n# wrote {out}", file=sys.stderr)
    return 2 if planner.has_errors(issues) else 0


def cmd_lint(args) -> int:
    bundle = planner.load_contract(args.tasks)
    issues = planner.lint_contract(bundle, repo=args.repo)
    print(planner.format_issues(issues))
    return 2 if planner.has_errors(issues) else 0


def cmd_run(args) -> int:
    if args.resume:
        paths = RunPaths(args.repo, args.resume)
        state = RunState.load(paths.state)
        adapter = None
        if args.adapter is not None or args.agent is not None:
            adapter = _build_adapter(args)
        engine = Engine.from_run(
            args.repo, args.resume, adapter=adapter, max_kicks=args.max_kicks
        )
        engine.config.slop_baseline = args.slop_baseline
        try:
            result = engine.run()
        except RepoLockError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(render_markdown(RunState.load(paths.state), read_json(paths.ledger)))
        print(f"\nreport: {result.report_path}")
        print(f"result: {result.diagnosis.value} (exit {result.exit_code})")
        return result.exit_code

    bundle = _load_contract(args)
    tasks, constraints = bundle.tasks, bundle.constraints
    failed = _lint_or_fail(args, bundle)
    if failed is not None:
        return failed
    if any(task.blind for task in tasks) and not args.vault:
        print(
            "task has `blind` but no `--vault <id>`; stopping (fail closed).",
            file=sys.stderr,
        )
        return 2
    adapter_name = args.adapter or "generic"
    settings = _runtime_settings(args)
    config = EngineConfig(
        repo=args.repo,
        tasks=tasks,
        constraints=constraints,
        agent_command=args.agent or f"opencode:{args.model or 'default'}",
        test_command=args.test,
        prompt=args.prompt or "",
        contract_path=args.tasks,
        test_globs=list(args.test_globs or DEFAULT_TEST_GLOBS),
        test_config_globs=list(
            args.test_config_globs or DEFAULT_TEST_CONFIG_GLOBS
        ),
        checkpoint_mode=args.checkpoint,
        max_kicks=int(settings["max_kicks"]),
        profile=str(settings["profile"]),
        phases=bundle.phases,
        turn_timeout=float(settings["turn_timeout"]),
        verify_timeout=float(settings["verify_timeout"]),
        freeze_after=float(settings["freeze_after"]),
        max_wall_clock=float(settings["max_wall_clock"]),
        max_cost_usd=args.max_cost,
        freeze_probe=not args.no_freeze_probe,
        use_job=not args.no_job,
        full_suite_every=args.full_suite_every,
        adapter_name=adapter_name,
        model=args.model,
        permission_mode=args.permission_mode or "acceptEdits",
        binary=args.binary,
        vault_id=args.vault,
        vault_dir=args.vault_dir,
        run_id=args.run_id,
        slop_baseline=args.slop_baseline,
    )
    try:
        result = Engine(config, _build_adapter(args)).run()
    except RepoLockError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    paths = RunPaths(args.repo, result.run_id)
    print(render_markdown(RunState.load(paths.state), read_json(paths.ledger)))
    print(f"\nreport: {result.report_path}")
    print(f"result: {result.diagnosis.value} (exit {result.exit_code})")
    return result.exit_code


def _append_glob_flags(flags: list[str], values, flag: str) -> None:
    for value in values or []:
        flags.extend([flag, str(value)])


def _run_flags(args) -> list[str]:
    flags: list[str] = ["--repo", str(Path(args.repo).resolve())]
    if args.resume:
        flags.extend(["--resume", args.resume])
    else:
        for flag, value in (("--tasks", args.tasks), ("--prompt", args.prompt)):
            if value not in (None, ""):
                flags.extend([flag, str(value)])
    for flag, value in (
        ("--test", args.test),
        ("--agent", args.agent),
        ("--model", args.model),
        ("--binary", args.binary),
        ("--permission-mode", args.permission_mode),
        ("--vault", args.vault),
        ("--vault-dir", args.vault_dir),
    ):
        if value not in (None, ""):
            flags.extend([flag, str(value)])
    if args.adapter:
        flags.extend(["--adapter", args.adapter])
    _append_glob_flags(
        flags, getattr(args, "test_globs", None), "--test-globs"
    )
    _append_glob_flags(
        flags,
        getattr(args, "test_config_globs", None),
        "--test-config-globs",
    )
    flags.extend(["--checkpoint", getattr(args, "checkpoint", "auto")])
    settings = _runtime_settings(args)
    flags.extend(["--profile", str(settings["profile"])])
    flags.extend(["--max-kicks", str(settings["max_kicks"])])
    flags.extend(["--turn-timeout", str(settings["turn_timeout"])])
    flags.extend(["--verify-timeout", str(settings["verify_timeout"])])
    flags.extend(["--freeze-after", str(settings["freeze_after"])])
    flags.extend(["--max-wall-clock", str(settings["max_wall_clock"])])
    flags.extend(["--full-suite-every", str(args.full_suite_every)])
    if args.max_cost:
        flags.extend(["--max-cost", str(args.max_cost)])
    if args.no_freeze_probe:
        flags.append("--no-freeze-probe")
    if args.no_job:
        flags.append("--no-job")
    if args.no_lint:
        flags.append("--no-lint")
    if not args.slop_baseline:
        flags.append("--no-baseline")
    return flags


def cmd_resume(args) -> int:
    extend_seconds: float | None = None
    if args.extend:
        try:
            extend_seconds = parse_duration(args.extend)
        except (TypeError, ValueError) as exc:
            print(f"invalid --extend duration: {exc}", file=sys.stderr)
            return 2
        if extend_seconds <= 0:
            print("invalid --extend duration: must be > 0", file=sys.stderr)
            return 2
    try:
        engine = Engine.from_run(
            args.repo,
            args.run_id,
            extend_seconds=extend_seconds,
        )
    except (FileNotFoundError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    try:
        result = engine.run()
    except RepoLockError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    paths = RunPaths(args.repo, result.run_id)
    print(render_markdown(RunState.load(paths.state), read_json(paths.ledger)))
    print(f"\nreport: {result.report_path}")
    print(f"result: {result.diagnosis.value} (exit {result.exit_code})")
    return result.exit_code


def _auto_watch_enabled() -> bool:
    """Auto-open the terminal UI on an interactive Windows desktop."""
    if sys.platform != "win32":
        return False
    if os.environ.get("CI", "").strip():
        return False
    disabled = os.environ.get("WAKER_NO_UI", "").strip().lower()
    return disabled not in {"1", "true", "yes", "on"}


def _should_open_watch_window(args) -> bool:
    if bool(getattr(args, "no_watch_window", False)):
        return False
    if bool(getattr(args, "watch_window", False)):
        return True
    return _auto_watch_enabled()


def _open_start_watch_window(repo: str, run_id: str) -> None:
    try:
        from .ui import open_watch_window

        opened = open_watch_window(repo, run_id, hold=True)
    except Exception as exc:
        print(
            f"warning: could not open the Cyber-Deck window: {exc}",
            file=sys.stderr,
        )
        return
    if opened:
        print("Waker Cyber-Deck opened in a separate terminal.")
    else:
        print("warning: could not open the Cyber-Deck window.", file=sys.stderr)


def cmd_start(args) -> int:
    if not args.resume:
        bundle = _load_contract(args)
        tasks, constraints = bundle.tasks, bundle.constraints
        failed = _lint_or_fail(args, bundle)
        if failed is not None:
            return failed
        if any(task.blind for task in tasks) and not args.vault:
            print(
                "task has `blind` but no `--vault <id>`; stopping (fail closed).",
                file=sys.stderr,
            )
            return 2
    run_id = args.resume or args.run_id or new_run_id()
    paths = RunPaths(args.repo, run_id)
    if run_is_active(paths):
        print(
            f"run {run_id} is active (pid {run_lock_pid(paths)}); "
            "stop it before starting/resuming again.",
            file=sys.stderr,
        )
        return 2
    try:
        lock_token, _lock_record = acquire_repo_lock(
            args.repo,
            kind="manual",
            owner_id=run_id,
            run_id=run_id,
        )
    except RepoLockError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        record = start_detached(
            args.repo,
            _run_flags(args),
            run_id,
            env_extra={REPO_LOCK_TOKEN_ENV: lock_token},
        )
    except Exception as exc:
        release_repo_lock(args.repo, lock_token)
        print(f"error: failed to start detached run: {exc}", file=sys.stderr)
        return 1
    try:
        child_pid = int(record.get("pid") or 0)
        adopt_repo_lock(args.repo, lock_token, pid=child_pid)
    except (RepoLockError, ValueError, TypeError) as exc:
        if repo_lock_info(args.repo) is not None:
            stop_run(args.repo, run_id)
            release_repo_lock(args.repo, lock_token)
            print(
                f"error: failed to adopt repo lock for detached run: {exc}",
                file=sys.stderr,
            )
            return 1
    if _should_open_watch_window(args):
        _open_start_watch_window(args.repo, run_id)
    print(json.dumps(record, ensure_ascii=False, indent=2))
    print(f"\nRunning in the background. Track: waker status --repo {args.repo} --run {run_id}")
    print(f"Live view: waker watch --repo {args.repo}")
    return 0


def cmd_stop(args) -> int:
    stopped = stop_run(args.repo, args.run)
    print("stopped" if stopped else "no active run found")
    return 0 if stopped else 1


def cmd_serve(args) -> int:
    try:
        serve(
            args.repo,
            host=args.host,
            port=args.port,
            token=getattr(args, "token", None),
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


def cmd_install_skill(args) -> int:
    target = install_skill(args.provider, args.dir, global_=args.global_)
    print(f"installed skill for {args.provider}: {target}")
    return 0


def _providers_from(tools, home: Path) -> list[str]:
    found = {tool.name: tool.found for tool in tools}
    providers = [name for name in ("opencode", "claude", "gemini") if found.get(name)]
    if providers:
        return providers
    # No CLI on PATH: fall back to existing config dirs (e.g. a wrapper install).
    return [
        name
        for name, folder in (
            ("opencode", ".opencode"),
            ("claude", ".claude"),
            ("gemini", ".gemini"),
        )
        if (home / folder).exists()
    ]


def cmd_setup(args) -> int:
    from .doctor import detect_tools

    providers = list(args.providers or [])
    if not providers:
        providers = _providers_from(detect_tools(), Path.home())
    if not providers:
        print(
            "No CLI detected. Use --for opencode|claude|gemini|generic.",
            file=sys.stderr,
        )
        return 1

    installed = []
    for provider in dict.fromkeys(providers):
        if args.dry_run:
            print(f"[dry-run] would install skill for {provider}")
            continue
        target = install_skill(provider, args.dir, global_=not args.local)
        print(f"{provider}: {target}")
        installed.append(target)

    if installed:
        print(
            "\nDone. Restart the chat/OpenCode session so the `waker` skill is loaded."
        )
        print("Live progress: waker watch")
        print('Or ask "progress" in chat — the agent will paste the status table.')
    return 0


def cmd_status(args) -> int:
    if args.run:
        paths = RunPaths(args.repo, args.run)
        state = RunState.load(paths.state)
        ledger = read_json(paths.ledger) if paths.ledger.exists() else {"tasks": {}}
    else:
        state, ledger, _ = load_latest(args.repo)
    if args.format == "json":
        phase = phase_snapshot(state, ledger)
        payload = {
            "run_id": state.run_id,
            "status": state.status,
            "diagnosis": state.diagnosis,
            "kicks": state.kicks,
            "max_kicks": state.max_kicks,
            "profile": state.profile,
            "elapsed": round(state.elapsed, 1),
            "timeouts": {
                "turn_timeout": state.turn_timeout,
                "max_wall_clock": state.max_wall_clock,
                "verify_timeout": state.verify_timeout,
                "freeze_after": state.freeze_after,
            },
            "phase": phase,
            "phases": phase["phases"] if phase else [],
            "cost_usd": round(state.cost_usd, 6),
            "max_cost_usd": state.max_cost_usd,
            "tasks": ledger.get("tasks", {}),
            "test": ledger.get("test", {}),
            "quality": ledger.get("quality", {}),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(state, ledger))
    return 0


def cmd_watch(args) -> int:
    if args.window:
        from .ui import open_watch_window

        if open_watch_window(args.repo, args.run, no_fx=args.no_fx, hold=True):
            print("Waker Cyber-Deck opened in a separate terminal.")
            return 0
        print("could not open a separate window; falling back to this terminal.", file=sys.stderr)
    try:
        watch_run(
            args.repo,
            args.run,
            interval=args.interval,
            no_fx=args.no_fx,
            mini=args.mini,
            hold=getattr(args, "hold", False),
        )
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


def cmd_doctor(args) -> int:
    return doctor_module.report(as_json=args.json, inject_test=args.inject_test)


def cmd_dashboard(args) -> int:
    if args.out:
        target = write_static(args.repo, args.out, args.run)
        print(f"dashboard: {target}")
        return 0
    serve_dashboard(
        args.repo,
        run_id=args.run,
        host=args.host,
        port=args.port,
        open_browser=args.open_browser,
    )
    return 0


def cmd_detect(args) -> int:
    from .detect import detect_test_commands

    results = detect_test_commands(args.repo)
    if args.json:
        print(json.dumps([item.to_dict() for item in results], ensure_ascii=False, indent=2))
    elif not results:
        print(
            "no test runner detected. Use --test to specify one.",
            file=sys.stderr,
        )
    else:
        for item in results:
            print(f"{item.confidence:3d}%  {item.command:<24} ({item.source})")
    return 0 if results else 1


def _audit_exit(result, strict: bool) -> int:
    if result.errors:
        return 1
    if result.errors_count or (strict and result.warnings_count):
        return 2
    return 0


_NUMERIC_OVERRIDES = {
    "max_function_lines": "max_function_lines",
    "max_module_lines": "max_module_lines",
    "max_complexity": "max_cyclomatic_complexity",
    "max_nesting": "max_nesting_depth",
    "max_parameters": "max_parameters",
}
_GATE_OVERRIDES = {
    "tests": "enable_tests",
    "types": "enable_types",
    "comments": "enable_comments",
    "arch": "enable_arch",
    "dead_code": "enable_dead_code",
    "deps": "enable_deps",
    "security": "enable_security",
}


def _audit_config(args) -> tuple[AntiSlopConfig, str]:
    base = AntiSlopConfig()
    overrides: dict = {}
    baseline_ref = args.baseline or "HEAD"
    baseline_file = args.baseline_file
    if baseline_file is None and str(baseline_ref).lower().endswith(".json"):
        baseline_file = baseline_ref
        baseline_ref = "HEAD"
    for attr, key in _NUMERIC_OVERRIDES.items():
        value = getattr(args, attr)
        if value is not None:
            overrides[key] = value
    if args.paths:
        overrides["paths"] = tuple(args.paths)
    if args.exclude:
        overrides["exclude"] = (*base.exclude, *args.exclude)
    if baseline_file:
        overrides["baseline"] = baseline_file
    if args.no_baseline:
        overrides["baseline"] = "off"
    for attr, key in _GATE_OVERRIDES.items():
        if getattr(args, attr):
            overrides[key] = True
    if args.all_gates:
        overrides.update({key: True for key in _GATE_OVERRIDES.values()})
        overrides["enable_core"] = True
    return base.with_overrides(**overrides), baseline_ref


def _audit_scan(args, config: AntiSlopConfig, baseline_ref: str):
    return scan_paths(
        args.repo,
        paths=args.paths,
        config=config,
        changed_only=not args.all,
        baseline_ref=baseline_ref,
        use_baseline=not args.no_baseline,
    )


def _audit_fix(args, result, config, baseline_ref: str):
    if not args.fix:
        return result
    from .gate import fix_paths

    fixes = fix_paths(args.repo, result.findings, dry_run=args.dry_run)
    changed = [item for item in fixes if item.changed]
    label = "would fix" if args.dry_run else "fixed"
    print(f"autofix: {label} {len(changed)} file(s)", file=sys.stderr)
    if changed and not args.dry_run:
        return _audit_scan(args, config, baseline_ref)
    return result


def _audit_external_files(args, baseline_ref: str) -> list[str]:
    from . import evidence as evidence_module

    if args.paths:
        return list(args.paths)
    if args.all:
        return [
            str(path.relative_to(Path(args.repo).resolve()))
            for path in Path(args.repo).resolve().rglob("*")
            if path.is_file()
        ]
    try:
        return evidence_module.changed_files(args.repo, baseline_ref)
    except OSError:
        return []


def _audit_external(args, result, baseline_ref: str):
    if not args.external:
        return result
    from .gate import badge_markdown, grade_for, score_findings
    from .gate.external import run_external_linters

    external = run_external_linters(
        args.repo, _audit_external_files(args, baseline_ref)
    )
    result.findings.extend(external.findings)
    for message in external.errors:
        print(f"external: {message}", file=sys.stderr)
    result.score = score_findings(result.actionable)
    result.grade = grade_for(result.score)
    result.badge = badge_markdown(result.score)
    return result


def _audit_write_baseline(args, result, config) -> int | None:
    if not args.write_baseline:
        return None
    target = baseline_path(args.repo, config)
    if target is None:
        print("error: baseline is disabled (--no-baseline)", file=sys.stderr)
        return 3
    write_baseline(target, result.findings)
    print(f"baseline: {target}")
    print(f"wrote {len(result.findings)} finding(s)")
    return 0


def _audit_markdown(result) -> None:
    actionable = [finding for finding in result.findings if not finding.baseline]
    print(
        f"Anti-Slop Audit \u2014 {len(actionable)} finding(s) "
        f"({result.errors_count} blocking, {result.warnings_count} warning)"
    )
    print(f"Cleanliness: {result.score}/100 ({result.grade})")
    if result.files_scanned or result.files_skipped:
        print(
            f"Files: {result.files_scanned} scanned, "
            f"{result.files_skipped} skipped \u00b7 {result.duration_ms} ms"
        )
    if result.baseline_suppressed:
        print(f"Baseline: {result.baseline_suppressed} legacy finding(s) suppressed")
    order = {"error": 0, "warning": 1, "info": 2}
    actionable.sort(
        key=lambda finding: (
            order.get(finding.severity, 3),
            finding.path,
            finding.line,
            finding.rule,
        )
    )
    for finding in actionable:
        print(
            f"{finding.path}:{finding.line}:{finding.col}  "
            f"{finding.rule}  {finding.severity}  {finding.message}"
        )
        if finding.suggestion:
            print(f"  Fix: {finding.suggestion}")
    print(result.badge)


def _audit_output(args, result) -> int:
    if args.format in {"badge"} or args.badge:
        print(result.badge)
        return _audit_exit(result, args.strict)
    if args.format == "json":
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    elif args.format == "sarif":
        print(json.dumps(to_sarif(result), ensure_ascii=False, indent=2))
    else:
        _audit_markdown(result)
    return _audit_exit(result, args.strict)


def cmd_audit(args) -> int:
    try:
        config, baseline_ref = _audit_config(args)
        result = _audit_scan(args, config, baseline_ref)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    result = _audit_fix(args, result, config, baseline_ref)
    result = _audit_external(args, result, baseline_ref)
    for message in result.errors:
        print(f"scan error: {message}", file=sys.stderr)
    code = _audit_write_baseline(args, result, config)
    if code is not None:
        return code
    return _audit_output(args, result)


def cmd_vault_init(args) -> int:
    vault = Vault.create(args.repo, vault_id=args.id, base_dir=args.vault_dir)
    payload = {
        "vault_id": vault.vault_id,
        "path": str(vault.path),
        "repo": vault.manifest["repo"],
        "created_at": vault.manifest["created_at"],
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"vault_id : {vault.vault_id}")
        print(f"path     : {vault.path}")
        print(f"repo     : {vault.manifest['repo']}")
    return 0


def cmd_vault_add(args) -> int:
    vault = Vault.load(args.vault, base_dir=args.vault_dir)
    entry = vault.add_suite(
        args.suite,
        args.files,
        task=args.task,
        baseline=args.baseline,
        timeout=args.timeout,
        leak=args.leak,
    )
    payload = {
        "vault_id": vault.vault_id,
        "suite": args.suite,
        "files": [item["name"] for item in entry["files"]],
        "hash": entry["hash"],
        "baseline": entry["baseline"],
        "leak": entry["leak"],
        "validated": False,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"suite    : {args.suite}")
        print(f"files    : {len(entry['files'])}")
        print(f"hash     : {entry['hash']}")
        print(f"baseline : {entry['baseline']}")
        print("validated: false (run `waker vault validate` before start)")
    return 0


def cmd_vault_list(args) -> int:
    vault = Vault.load(args.vault, base_dir=args.vault_dir)
    rows = vault.summary()
    if args.json:
        print(
            json.dumps(
                {
                    "vault_id": vault.vault_id,
                    "path": str(vault.path),
                    "repo": vault.manifest.get("repo"),
                    "suites": rows,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if not rows:
        print("(empty vault)")
        return 0
    print(f"{'suite':<16} {'task':<8} {'files':<6} {'hash':<18} {'validated':<10} leak")
    for row in rows:
        print(
            f"{row['suite']:<16} {str(row['task'] or '-'):<8} {row['files']:<6} "
            f"{row['hash']:<18} {str(row['validated']):<10} {row['leak']}"
        )
    return 0


def cmd_vault_rm(args) -> int:
    if not args.yes:
        print("use --yes to remove the suite from the vault", file=sys.stderr)
        return 2
    vault = Vault.load(args.vault, base_dir=args.vault_dir)
    removed = vault.remove_suite(args.suite)
    print(f"removed suite {args.suite}" if removed else f"no such suite {args.suite}")
    return 0 if removed else 1


def cmd_vault_validate(args) -> int:
    vault = Vault.load(args.vault, base_dir=args.vault_dir)
    results = validate_vault(vault, args.repo, suite=args.suite, runs=args.runs)
    payload = {
        "vault_id": vault.vault_id,
        "ok": all(result.ok for result in results),
        "results": [result.to_dict() for result in results],
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for result in results:
            status = "OK" if result.ok else "FAIL"
            print(
                f"{status:<4} {result.suite:<16} tests={result.tests:<3} "
                f"baseline={result.baseline} flaky={result.flaky}"
            )
            for message in result.messages:
                print(f"     - {message}")
    return 0 if payload["ok"] else 1


def cmd_report(args) -> int:
    if args.run:
        paths = RunPaths(args.repo, args.run)
    else:
        run_id = latest_run(args.repo)
        if not run_id:
            print("no runs yet", file=sys.stderr)
            return 1
        paths = RunPaths(args.repo, run_id)
    if not paths.report.exists():
        print("no report yet", file=sys.stderr)
        return 1
    print(paths.report.read_text(encoding="utf-8", errors="replace"))
    return 0


def _add_run_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--tasks")
    parser.add_argument("--prompt")
    parser.add_argument("--resume", default=None, help="run id to resume")
    parser.add_argument("--test", default=None)
    parser.add_argument(
        "--test-globs",
        action="append",
        default=None,
        help="test source glob to protect (repeatable)",
    )
    parser.add_argument(
        "--test-config-globs",
        action="append",
        default=None,
        help="test config glob to protect (repeatable)",
    )
    parser.add_argument(
        "--checkpoint",
        choices=["auto", "off", "required"],
        default="auto",
        help="checkpoint mode: auto, off, or required",
    )
    parser.add_argument("--agent", default=None, help="agent command for generic/pty adapter")
    parser.add_argument("--adapter", choices=["generic", "opencode", "claude", "pty"], default=None)
    parser.add_argument("--model", default=None, help="provider/model for OpenCode")
    parser.add_argument("--binary", default=None, help="CLI path (opencode/claude)")
    parser.add_argument("--permission-mode", default=None, help="Claude Code permission mode")
    parser.add_argument("--vault", default=None, help="hidden test vault id (blind)")
    parser.add_argument("--vault-dir", default=None, help="vault base dir (test/CI)")
    parser.add_argument(
        "--baseline",
        dest="slop_baseline",
        action="store_true",
        default=True,
        help="ignore pre-existing anti-slop debt in changed files (default)",
    )
    parser.add_argument(
        "--no-baseline",
        dest="slop_baseline",
        action="store_false",
        help="do not suppress pre-existing anti-slop debt",
    )
    parser.add_argument("--repo", default=".")
    parser.add_argument("--profile", choices=PROFILE_NAMES, default=None)
    parser.add_argument("--max-kicks", type=int, default=None)
    parser.add_argument("--max-cost", type=float, default=0.0, help="USD; 0 = disable cost guard")
    parser.add_argument("--full-suite-every", type=int, default=0, help="run the full suite every N kicks")
    parser.add_argument("--turn-timeout", type=float, default=None)
    parser.add_argument("--verify-timeout", type=float, default=None)
    parser.add_argument("--freeze-after", type=float, default=None)
    parser.add_argument("--max-wall-clock", type=float, default=None)
    parser.add_argument("--no-freeze-probe", action="store_true")
    parser.add_argument("--no-job", action="store_true")
    parser.add_argument("--run-id")
    parser.add_argument("--no-lint", action="store_true")


# ---------------------------------------------------------------------------
# Night Queue CLI (M2b: add / import / prepare / list / show)
# ---------------------------------------------------------------------------


def _queue_input_error(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 2


def _queue_next_job_id(spec: queue_store.QueueSpec) -> str:
    existing = {job.id for job in spec.jobs}
    number = 1
    while f"job-{number}" in existing:
        number += 1
    return f"job-{number}"


def _queue_state_job(
    job: queue_store.QueueJobSpec, order: int
) -> queue_store.QueueJobState:
    return queue_store.QueueJobState(
        status="draft",
        title=job.title,
        order=order,
        depends_on=list(job.depends_on),
    )


def _queue_sync_state(
    repo: Path,
    spec: queue_store.QueueSpec,
    state: queue_store.QueueState | None,
    *,
    replace: bool = False,
) -> queue_store.QueueState:
    if state is None or replace:
        fresh = queue_store.new_queue_state(repo, spec)
        if state is not None:
            fresh.queue_id = state.queue_id or fresh.queue_id
            fresh.created_at = state.created_at or fresh.created_at
        return fresh
    jobs: dict[str, queue_store.QueueJobState] = {}
    for index, job in enumerate(spec.jobs, 1):
        previous = state.jobs.get(job.id)
        if previous is not None:
            previous.title = job.title
            previous.order = index
            previous.depends_on = list(job.depends_on)
            jobs[job.id] = previous
        else:
            jobs[job.id] = _queue_state_job(job, index)
    state.jobs = jobs
    return state


def _queue_relative_contract(repo: Path, contract: Path) -> str:
    try:
        return contract.relative_to(repo).as_posix()
    except ValueError:
        return str(contract)


def _queue_issue_text(issue) -> str:
    task_id = getattr(issue, "task_id", None)
    prefix = f"[{task_id}] " if task_id else ""
    return f"{prefix}{getattr(issue, 'message', str(issue))}"


def _queue_lint_payload(issues) -> dict:
    errors = [
        _queue_issue_text(issue)
        for issue in issues
        if getattr(issue, "level", None) in {"error", "blocking"}
    ]
    warnings = [
        _queue_issue_text(issue)
        for issue in issues
        if getattr(issue, "level", None) == "warning"
    ]
    serialized = []
    for issue in issues:
        if hasattr(issue, "to_dict"):
            serialized.append(issue.to_dict())
        else:
            serialized.append(
                {
                    "level": getattr(issue, "level", "error"),
                    "task_id": getattr(issue, "task_id", None),
                    "message": getattr(issue, "message", str(issue)),
                }
            )
    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "issues": serialized,
    }


def _queue_apply_job_metadata(
    bundle: planner.PlanBundle,
    job: queue_store.QueueJobSpec,
) -> None:
    if not job.scope and not job.verify:
        return
    for task in bundle.tasks:
        if job.scope and not task.scope:
            task.scope = list(job.scope)
        if job.verify and not task.verify:
            task.verify = job.verify


def _queue_generate_opencode_contract(
    prompt: str,
    repo: Path,
    *,
    model: str | None = None,
) -> planner.PlanBundle:
    from . import llm_plan

    return llm_plan.generate_contract(
        prompt,
        repo,
        model=model,
        night_mode=True,
    )


def _queue_prepare_job(
    repo: Path,
    job: queue_store.QueueJobSpec,
    settings: queue_store.QueueSettings,
    rules: queue_rules.NightRules,
    state: queue_store.QueueState,
) -> tuple[bool, str]:
    paths = queue_store.queue_paths(repo)
    job_dir = paths.job_dir(job.id)
    job_dir.mkdir(parents=True, exist_ok=True)
    contract_file = paths.job_contract_file(job.id)
    lint_file = paths.job_lint_file(job.id)
    spec_file = paths.job_spec_file(job.id)
    contract_rel = _queue_relative_contract(repo, contract_file)
    profile_name = job.profile or settings.default_profile

    job_state = state.jobs.get(job.id)
    if job_state is None:
        job_state = _queue_state_job(job, len(state.jobs) + 1)
        state.jobs[job.id] = job_state
    job_state.title = job.title
    job_state.depends_on = list(job.depends_on)

    snapshot_written = False
    try:
        if job.tasks_file:
            source = repo / job.tasks_file
            bundle = planner.load_contract(source)
            snapshot_bytes = source.read_bytes()
        elif job.via == "rules":
            bundle = planner.parse_prompt(job.prompt or "")
            _queue_apply_job_metadata(bundle, job)
            bundle = planner.apply_phase_mode(bundle, job.phases, profile_name)
            if not bundle.all_tasks():
                raise ValueError("planner produced zero tasks")
            snapshot_bytes = planner.render_yaml(bundle).encode("utf-8")
        else:
            bundle = _queue_generate_opencode_contract(
                job.prompt or "",
                repo,
                model=job.model or settings.model,
            )
            if not bundle.all_tasks():
                raise ValueError("planner produced zero tasks")
            snapshot_bytes = planner.render_yaml(bundle).encode("utf-8")

        contract_file.write_bytes(snapshot_bytes)
        snapshot_written = True
        contract_hash = queue_store.contract_hash(contract_file)

        issues = planner.lint_contract(bundle, repo=repo)
        issues.extend(
            queue_rules.validate_night_contract(
                bundle,
                rules,
                profile=profile_name,
                has_vault=False,
            )
        )
        lint_payload = _queue_lint_payload(issues)
        write_json_atomic(lint_file, lint_payload)

        job_state.phase_count = len(bundle.phases)
        job_state.task_count = len(bundle.all_tasks())
        job_state.lint_errors = list(lint_payload["errors"])
        job_state.contract_path = contract_rel

        if planner.has_errors(issues) or queue_rules.has_blocking_issues(issues):
            job_state.status = "needs_input"
            job_state.contract_hash = None
            job_state.error = None
            message = "; ".join(lint_payload["errors"]) or "contract failed lint"
            return False, message

        job_state.status = "ready"
        job_state.contract_hash = contract_hash
        job_state.error = None
        write_json_atomic(spec_file, job.to_dict())
        return True, "ready"
    except (OSError, ValueError, RuntimeError, yaml.YAMLError) as exc:
        message = str(exc)
        job_state.status = "needs_input"
        job_state.error = message
        job_state.contract_hash = None
        job_state.lint_errors = []
        if snapshot_written:
            job_state.contract_path = contract_rel
        else:
            job_state.contract_path = None
            try:
                if contract_file.exists():
                    contract_file.unlink()
            except OSError:
                pass
        try:
            write_json_atomic(
                lint_file,
                {
                    "ok": False,
                    "errors": [message],
                    "warnings": [],
                    "issues": [
                        {
                            "level": "error",
                            "task_id": None,
                            "message": message,
                        }
                    ],
                },
            )
        except OSError:
            pass
        return False, message


def cmd_queue_add(args) -> int:
    repo = Path(args.repo).resolve()
    if bool(args.prompt) == bool(args.tasks):
        return _queue_input_error("specify exactly one of --prompt or --tasks")
    try:
        spec = queue_store.load_queue_spec(repo)
        state = queue_store.load_queue_state(repo, missing_ok=True)
        job_id = args.id or _queue_next_job_id(spec)
        job_data: dict[str, object] = {"id": job_id}
        if args.title is not None:
            job_data["title"] = args.title
        if args.prompt is not None:
            job_data["prompt"] = args.prompt
        if args.tasks is not None:
            job_data["tasks_file"] = args.tasks
        if args.scope:
            job_data["scope"] = args.scope
        if args.verify is not None:
            job_data["verify"] = args.verify
        if args.via is not None:
            job_data["via"] = args.via
        if args.phases is not None:
            job_data["phases"] = args.phases
        if args.profile is not None:
            job_data["profile"] = args.profile
        if args.adapter is not None:
            job_data["adapter"] = args.adapter
        if args.model is not None:
            job_data["model"] = args.model
        if args.test is not None:
            job_data["test"] = args.test
        if args.max_cost is not None:
            job_data["max_cost_usd"] = args.max_cost
        if args.max_kicks is not None:
            job_data["max_kicks"] = args.max_kicks
        if args.depends_on:
            job_data["depends_on"] = args.depends_on
        if args.on_failure is not None:
            job_data["on_failure"] = args.on_failure

        job = queue_store.QueueJobSpec.from_dict(job_data, repo=repo)
        combined = queue_store.QueueSpec.from_dict(
            {
                "version": 1,
                "settings": spec.settings.to_dict(),
                "jobs": [*[item.to_dict() for item in spec.jobs], job.to_dict()],
            },
            repo=repo,
        )
        state = _queue_sync_state(repo, combined, state)
        queue_store.save_queue_spec(repo, combined)
        state.updated_at = utcnow()
        queue_store.save_queue_state(repo, state)
    except (ValueError, OSError) as exc:
        return _queue_input_error(str(exc))
    print(f"added job {job.id}")
    return 0


def cmd_queue_import(args) -> int:
    repo = Path(args.repo).resolve()
    try:
        file_path = Path(args.file)
        if not file_path.is_absolute() and not file_path.exists():
            candidate = repo / file_path
            if candidate.exists():
                file_path = candidate
        text = file_path.read_text(encoding="utf-8-sig")
        raw = yaml.safe_load(text)
        if not isinstance(raw, dict):
            raise ValueError(f"import file {file_path} must be a mapping")
        imported = queue_store.QueueSpec.from_dict(raw, repo=repo)
        existing = queue_store.load_queue_spec(repo)
        state = queue_store.load_queue_state(repo, missing_ok=True)
        has_settings = "settings" in raw
        if args.replace:
            new_jobs = list(imported.jobs)
            new_settings = (
                imported.settings if has_settings else existing.settings
            )
        else:
            new_jobs = [*existing.jobs, *imported.jobs]
            new_settings = (
                imported.settings if has_settings else existing.settings
            )
        combined = queue_store.QueueSpec.from_dict(
            {
                "version": 1,
                "settings": new_settings.to_dict(),
                "jobs": [job.to_dict() for job in new_jobs],
            },
            repo=repo,
        )
        state = _queue_sync_state(
            repo, combined, state, replace=args.replace
        )
        queue_store.save_queue_spec(repo, combined)
        state.updated_at = utcnow()
        queue_store.save_queue_state(repo, state)
    except (OSError, yaml.YAMLError, ValueError) as exc:
        return _queue_input_error(str(exc))
    print(
        f"imported {len(imported.jobs)} job(s); "
        f"queue has {len(combined.jobs)} job(s)"
    )
    return 0


def cmd_queue_prepare(args) -> int:
    repo = Path(args.repo).resolve()
    try:
        spec = queue_store.load_queue_spec(repo)
        state = queue_store.load_queue_state(repo, missing_ok=True)
        rules = queue_rules.load_night_rules(repo)
    except (ValueError, OSError) as exc:
        return _queue_input_error(str(exc))

    if args.job:
        job = next((item for item in spec.jobs if item.id == args.job), None)
        if job is None:
            return _queue_input_error(f"unknown job id: {args.job}")
        selected = [job]
    else:
        selected = list(spec.jobs)

    if not selected:
        print("no queue jobs to prepare")
        return 0

    try:
        state = _queue_sync_state(repo, spec, state)
    except (ValueError, OSError) as exc:
        return _queue_input_error(str(exc))

    failures = 0
    for job in selected:
        ok, message = _queue_prepare_job(
            repo, job, spec.settings, rules, state
        )
        job_state = state.jobs[job.id]
        try:
            queue_store.append_event(
                repo,
                {
                    "ts": utcnow(),
                    "event": "job.prepared" if ok else "job.needs_input",
                    "job_id": job.id,
                    "status": job_state.status,
                    "message": message,
                },
            )
        except OSError:
            pass
        if ok:
            print(f"{job.id}: {job_state.status}")
        else:
            print(
                f"{job.id}: {job_state.status} — {message}",
                file=sys.stderr,
            )
            failures += 1

    state.updated_at = utcnow()
    try:
        queue_store.save_queue_state(repo, state)
    except (ValueError, OSError) as exc:
        return _queue_input_error(str(exc))
    return 0 if failures == 0 else 2


def _queue_list_rows(
    spec: queue_store.QueueSpec,
    state: queue_store.QueueState | None,
) -> list[dict]:
    rows = []
    for job in spec.jobs:
        job_state = state.jobs.get(job.id) if state is not None else None
        status = (
            "skipped"
            if not job.enabled
            else (job_state.status if job_state is not None else "draft")
        )
        rows.append(
            {
                "id": job.id,
                "title": job.title,
                "status": status,
                "enabled": job.enabled,
                "phases": job_state.phase_count if job_state else None,
                "tasks": job_state.task_count if job_state else None,
                "lint_errors": (
                    list(job_state.lint_errors) if job_state else []
                ),
                "lint_count": (
                    len(job_state.lint_errors) if job_state else 0
                ),
                "depends_on": list(job.depends_on),
                "attempt": job_state.attempt if job_state else 0,
                "resume_count": (
                    job_state.resume_count if job_state else 0
                ),
                "armed_by": job_state.armed_by if job_state else None,
                "approved_at": (
                    job_state.approved_at if job_state else None
                ),
                "spec_hash": job_state.spec_hash if job_state else None,
                "contract_hash": (
                    job_state.contract_hash if job_state else None
                ),
            }
        )
    return rows


def cmd_queue_list(args) -> int:
    repo = Path(args.repo).resolve()
    try:
        spec = queue_store.load_queue_spec(repo)
        state = queue_store.load_queue_state(repo, missing_ok=True)
    except (ValueError, OSError) as exc:
        return _queue_input_error(str(exc))
    rows = _queue_list_rows(spec, state)
    if args.json:
        print(
            json.dumps(
                {
                    "version": spec.version,
                    "queue_id": state.queue_id if state else None,
                    "status": state.status if state else "idle",
                    "jobs": rows,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    print(
        "ID  TITLE  STATUS  PHASES  TASKS  LINT  ATTEMPT  RESUMES  "
        "ARMED_BY  APPROVED_AT  DEPENDS"
    )
    for row in rows:
        phases = "-" if row["phases"] is None else str(row["phases"])
        tasks = "-" if row["tasks"] is None else str(row["tasks"])
        depends = ",".join(row["depends_on"]) or "-"
        lint = (
            "ok"
            if not row["lint_errors"]
            else f"{len(row['lint_errors'])} error(s)"
        )
        armed_by = row["armed_by"] or "-"
        approved_at = row["approved_at"] or "-"
        print(
            f"{row['id']}  {row['title']}  {row['status']}  {phases}  "
            f"{tasks}  {lint}  {row['attempt']}  {row['resume_count']}  "
            f"{armed_by}  {approved_at}  {depends}"
        )
    return 0


def cmd_queue_show(args) -> int:
    repo = Path(args.repo).resolve()
    try:
        spec = queue_store.load_queue_spec(repo)
        state = queue_store.load_queue_state(repo, missing_ok=True)
    except (ValueError, OSError) as exc:
        return _queue_input_error(str(exc))
    job = next((item for item in spec.jobs if item.id == args.id), None)
    if job is None:
        return _queue_input_error(f"unknown job id: {args.id}")
    job_state = state.jobs.get(job.id) if state is not None else None
    status = (
        "skipped"
        if not job.enabled
        else (job_state.status if job_state is not None else "draft")
    )
    paths = queue_store.queue_paths(repo)
    lint = None
    lint_file = paths.job_lint_file(job.id)
    if lint_file.exists():
        try:
            lint = json.loads(lint_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return _queue_input_error(f"corrupt lint file {lint_file}: {exc}")
    contract_rel = _queue_relative_contract(
        repo, paths.job_contract_file(job.id)
    )
    contract_path = (
        job_state.contract_path
        if job_state is not None and job_state.contract_path
        else contract_rel
    )
    payload = {
        "id": job.id,
        "status": status,
        "enabled": job.enabled,
        "title": job.title,
        "spec": job.to_dict(),
        "state": job_state.to_dict() if job_state is not None else None,
        "contract_path": contract_path,
        "contract_hash": (
            job_state.contract_hash if job_state is not None else None
        ),
        "attempt": job_state.attempt if job_state is not None else 0,
        "resume_count": (
            job_state.resume_count if job_state is not None else 0
        ),
        "armed_by": job_state.armed_by if job_state is not None else None,
        "approved_at": (
            job_state.approved_at if job_state is not None else None
        ),
        "spec_hash": job_state.spec_hash if job_state is not None else None,
        "lint": lint,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print(f"Job: {job.id}")
    print(f"Title: {job.title}")
    print(f"Status: {status}")
    print(f"Enabled: {'yes' if job.enabled else 'no'}")
    print(f"Contract: {contract_path}")
    if job_state is not None and job_state.contract_hash:
        print(f"Contract hash: {job_state.contract_hash}")
    print(f"Attempt: {job_state.attempt if job_state is not None else 0}")
    print(
        "Resume count: "
        f"{job_state.resume_count if job_state is not None else 0}"
    )
    print(
        "Armed by: "
        f"{(job_state.armed_by if job_state is not None else None) or '-'}"
    )
    print(
        "Approved at: "
        f"{(job_state.approved_at if job_state is not None else None) or '-'}"
    )
    print(f"Depends on: {', '.join(job.depends_on) or '-'}")
    print("Spec:")
    print(
        yaml.safe_dump(
            job.to_dict(), sort_keys=False, allow_unicode=True
        ).rstrip()
    )
    print("Lint:")
    if lint is None:
        print("- not prepared")
    else:
        errors = lint.get("errors") or []
        warnings = lint.get("warnings") or []
        for item in errors:
            print(f"- ERROR: {item}")
        for item in warnings:
            print(f"- WARN: {item}")
        if not errors and not warnings:
            print("- OK")
    return 0


def _queue_operator() -> str:
    env = os.environ.get("WAKER_OPERATOR", "").strip()
    if env:
        return env
    try:
        return getpass.getuser()
    except Exception:
        return "unknown"


def _queue_verify_contract_for_arm(
    repo: Path,
    job: queue_store.QueueJobSpec,
    job_state: queue_store.QueueJobState,
    rules: queue_rules.NightRules,
    settings: queue_store.QueueSettings,
) -> tuple[str | None, str | None]:
    paths = queue_store.queue_paths(repo)
    contract_file = paths.job_contract_file(job.id)
    if not contract_file.exists():
        return None, f"missing contract snapshot {contract_file}"
    try:
        actual_hash = queue_store.contract_hash(contract_file)
    except OSError as exc:
        return None, f"cannot hash contract snapshot: {exc}"
    if not job_state.contract_hash or actual_hash != job_state.contract_hash:
        return None, "contract hash mismatch — run `waker queue prepare` again"
    try:
        bundle = planner.load_contract(contract_file)
    except (OSError, ValueError, RuntimeError, yaml.YAMLError) as exc:
        return None, f"cannot load contract snapshot: {exc}"
    try:
        issues = planner.lint_contract(bundle, repo=repo)
        issues.extend(
            queue_rules.validate_night_contract(
                bundle,
                rules,
                profile=job.profile or settings.default_profile,
                has_vault=False,
            )
        )
    except (OSError, ValueError, RuntimeError) as exc:
        return None, f"re-lint failed: {exc}"
    if planner.has_errors(issues) or queue_rules.has_blocking_issues(issues):
        payload = _queue_lint_payload(issues)
        message = "; ".join(payload["errors"]) or "contract failed lint"
        return None, f"re-lint failed: {message}"
    return actual_hash, None


def _queue_apply_arm(
    repo: Path,
    selected: list[queue_store.QueueJobSpec],
    state: queue_store.QueueState,
    contract_hashes: dict[str, str],
    operator: str,
    now: str,
) -> str:
    paths = queue_store.queue_paths(repo)
    spec_hash = queue_store.snapshot_manifest(repo)
    manifest_rel = _queue_relative_contract(repo, paths.manifest_file)
    for job in selected:
        job_state = state.jobs[job.id]
        job_state.status = "armed"
        job_state.contract_hash = contract_hashes[job.id]
        job_state.spec_hash = spec_hash
        job_state.manifest_path = manifest_rel
        job_state.armed_by = operator
        job_state.approved_at = now
        job_state.error = None
    state.status = "armed"
    state.spec_hash = spec_hash
    state.manifest_path = manifest_rel
    state.armed_by = operator
    state.approved_at = now
    state.updated_at = now
    queue_store.save_queue_state(repo, state)
    for job in selected:
        try:
            queue_store.append_event(
                repo,
                {
                    "ts": now,
                    "event": "job.armed",
                    "job_id": job.id,
                    "armed_by": operator,
                    "spec_hash": spec_hash,
                },
            )
        except OSError:
            pass
    return spec_hash


def cmd_queue_arm(args) -> int:
    repo = Path(args.repo).resolve()
    if args.all and args.ids:
        return _queue_input_error("use either --all or explicit job ids, not both")
    if args.ready_only and not args.all:
        return _queue_input_error("--ready-only requires --all")
    if not args.all and not args.ids:
        return _queue_input_error("specify --all or at least one job id")
    try:
        spec = queue_store.load_queue_spec(repo)
        state = queue_store.load_queue_state(repo, missing_ok=True)
        rules = queue_rules.load_night_rules(repo)
    except (ValueError, OSError) as exc:
        return _queue_input_error(str(exc))

    def job_status(job_id: str) -> str:
        if state is None or job_id not in state.jobs:
            return "draft"
        return state.jobs[job_id].status

    selected: list[queue_store.QueueJobSpec] = []
    blockers: list[str] = []
    skipped: list[str] = []
    if args.all:
        for job in spec.jobs:
            if not job.enabled:
                skipped.append(f"{job.id} (skipped/disabled)")
                continue
            status = job_status(job.id)
            if status == "ready":
                selected.append(job)
            elif args.ready_only:
                skipped.append(f"{job.id} ({status})")
            else:
                blockers.append(f"{job.id} ({status})")
        if blockers and not args.ready_only:
            return _queue_input_error(
                "cannot arm --all; not ready: " + ", ".join(blockers)
            )
    else:
        by_id = {job.id: job for job in spec.jobs}
        seen: set[str] = set()
        for job_id in args.ids:
            if job_id in seen:
                continue
            seen.add(job_id)
            job = by_id.get(job_id)
            if job is None:
                return _queue_input_error(f"unknown job id: {job_id}")
            if not job.enabled:
                return _queue_input_error(
                    f"job {job.id} is disabled/skipped; cannot arm"
                )
            status = job_status(job.id)
            if status != "ready":
                return _queue_input_error(
                    f"job {job.id} is not ready (status: {status})"
                )
            selected.append(job)

    if state is None:
        # Explicit ids or --all with ready jobs cannot happen without state,
        # but keep the message clear if state was removed manually.
        if selected:
            return _queue_input_error(
                "queue state is missing; run `waker queue prepare` first"
            )
        for item in skipped:
            print(f"skipped: {item}")
        print("no ready jobs to arm")
        return 0

    if not selected:
        for item in skipped:
            print(f"skipped: {item}")
        print("no ready jobs to arm")
        return 0

    contract_hashes: dict[str, str] = {}
    for job in selected:
        job_state = state.jobs.get(job.id)
        if job_state is None:
            return _queue_input_error(
                f"job {job.id} has no state; run `waker queue prepare` first"
            )
        actual_hash, error = _queue_verify_contract_for_arm(
            repo, job, job_state, rules, spec.settings
        )
        if error or actual_hash is None:
            return _queue_input_error(f"job {job.id}: {error}")
        contract_hashes[job.id] = actual_hash

    operator = _queue_operator()
    now = utcnow()
    try:
        _queue_apply_arm(
            repo, selected, state, contract_hashes, operator, now
        )
    except (OSError, ValueError) as exc:
        return _queue_input_error(f"cannot arm queue: {exc}")

    print(
        f"armed {len(selected)} job(s): "
        + ", ".join(job.id for job in selected)
    )
    for item in skipped:
        print(f"skipped: {item}")
    return 0


def cmd_queue_unarm(args) -> int:
    repo = Path(args.repo).resolve()
    try:
        spec = queue_store.load_queue_spec(repo)
        state = queue_store.load_queue_state(repo, missing_ok=True)
    except (ValueError, OSError) as exc:
        return _queue_input_error(str(exc))
    job = next((item for item in spec.jobs if item.id == args.id), None)
    if job is None:
        return _queue_input_error(f"unknown job id: {args.id}")
    if state is None or args.id not in state.jobs:
        return _queue_input_error(
            f"job {args.id} is not armed (status: draft)"
        )
    job_state = state.jobs[args.id]
    if not job.enabled:
        return _queue_input_error(
            f"job {args.id} is skipped, not armed"
        )
    if job_state.status != "armed":
        return _queue_input_error(
            f"job {args.id} is not armed (status: {job_state.status})"
        )
    job_state.status = "ready"
    job_state.armed_by = None
    job_state.approved_at = None
    job_state.spec_hash = None
    job_state.manifest_path = None
    if not any(item.status == "armed" for item in state.jobs.values()):
        if state.status == "armed":
            state.status = "idle"
        state.armed_by = None
        state.approved_at = None
        state.spec_hash = None
        state.manifest_path = None
    now = utcnow()
    state.updated_at = now
    try:
        queue_store.save_queue_state(repo, state)
        queue_store.append_event(
            repo,
            {"ts": now, "event": "job.unarmed", "job_id": args.id},
        )
    except (OSError, ValueError) as exc:
        return _queue_input_error(str(exc))
    print(f"unarmed job {args.id}")
    return 0


def cmd_queue_remove(args) -> int:
    repo = Path(args.repo).resolve()
    try:
        spec = queue_store.load_queue_spec(repo)
        state = queue_store.load_queue_state(repo, missing_ok=True)
    except (ValueError, OSError) as exc:
        return _queue_input_error(str(exc))
    job = next((item for item in spec.jobs if item.id == args.id), None)
    if job is None:
        return _queue_input_error(f"unknown job id: {args.id}")
    dependents = [
        other.id
        for other in spec.jobs
        if other.id != job.id and job.id in other.depends_on
    ]
    if dependents:
        return _queue_input_error(
            f"cannot remove job {job.id}: depended on by "
            + ", ".join(dependents)
        )
    job_state = state.jobs.get(job.id) if state is not None else None
    raw_status = job_state.status if job_state is not None else "draft"
    if raw_status in {"running", "interrupted", "armed"}:
        return _queue_input_error(
            f"cannot remove job {job.id} in status {raw_status}"
        )
    status = (
        "skipped"
        if not job.enabled
        else (job_state.status if job_state is not None else "draft")
    )
    allowed = {
        "draft",
        "needs_input",
        "ready",
        "done",
        "failed",
        "timeout",
        "cancelled",
        "blocked",
        "skipped",
    }
    if status not in allowed:
        return _queue_input_error(
            f"cannot remove job {job.id} in status {status}"
        )

    paths = queue_store.queue_paths(repo)
    jobs_root = (paths.root / "jobs").resolve()
    job_dir = paths.job_dir(job.id).resolve()
    if job_dir.parent != jobs_root:
        return _queue_input_error(
            f"refusing to remove unsafe job path {job_dir}"
        )
    remaining = [item for item in spec.jobs if item.id != job.id]
    try:
        new_spec = queue_store.QueueSpec.from_dict(
            {
                "version": 1,
                "settings": spec.settings.to_dict(),
                "jobs": [item.to_dict() for item in remaining],
            },
            repo=repo,
        )
    except ValueError as exc:
        return _queue_input_error(str(exc))
    try:
        if job_dir.exists():
            shutil.rmtree(job_dir)
        queue_store.save_queue_spec(repo, new_spec)
        if state is not None:
            state.jobs.pop(job.id, None)
            if state.current_job_id == job.id:
                state.current_job_id = None
                state.current_run_id = None
            state.updated_at = utcnow()
            queue_store.save_queue_state(repo, state)
        queue_store.append_event(
            repo,
            {
                "ts": utcnow(),
                "event": "job.removed",
                "job_id": job.id,
            },
        )
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"removed job {job.id}")
    return 0


def cmd_queue_retry(args) -> int:
    repo = Path(args.repo).resolve()
    try:
        spec = queue_store.load_queue_spec(repo)
        state = queue_store.load_queue_state(repo, missing_ok=True)
    except (ValueError, OSError) as exc:
        return _queue_input_error(str(exc))
    job = next((item for item in spec.jobs if item.id == args.id), None)
    if job is None:
        return _queue_input_error(f"unknown job id: {args.id}")
    if state is None or args.id not in state.jobs:
        return _queue_input_error(
            f"job {args.id} has no runtime state; run prepare first"
        )
    job_state = state.jobs[args.id]
    if job_state.status not in {"failed", "timeout", "interrupted"}:
        return _queue_input_error(
            f"cannot retry job {args.id} in status {job_state.status}"
        )

    paths = queue_store.queue_paths(repo)
    contract_file = paths.job_contract_file(job.id)

    def needs_prepare(message: str) -> int:
        job_state.status = "needs_input"
        job_state.error = message
        job_state.lint_errors = [message]
        state.updated_at = utcnow()
        try:
            queue_store.save_queue_state(repo, state)
            queue_store.append_event(
                repo,
                {
                    "ts": state.updated_at,
                    "event": "job.needs_input",
                    "job_id": job.id,
                    "message": message,
                },
            )
        except (OSError, ValueError):
            pass
        return _queue_input_error(f"job {job.id}: {message}")

    if not contract_file.exists():
        return needs_prepare(
            "missing contract snapshot; run `waker queue prepare` again"
        )
    try:
        actual_hash = queue_store.contract_hash(contract_file)
    except OSError as exc:
        return needs_prepare(f"cannot hash contract snapshot: {exc}")
    if not job_state.contract_hash or actual_hash != job_state.contract_hash:
        return needs_prepare(
            "contract hash mismatch; run `waker queue prepare` again"
        )

    rules = None
    if args.arm:
        try:
            rules = queue_rules.load_night_rules(repo)
        except (ValueError, OSError) as exc:
            return _queue_input_error(str(exc))
        _, error = _queue_verify_contract_for_arm(
            repo, job, job_state, rules, spec.settings
        )
        if error:
            return needs_prepare(error)

    job_state.attempt += 1
    job_state.resume_count = 0
    job_state.error = None
    job_state.lint_errors = []
    job_state.run_id = None
    job_state.run_dir = None
    job_state.report_path = None
    job_state.started_at = None
    job_state.ended_at = None
    job_state.diagnosis = None
    job_state.exit_code = None

    now = utcnow()
    if args.arm:
        operator = _queue_operator()
        try:
            _queue_apply_arm(
                repo,
                [job],
                state,
                {job.id: actual_hash},
                operator,
                now,
            )
        except (OSError, ValueError) as exc:
            return _queue_input_error(f"cannot arm retried job: {exc}")
    else:
        job_state.status = "ready"
        job_state.armed_by = None
        job_state.approved_at = None
        job_state.spec_hash = None
        job_state.manifest_path = None
        state.updated_at = now
        try:
            queue_store.save_queue_state(repo, state)
        except (OSError, ValueError) as exc:
            return _queue_input_error(str(exc))

    try:
        queue_store.append_event(
            repo,
            {
                "ts": now,
                "event": "job.retried",
                "job_id": job.id,
                "attempt": job_state.attempt,
                "status": job_state.status,
                "resume_count": job_state.resume_count,
            },
        )
    except OSError:
        pass
    print(
        f"retried job {job.id}: attempt {job_state.attempt}, "
        f"status {job_state.status}"
    )
    if not args.arm:
        print(f"next: waker queue arm {job.id}")
    return 0


def _open_queue_watch_cli(repo: Path) -> str:
    try:
        from .ui_queue import open_queue_watch_window

        outcome = open_queue_watch_window(repo)
    except Exception:
        outcome = "unavailable"
    if outcome == "opened":
        print("Waker All-Nighter opened in a separate terminal.")
    elif outcome == "already_open":
        print("Waker All-Nighter window is already open.")
    else:
        print(
            "warning: could not open the All-Nighter window.",
            file=sys.stderr,
        )
    return outcome


def cmd_queue_run(args) -> int:
    repo = Path(args.repo).resolve()
    if args.window is not None:
        try:
            queue_store.parse_window(args.window)
        except ValueError as exc:
            return _queue_input_error(str(exc))
    if args.detach:
        try:
            state = queue_store.load_queue_state(repo)
        except (ValueError, OSError) as exc:
            return _queue_input_error(str(exc))
        if state is None:
            return _queue_input_error(
                "queue state is missing; prepare and arm the queue first"
            )
        extra: list[str] = []
        if args.continue_on_failure:
            extra.append("--continue-on-failure")
        if args.poll_interval is not None:
            extra.extend(["--poll-interval", str(args.poll_interval)])
        if args.window is not None:
            extra.extend(["--window", args.window])
        if getattr(args, "bypass_window", False):
            extra.append("--now")
        if args.profile is not None:
            extra.extend(["--profile", args.profile])
        if getattr(args, "max_total_cost", None) is not None:
            extra.extend(["--max-total-cost", str(args.max_total_cost)])
        try:
            record = queue_store.start_queue_detached(
                repo, state.queue_id, extra
            )
        except Exception as exc:
            print(
                f"error: failed to start queue daemon: {exc}",
                file=sys.stderr,
            )
            return 1
        print(json.dumps(record, ensure_ascii=False, indent=2))
        if _should_open_watch_window(args):
            _open_queue_watch_cli(repo)
        return 0

    if _should_open_watch_window(args):
        _open_queue_watch_cli(repo)
    try:
        final = queue_store.run_queue(
            repo,
            continue_on_failure=(
                True if args.continue_on_failure else None
            ),
            poll_interval=args.poll_interval,
            window=args.window,
            bypass_window=bool(getattr(args, "bypass_window", False)),
            profile=args.profile,
            max_total_cost_usd=getattr(args, "max_total_cost", None),
        )
    except (
        ValueError,
        OSError,
        RepoLockError,
        queue_store.QueueLockBusy,
    ) as exc:
        return _queue_input_error(str(exc))
    print(f"queue {final.queue_id}: {final.status}")
    if final.pause_reason:
        print(f"pause_reason: {final.pause_reason}")
    if final.status == "completed":
        return 0
    if final.status == "paused" and final.pause_reason == "external_run":
        return 2
    return 1


def cmd_queue_pause(args) -> int:
    repo = Path(args.repo).resolve()
    try:
        outcome, state = queue_store.request_queue_pause(repo)
    except (ValueError, OSError) as exc:
        return _queue_input_error(str(exc))
    print(
        f"queue {state.queue_id}: "
        f"{outcome if outcome == 'requested' else state.status}"
    )
    if outcome == "requested":
        print("pause requested: current job will finish first")
    return 0


def cmd_queue_stop(args) -> int:
    repo = Path(args.repo).resolve()
    try:
        state = queue_store.request_queue_stop(
            repo,
            now=bool(getattr(args, "now", False)),
            timeout=float(getattr(args, "timeout", 3.0)),
        )
    except (ValueError, OSError) as exc:
        return _queue_input_error(str(exc))
    print(f"queue {state.queue_id}: {state.status}")
    return 0


def cmd_queue_report(args) -> int:
    repo = Path(args.repo).resolve()
    try:
        payload = queue_store.collect_queue_report(repo)
    except (ValueError, OSError) as exc:
        return _queue_input_error(str(exc))
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print(queue_store.render_queue_report_md(payload), end="")
    return 0


def cmd_queue_watch(args) -> int:
    from .ui_queue import watch_queue

    repo = Path(args.repo).resolve()
    if getattr(args, "window", False):
        from .ui_queue import open_queue_watch_window

        try:
            outcome = open_queue_watch_window(
                repo,
                no_fx=bool(getattr(args, "no_fx", False)),
            )
        except Exception:
            outcome = "unavailable"
        if outcome == "opened":
            print("Waker All-Nighter opened in a separate terminal.")
            return 0
        if outcome == "already_open":
            print("Waker All-Nighter window is already open.")
            return 0
        print(
            "warning: could not open the All-Nighter window; "
            "falling back to this terminal.",
            file=sys.stderr,
        )
    try:
        watch_queue(
            repo,
            interval=float(getattr(args, "interval", 1.0)),
            no_fx=bool(getattr(args, "no_fx", False)),
            mini=bool(getattr(args, "mini", False)),
            hold=bool(getattr(args, "hold", False)),
        )
    except (ValueError, OSError) as exc:
        return _queue_input_error(str(exc))
    return 0


def cmd_queue_status(args) -> int:
    repo = Path(args.repo).resolve()
    try:
        payload = queue_store.collect_queue_status(repo)
    except (ValueError, OSError) as exc:
        return _queue_input_error(str(exc))
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print(f"Queue: {payload['queue_id'] or '-'} ({payload['status']})")
    if payload.get("pause_reason"):
        print(f"Pause reason: {payload['pause_reason']}")
    print(
        "Lock alive: "
        f"{'yes' if payload['lock_alive'] else 'no'} | "
        f"Daemon alive: {'yes' if payload['daemon_alive'] else 'no'}"
    )
    if payload.get("current_job_id"):
        print(
            f"Current job: {payload['current_job_id']} "
            f"(run {payload.get('current_run_id') or '-'})"
        )
    current_run = payload.get("current_run")
    if isinstance(current_run, dict):
        print(
            "Current run: "
            f"{current_run.get('status', '?')} / "
            f"{current_run.get('diagnosis', '-')} | "
            f"cost {current_run.get('cost_usd', 0)} | "
            f"kicks {current_run.get('kicks', 0)}"
        )
    print(f"Total cost: ${float(payload.get('total_cost_usd') or 0):.4f}")
    print("ID  STATUS  ATTEMPT  RESUMES  RUN  ARMED_BY")
    for job in payload["jobs"]:
        print(
            f"{job['id']}  {job['status']}  {job['attempt']}  "
            f"{job['resume_count']}  {job.get('run_id') or '-'}  "
            f"{job.get('armed_by') or '-'}"
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):  # pragma: no cover - exotic stream
                pass
    parser = build_parser()
    args = parser.parse_args(argv)
    notice = update.check_for_update() if update.should_check() else None
    try:
        code = int(args.func(args))
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        code = 1
    except (ValueError, FileExistsError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        code = 1
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        code = 1
    if notice:
        update.print_notice(notice)
    return code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
