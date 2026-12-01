"""Validate a hidden test suite before a blind run starts.

Rules (see docs/BLIND_EVALUATION_SPEC.md):
- collect-only must succeed;
- ``baseline: red`` must fail on the current code; ``green`` must pass;
- no skip/xfail;
- at least one test;
- two runs must agree (no flaky).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .state import utcnow
from .vault import Vault
from .vault_runner import SuiteRun, run_suite

SKIP_MARKERS = (
    "pytest.mark.skip",
    "pytest.mark.xfail",
    "pytest.skip(",
    "@pytest.mark.skipif",
)


@dataclass
class ValidationResult:
    suite: str
    ok: bool
    tests: int = 0
    baseline: str = "red"
    flaky: bool = False
    suspect: bool = False
    messages: list[str] = field(default_factory=list)
    runs: list[SuiteRun] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "suite": self.suite,
            "ok": self.ok,
            "tests": self.tests,
            "baseline": self.baseline,
            "flaky": self.flaky,
            "suspect": self.suspect,
            "messages": self.messages,
        }


def _suite_source(vault: Vault, suite: str) -> str:
    source = vault.suite_dir(suite)
    text = ""
    for item in source.rglob("*.py"):
        text += item.read_text(encoding="utf-8", errors="ignore")
    return text


def _skip_marker(source: str) -> str | None:
    for marker in SKIP_MARKERS:
        if marker in source:
            return marker
    return None


def _stop_with(
    result: ValidationResult,
    message: str,
    outcomes: list[SuiteRun],
) -> ValidationResult:
    result.messages.append(message)
    result.runs = outcomes
    return result


def _outcome_error(outcome: SuiteRun, baseline: str) -> str | None:
    if outcome.timed_out:
        return "suite timed out"
    if outcome.exit_code == 5:
        return "suite has no tests"
    if outcome.exit_code in (2, 3, 4):
        return f"pytest exit {outcome.exit_code} (collect/usage error)"
    if not outcome.nodeids and not outcome.failures:
        return "suite has no tests"
    if outcome.suspect and baseline == "red":
        return "suite failed due to an import/attribute/collection error"
    return None


def _collect_outcomes(
    vault: Vault,
    suite: str,
    repo: str | Path,
    entry: dict,
    runs: int,
    result: ValidationResult,
) -> list[SuiteRun] | None:
    outcomes: list[SuiteRun] = []
    for index in range(max(2, runs)):
        outcome = run_suite(
            vault,
            suite,
            repo,
            timeout=float(entry.get("timeout", 120)),
            extra_env={"WAKER_VALIDATE_RUN": str(index + 1)},
        )
        outcomes.append(outcome)
        error = _outcome_error(outcome, result.baseline)
        if error:
            _stop_with(result, error, outcomes)
            return None
    return outcomes


def _check_baseline(
    result: ValidationResult,
    outcomes: list[SuiteRun],
    red_results: list[bool],
) -> ValidationResult | None:
    if result.baseline == "red":
        if not all(red_results):
            return _stop_with(result, "suite passes on baseline (proves nothing)", outcomes)
        return None
    if any(red_results):
        return _stop_with(result, "suite fails on baseline (baseline: green)", outcomes)
    return None


def _check_flaky(
    result: ValidationResult,
    outcomes: list[SuiteRun],
    red_results: list[bool],
) -> ValidationResult | None:
    if len(set(red_results)) > 1:
        result.flaky = True
        return _stop_with(
            result,
            "suite is flaky: two runs produced different results",
            outcomes,
        )
    failure_sets = {
        tuple(sorted(outcome.failures))
        for outcome in outcomes
        if outcome.exit_code != 0
    }
    if len(failure_sets) > 1:
        result.flaky = True
        return _stop_with(
            result,
            "suite is flaky: failure sets differ between two runs",
            outcomes,
        )
    return None


def validate_suite(
    vault: Vault,
    suite: str,
    repo: str | Path,
    runs: int = 2,
) -> ValidationResult:
    entry = vault.suites.get(suite)
    if not entry:
        return ValidationResult(suite, False, messages=["suite does not exist"])
    result = ValidationResult(
        suite=suite,
        ok=False,
        baseline=entry.get("baseline", "red"),
    )
    marker = _skip_marker(_suite_source(vault, suite))
    if marker:
        result.messages.append(f"suite contains skip/xfail: {marker}")
        return result
    outcomes = _collect_outcomes(vault, suite, repo, entry, runs, result)
    if outcomes is None:
        return result
    result.runs = outcomes
    result.tests = max((len(outcome.nodeids) for outcome in outcomes), default=0)
    if result.tests == 0:
        result.messages.append("suite has no tests")
        return result
    red_results = [outcome.exit_code != 0 for outcome in outcomes]
    baseline_error = _check_baseline(result, outcomes, red_results)
    if baseline_error:
        return baseline_error
    flaky_error = _check_flaky(result, outcomes, red_results)
    if flaky_error:
        return flaky_error
    result.ok = True
    return result


def validate_vault(
    vault: Vault,
    repo: str | Path,
    suite: str | None = None,
    runs: int = 2,
) -> list[ValidationResult]:
    names = [suite] if suite else sorted(vault.suites)
    results: list[ValidationResult] = []
    for name in names:
        result = validate_suite(vault, name, repo, runs=runs)
        results.append(result)
        if result.ok and name in vault.suites:
            vault.suites[name]["validated_at"] = utcnow()
            vault.suites[name]["tests"] = result.tests
            vault.save()
    return results
