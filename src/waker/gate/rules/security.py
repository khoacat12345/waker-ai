"""Security guard rules."""

from __future__ import annotations

import ast
import re

from ..config import AntiSlopConfig
from ..model import Finding
from .common import make_finding

_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)
_SENSITIVE_NAME = re.compile(
    r"(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|client[_-]?secret)",
    re.I,
)
_PLACEHOLDER = re.compile(r"(?:example|changeme|dummy|placeholder|xxx|<[^>]+>)", re.I)


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    return ""


def _kw(call: ast.Call, name: str) -> ast.AST | None:
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    return None


def _safe_loader(value: ast.AST | None) -> bool:
    if value is None:
        return False
    dotted = _dotted(value)
    return dotted.endswith("SafeLoader") or dotted in {"SafeLoader", "yaml.SafeLoader"}


def _mask(value: str) -> str:
    if len(value) <= 6:
        return "***"
    return f"{value[:4]}…"


def _secret_string(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _add_finding(
    findings: list[Finding],
    rule: str,
    node: ast.AST,
    path: str,
    config: AntiSlopConfig,
    message: str,
    suggestion: str,
) -> None:
    finding = make_finding(
        rule,
        config,
        path,
        getattr(node, "lineno", 1),
        getattr(node, "col_offset", 0) + 1,
        message,
        suggestion,
        end_line=getattr(node, "end_lineno", None),
    )
    if finding:
        findings.append(finding)


def _check_eval(node: ast.Call, dotted: str, path, config, findings) -> None:
    if not config.ban_eval:
        return
    if dotted in {
        "eval",
        "exec",
        "compile",
        "builtins.eval",
        "builtins.exec",
        "builtins.compile",
    }:
        _add_finding(
            findings,
            "SEC001",
            node,
            path,
            config,
            f"Dynamic code execution via `{dotted}()`.",
            "Parse data or use an explicit dispatch table; never eval untrusted input.",
        )


def _check_pickle(node: ast.Call, dotted: str, path, config, findings) -> None:
    if config.ban_pickle and dotted in {
        "pickle.loads",
        "pickle.load",
        "marshal.loads",
        "marshal.load",
    }:
        _add_finding(
            findings,
            "SEC002",
            node,
            path,
            config,
            f"Unsafe deserialization via `{dotted}()`.",
            "Use JSON or a schema-validated format, not pickle/marshal.",
        )


def _check_shell(node: ast.Call, dotted: str, path, config, findings) -> None:
    if not config.ban_shell:
        return
    if dotted in {"os.system", "os.popen"}:
        _add_finding(
            findings,
            "SEC003",
            node,
            path,
            config,
            f"Shell execution via `{dotted}()`.",
            "Use an argv list with subprocess and validate each argument.",
        )
    if dotted not in {
        "subprocess.run",
        "subprocess.Popen",
        "subprocess.call",
        "subprocess.check_call",
        "subprocess.check_output",
    }:
        return
    shell = _kw(node, "shell")
    if isinstance(shell, ast.Constant) and shell.value is True:
        _add_finding(
            findings,
            "SEC003",
            node,
            path,
            config,
            f"`shell=True` in `{dotted}()`.",
            "Pass an argv list and keep shell=False.",
        )


def _check_yaml(node: ast.Call, dotted: str, path, config, findings) -> None:
    if not config.ban_yaml_load or dotted not in {
        "yaml.load",
        "yaml.unsafe_load",
    }:
        return
    loader = _kw(node, "Loader") or _kw(node, "loader")
    if not _safe_loader(loader):
        _add_finding(
            findings,
            "SEC004",
            node,
            path,
            config,
            f"`{dotted}()` without a SafeLoader.",
            "Use `yaml.safe_load()` or `Loader=yaml.SafeLoader`.",
        )


def _check_tls(node: ast.Call, dotted: str, path, config, findings) -> None:
    if not config.ban_verify_false or not dotted.startswith(("requests.", "httpx.")):
        return
    verify = _kw(node, "verify")
    if isinstance(verify, ast.Constant) and verify.value is False:
        _add_finding(
            findings,
            "SEC005",
            node,
            path,
            config,
            f"TLS verification disabled in `{dotted}()`.",
            "Remove verify=False; fix the certificate/trust store instead.",
        )


def _check_sql(node: ast.Call, short: str, path, config, findings) -> None:
    if short not in {"execute", "executemany"} or not node.args:
        return
    first = node.args[0]
    dynamic = (
        isinstance(first, ast.JoinedStr)
        or (
            isinstance(first, ast.BinOp)
            and isinstance(first.op, (ast.Mod, ast.Add))
        )
        or (
            isinstance(first, ast.Call)
            and isinstance(first.func, ast.Attribute)
            and first.func.attr == "format"
        )
    )
    if dynamic:
        _add_finding(
            findings,
            "SEC007",
            node,
            path,
            config,
            "SQL query is built with string interpolation.",
            "Use parameterized queries; never concatenate user input.",
        )


def _check_secret_assignment(
    node: ast.Assign | ast.AnnAssign,
    path,
    config,
    findings,
) -> None:
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    value = _secret_string(node.value)
    if not value or _PLACEHOLDER.search(value):
        return
    names = [target.id for target in targets if isinstance(target, ast.Name)]
    looks_secret = any(_SENSITIVE_NAME.search(name) for name in names)
    matched = any(pattern.search(value) for pattern in _SECRET_PATTERNS)
    if config.ban_secrets and (looks_secret or matched) and len(value) >= 8:
        _add_finding(
            findings,
            "SEC006",
            node,
            path,
            config,
            f"Hardcoded secret in `{names[0] if names else 'value'}` "
            f"(value {_mask(value)}).",
            "Load secrets from environment/keychain; rotate the exposed value.",
        )


def security_findings(
    tree: ast.Module,
    path: str,
    source: str,
    config: AntiSlopConfig,
) -> list[Finding]:
    findings: list[Finding] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            dotted = _dotted(node.func)
            short = dotted.split(".")[-1]
            _check_eval(node, dotted, path, config, findings)
            _check_pickle(node, dotted, path, config, findings)
            _check_shell(node, dotted, path, config, findings)
            _check_yaml(node, dotted, path, config, findings)
            _check_tls(node, dotted, path, config, findings)
            _check_sql(node, short, path, config, findings)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            _check_secret_assignment(node, path, config, findings)
    return findings
