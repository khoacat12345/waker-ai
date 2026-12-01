"""Detect the test runner a repository already uses."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable


@dataclass
class Detection:
    command: str
    runner: str
    source: str
    confidence: int

    def to_dict(self) -> dict:
        return asdict(self)


AddDetection = Callable[[str, str, str, int], None]


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _add_pyproject(root: Path, add: AddDetection) -> None:
    pyproject = root / "pyproject.toml"
    if not pyproject.exists():
        return
    if "pytest" in _read(pyproject).lower():
        add("pytest -q", "pytest", "pyproject.toml", 95)


def _add_legacy_config(root: Path, add: AddDetection) -> None:
    for name in ("pytest.ini", "tox.ini", "setup.cfg", "conftest.py"):
        if (root / name).exists():
            add("pytest -q", "pytest", name, 90)
            return


def _add_tests_directory(root: Path, add: AddDetection) -> None:
    if (root / "tests").is_dir() or (root / "test").is_dir():
        add("pytest -q", "pytest", "tests/ directory", 75)


def _add_package_script(root: Path, add: AddDetection) -> None:
    package = root / "package.json"
    if not package.exists():
        return
    try:
        payload = json.loads(_read(package) or "{}")
    except json.JSONDecodeError:
        payload = {}
    scripts = payload.get("scripts") or {} if isinstance(payload, dict) else {}
    if isinstance(scripts, dict) and "test" in scripts:
        add("npm test", "npm", "package.json scripts.test", 95)


def _add_fixed_manifests(root: Path, add: AddDetection) -> None:
    if (root / "Cargo.toml").exists():
        add("cargo test", "cargo", "Cargo.toml", 95)
    if (root / "go.mod").exists():
        add("go test ./...", "go", "go.mod", 95)


def _add_makefile(root: Path, add: AddDetection) -> None:
    makefile = root / "Makefile"
    if makefile.exists() and re.search(
        r"^test\s*:", _read(makefile), re.MULTILINE
    ):
        add("make test", "make", "Makefile test target", 70)


def _dedupe(found: list[Detection]) -> list[Detection]:
    best: dict[str, Detection] = {}
    for item in found:
        current = best.get(item.command)
        if current is None or item.confidence > current.confidence:
            best[item.command] = item
    return sorted(
        best.values(),
        key=lambda item: (-item.confidence, item.command),
    )


def detect_test_commands(repo: str | Path) -> list[Detection]:
    root = Path(repo)
    found: list[Detection] = []

    def add(command: str, runner: str, source: str, confidence: int) -> None:
        found.append(Detection(command, runner, source, confidence))

    for detector in (
        _add_pyproject,
        _add_legacy_config,
        _add_tests_directory,
        _add_package_script,
        _add_fixed_manifests,
        _add_makefile,
    ):
        detector(root, add)
    return _dedupe(found)
