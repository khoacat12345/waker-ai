"""Read-only anti-slop scanner."""

from __future__ import annotations

import ast
import os
import re
import time
from pathlib import Path

from .. import evidence, globs, winproc
from .baseline import baseline_path, load_baseline, suppress_known
from .config import AntiSlopConfig
from .graph import build_graph
from .model import Finding, ScanResult, badge_markdown, grade_for, score_findings
from .rules.architecture import architecture_findings
from .rules.common import make_finding
from .rules.comments import comment_findings
from .rules.complexity import complexity_findings
from .rules.dead_code import dead_code_findings
from .rules.duplicates import (
    Block,
    collect_blocks,
    copy_paste_findings,
    duplicate_symbol_findings,
)
from .rules.exceptions import silent_exception_findings
from .rules.growth import growth_findings
from .rules.packages import package_findings
from .rules.security import security_findings
from .rules.tests import test_findings
from .rules.types import type_findings
from .symbols import analyze_files, parse_entry_points

MAX_FILE_BYTES = 2 * 1024 * 1024
SUPPRESS_RE = re.compile(
    r"#\s*waker:\s*ignore\[(?P<rules>[A-Za-z0-9_,\s]+)\]\s+"
    r"reason\s*=\s*[\"'](?P<reason>.+?)[\"']"
)


def _is_git_repo(repo: Path) -> bool:
    result = winproc.run(
        ["git", "-C", str(repo), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        check=False,
    )
    return result.returncode == 0


def _safe_relative(repo: Path, path: Path) -> str | None:
    try:
        resolved = path.resolve()
        resolved.relative_to(repo.resolve())
    except (OSError, ValueError):
        return None
    return globs.normalize(str(resolved.relative_to(repo.resolve())))


def _all_python_files(repo: Path) -> list[Path]:
    """Fast tracked/untracked walk; falls back to a pruned os.walk."""
    top = winproc.run(
        ["git", "-C", str(repo), "rev-parse", "--show-toplevel"],
        capture_output=True,
        check=False,
    )
    is_worktree_root = False
    if top.returncode == 0:
        try:
            is_worktree_root = Path(
                top.stdout.decode("utf-8", errors="replace").strip()
            ).resolve() == repo.resolve()
        except OSError:
            is_worktree_root = False
    if is_worktree_root:
        result = winproc.run(
            [
                "git",
                "-C",
                str(repo),
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
                "--",
                "*.py",
            ],
            capture_output=True,
            check=False,
        )
        if result.returncode == 0:
            names = [
                name
                for name in result.stdout.decode("utf-8", errors="replace").split("\0")
                if name.endswith(".py")
            ]
            return [repo / name for name in names]

    skip = {".git", ".venv", "venv", "build", "dist", "node_modules", "__pycache__"}
    found: list[Path] = []
    for current, dirs, files in os.walk(repo):
        dirs[:] = [name for name in dirs if name not in skip]
        for name in files:
            if name.endswith(".py"):
                found.append(Path(current) / name)
    return found


def _candidate_files(
    repo: Path,
    config: AntiSlopConfig,
    changed_only: bool,
    baseline_ref: str,
) -> tuple[list[Path], int]:
    if changed_only:
        names = evidence.changed_files(repo, baseline_ref)
        candidates = [repo / name for name in names if name.endswith(".py")]
    else:
        candidates = _all_python_files(repo)
    included: list[Path] = []
    skipped = 0
    for path in candidates:
        relative = _safe_relative(repo, path)
        if relative is None or not path.exists():
            skipped += 1
            continue
        if not config.included(relative):
            skipped += 1
            continue
        if path.is_symlink():
            skipped += 1
            continue
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                skipped += 1
                continue
        except OSError:
            skipped += 1
            continue
        included.append(path)
    return sorted(included, key=lambda item: str(item)), skipped


def _suppressions(source: str) -> dict[int, set[str]]:
    suppressions: dict[int, set[str]] = {}
    for number, line in enumerate(source.splitlines(), 1):
        match = SUPPRESS_RE.search(line)
        if not match:
            continue
        rules = {
            item.strip()
            for item in match.group("rules").split(",")
            if item.strip()
        }
        if rules:
            suppressions[number] = rules
    return suppressions


def _is_suppressed(
    finding: Finding, suppressions: dict[str, dict[int, set[str]]]
) -> bool:
    per_file = suppressions.get(finding.path, {})
    for line in (finding.line, finding.line + 1, finding.line - 1):
        if finding.rule in per_file.get(line, set()):
            return True
    return False


def _selected_files(
    root: Path,
    paths: list[str] | None,
    cfg: AntiSlopConfig,
    changed_only: bool,
    baseline_ref: str,
) -> tuple[list[Path], int]:
    if not paths:
        return _candidate_files(root, cfg, changed_only, baseline_ref)
    candidates = [root / path for path in paths]
    files: list[Path] = []
    for path in candidates:
        relative = _safe_relative(root, path)
        if relative and path.exists() and cfg.included(relative):
            files.append(path)
    return files, len(candidates) - len(files)


def _scan_source_rules(
    root: Path,
    relative: str,
    source: str,
    tree: ast.Module,
    cfg: AntiSlopConfig,
    baseline_ref: str,
    growth_paths: set[str],
) -> tuple[list[Finding], list[Block]]:
    local: list[Finding] = []
    blocks: list[Block] = []
    is_test = cfg.is_test_path(relative)
    if cfg.enable_core and not is_test:
        local.extend(duplicate_symbol_findings(tree, relative, cfg))
        local.extend(silent_exception_findings(tree, relative, cfg))
        local.extend(complexity_findings(tree, relative, source, cfg))
        if relative in growth_paths:
            local.extend(
                growth_findings(root, relative, source, baseline_ref, cfg)
            )
        blocks.extend(collect_blocks(tree, relative, cfg))
    if cfg.enable_tests and is_test:
        local.extend(test_findings(tree, relative, source, cfg))
    if cfg.enable_types and not is_test:
        local.extend(type_findings(tree, relative, source, cfg))
    if cfg.enable_comments:
        local.extend(comment_findings(tree, relative, source, cfg))
    if cfg.enable_security and not is_test:
        local.extend(security_findings(tree, relative, source, cfg))
    return local, blocks


def _scan_file(
    root: Path,
    path: Path,
    cfg: AntiSlopConfig,
    baseline_ref: str,
    growth_paths: set[str],
    result: ScanResult,
    suppression_map: dict[str, dict[int, set[str]]],
    selected_paths: set[str],
) -> list[Block]:
    relative = _safe_relative(root, path)
    if relative is None:
        result.files_skipped += 1
        return []
    selected_paths.add(relative)
    try:
        source = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as exc:
        result.errors.append(f"{relative}: {exc}")
        return []
    result.files_scanned += 1
    suppression_map[relative] = _suppressions(source)
    try:
        tree = ast.parse(source, filename=relative)
    except SyntaxError as exc:
        finding = make_finding(
            "SLOP000",
            cfg,
            relative,
            exc.lineno or 1,
            exc.offset or 1,
            f"Syntax error: {exc.msg}",
            "Fix the syntax before running the gate.",
        )
        if finding:
            result.findings.append(finding)
        return []
    local, blocks = _scan_source_rules(
        root, relative, source, tree, cfg, baseline_ref, growth_paths
    )
    result.findings.extend(local)
    return blocks


def _production_paths(root: Path, cfg: AntiSlopConfig) -> list[Path]:
    production: list[Path] = []
    for path in _all_python_files(root):
        relative = _safe_relative(root, path)
        if relative is None or not cfg.included(relative):
            continue
        if cfg.is_test_path(relative):
            continue
        production.append(path)
    return production


def _analysis_bundle(root: Path, cfg: AntiSlopConfig, production: list[Path]):
    graph = (
        build_graph(root, production, cfg)
        if cfg.enable_arch or cfg.enable_dead_code
        else None
    )
    modules = (
        analyze_files(root, production, cfg)
        if cfg.enable_dead_code or cfg.enable_deps
        else {}
    )
    return graph, modules


def _arch_findings(
    graph,
    cfg: AntiSlopConfig,
    only_paths: set[str] | None,
) -> list[Finding]:
    if not cfg.enable_arch or graph is None:
        return []
    return architecture_findings(graph, cfg, only_paths=only_paths)


def _dead_findings(
    root: Path,
    graph,
    modules: dict,
    cfg: AntiSlopConfig,
    only_paths: set[str] | None,
) -> list[Finding]:
    if not cfg.enable_dead_code or not modules:
        return []
    return dead_code_findings(
        modules,
        cfg,
        entry_points=parse_entry_points(root),
        graph=graph,
        only_paths=only_paths,
    )


def _deps_findings(
    root: Path,
    modules: dict,
    cfg: AntiSlopConfig,
    baseline_ref: str,
    only_paths: set[str] | None,
) -> list[Finding]:
    if not cfg.enable_deps:
        return []
    return package_findings(
        root,
        modules,
        cfg,
        baseline_ref=baseline_ref,
        only_paths=only_paths,
    )


def _production_findings(
    root: Path,
    cfg: AntiSlopConfig,
    selected_paths: set[str],
    changed_only: bool,
    baseline_ref: str,
) -> list[Finding]:
    if not (cfg.enable_arch or cfg.enable_dead_code or cfg.enable_deps):
        return []
    production = _production_paths(root, cfg)
    graph, modules = _analysis_bundle(root, cfg, production)
    only_paths = selected_paths if changed_only else None
    findings = _arch_findings(graph, cfg, only_paths)
    findings.extend(_dead_findings(root, graph, modules, cfg, only_paths))
    findings.extend(
        _deps_findings(root, modules, cfg, baseline_ref, only_paths)
    )
    return findings


def _apply_baseline(
    root: Path,
    cfg: AntiSlopConfig,
    result: ScanResult,
    use_baseline: bool,
) -> None:
    if not use_baseline or cfg.baseline == "off":
        return
    try:
        known = load_baseline(baseline_path(root, cfg))
    except (OSError, ValueError) as exc:
        result.errors.append(f"baseline: {exc}")
        known = set()
    result.baseline_suppressed += suppress_known(result.findings, known)


def scan_paths(
    repo: str | Path = ".",
    *,
    paths: list[str] | None = None,
    config: AntiSlopConfig | None = None,
    changed_only: bool | None = None,
    baseline_ref: str = "HEAD",
    use_baseline: bool = True,
) -> ScanResult:
    started = time.perf_counter()
    root = Path(repo).resolve()
    cfg = config or AntiSlopConfig()
    cfg.validate()
    result = ScanResult()
    if changed_only is None:
        changed_only = cfg.changed_only
    if changed_only and not _is_git_repo(root):
        result.errors.append("changed-only audit requires a git repository; use --all")
        result.duration_ms = int((time.perf_counter() - started) * 1000)
        return result
    files, skipped = _selected_files(
        root, paths, cfg, changed_only, baseline_ref
    )
    result.files_skipped = skipped
    try:
        growth_paths = (
            set(evidence.changed_files(root, baseline_ref))
            if baseline_ref
            else set()
        )
    except OSError:
        growth_paths = set()
    suppression_map: dict[str, dict[int, set[str]]] = {}
    selected_paths: set[str] = set()
    all_blocks: list[Block] = []
    for path in files:
        all_blocks.extend(
            _scan_file(
                root,
                path,
                cfg,
                baseline_ref,
                growth_paths,
                result,
                suppression_map,
                selected_paths,
            )
        )
    result.findings.extend(copy_paste_findings(all_blocks, cfg))
    result.findings.extend(
        _production_findings(
            root,
            cfg,
            selected_paths,
            bool(changed_only),
            baseline_ref,
        )
    )
    result.findings = [
        finding
        for finding in result.findings
        if not _is_suppressed(finding, suppression_map)
    ]
    _apply_baseline(root, cfg, result, use_baseline)
    actionable = [finding for finding in result.findings if not finding.baseline]
    result.score = score_findings(actionable)
    result.grade = grade_for(result.score)
    result.badge = badge_markdown(result.score)
    result.duration_ms = int((time.perf_counter() - started) * 1000)
    return result


def scan_diff(
    repo: str | Path = ".",
    *,
    base: str = "HEAD",
    config: AntiSlopConfig | None = None,
    use_baseline: bool = True,
) -> ScanResult:
    return scan_paths(
        repo,
        config=config,
        changed_only=True,
        baseline_ref=base,
        use_baseline=use_baseline,
    )
