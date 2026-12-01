"""Dead symbol and unused-import rules."""

from __future__ import annotations

from ..config import AntiSlopConfig
from ..graph import ModuleGraph
from ..model import Finding
from ..symbols import ModuleSymbols
from .common import make_finding

_FRAMEWORK = {
    "setUp",
    "tearDown",
    "setUpClass",
    "tearDownClass",
    "setup",
    "teardown",
    "__init__",
    "__enter__",
    "__exit__",
    "__call__",
    "__repr__",
    "__str__",
    "__iter__",
}


def _selected(path: str, only_paths: set[str] | None) -> bool:
    return only_paths is None or path in only_paths


def _reference_set(modules: dict[str, ModuleSymbols]) -> set[str]:
    references: set[str] = set()
    for module in modules.values():
        references |= module.references
        for imported in module.imports:
            if imported.star or imported.local not in module.references:
                continue
            if imported.full:
                references.add(imported.full.rsplit(".", 1)[-1])
    return references


def _imported_by(graph: ModuleGraph | None) -> dict[str, set[str]]:
    imported_by: dict[str, set[str]] = {}
    if graph is None:
        return imported_by
    for edge in graph.local_edges:
        target_path = graph.modules.get(edge.target)
        if target_path:
            imported_by.setdefault(target_path, set()).add(edge.source)
    return imported_by


def _unused_import_findings(
    module: ModuleSymbols,
    config: AntiSlopConfig,
) -> list[Finding]:
    if not config.dead_unused_imports or module.dynamic:
        return []
    findings: list[Finding] = []
    for imported in module.imports:
        if imported.star or imported.full.startswith("__future__"):
            continue
        if imported.local in {"*", "__all__"}:
            continue
        if (
            imported.local in module.references
            or imported.local in module.exports
        ):
            continue
        finding = make_finding(
            "DEAD002",
            config,
            imported.path,
            imported.line,
            imported.col,
            f"Import `{imported.local}` is not used.",
            "Remove the import or use it in a real reference.",
        )
        if finding:
            findings.append(finding)
    return findings


def _symbol_finding(
    module: ModuleSymbols,
    symbol,
    references: set[str],
    entry_points: set[str],
    config: AntiSlopConfig,
) -> Finding | None:
    if symbol.name in entry_points or symbol.name in _FRAMEWORK:
        return None
    if symbol.name.startswith(("pytest_", "test_")):
        return None
    if symbol.name in module.exports or symbol.decorated:
        return None
    if symbol.name in references:
        return None
    if symbol.private:
        return make_finding(
            "DEAD001",
            config,
            symbol.path,
            symbol.line,
            symbol.col,
            f"Private {symbol.kind} `{symbol.name}` has no reference.",
            "Remove it or wire it into a real call path.",
            confidence="certain",
            symbol=symbol.name,
        )
    level = config.dead_public_severity
    if level == "off":
        return None
    return make_finding(
        "DEAD003",
        config,
        symbol.path,
        symbol.line,
        symbol.col,
        f"Public {symbol.kind} `{symbol.name}` has no reference.",
        "Export it deliberately or remove the speculative API.",
        confidence="likely",
        symbol=symbol.name,
        severity=level,
    )


def _module_finding(
    module: ModuleSymbols,
    imported_by: dict[str, set[str]],
    config: AntiSlopConfig,
    only_paths: set[str] | None,
) -> Finding | None:
    if config.dead_public_severity == "off":
        return None
    if module.path.endswith(("__init__.py", "__main__.py")):
        return None
    if module.dynamic or not _selected(module.path, only_paths):
        return None
    if imported_by.get(module.path):
        return None
    public = [
        symbol
        for symbol in module.definitions
        if not symbol.private and symbol.name not in module.exports
    ]
    if not public:
        return None
    first = public[0]
    return make_finding(
        "DEAD004",
        config,
        first.path,
        first.line,
        first.col,
        f"Module `{module.module}` is not imported anywhere and exposes public symbols.",
        "Remove it, make it an entry point, or document it as a plugin module.",
        confidence="likely",
        severity="warning",
    )


def dead_code_findings(
    modules: dict[str, ModuleSymbols],
    config: AntiSlopConfig,
    entry_points: set[str] | None = None,
    graph: ModuleGraph | None = None,
    only_paths: set[str] | None = None,
) -> list[Finding]:
    entry_points = entry_points or set()
    references = _reference_set(modules)
    imported_by = _imported_by(graph)
    findings: list[Finding] = []
    for module in modules.values():
        if not _selected(module.path, only_paths):
            continue
        findings.extend(_unused_import_findings(module, config))
        if module.dynamic:
            continue
        for symbol in module.definitions:
            finding = _symbol_finding(
                module, symbol, references, entry_points, config
            )
            if finding:
                findings.append(finding)
    if graph is not None:
        for module in modules.values():
            finding = _module_finding(module, imported_by, config, only_paths)
            if finding:
                findings.append(finding)
    return findings
