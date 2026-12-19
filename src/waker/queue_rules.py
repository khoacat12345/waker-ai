"""Hard-rule schema and loader for the Night Queue.

The queue rules are intentionally small and fail closed: unknown fields,
wrong types, unsupported schema versions and impossible ranges all raise
``ValueError`` instead of being silently ignored.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .budget import (
    PROFILE_NAMES,
    Profile,
    parse_duration,
    resolve_profile,
    validate_phase_budget,
)
from .models import PlanBundle, Task
from .planner import LintIssue

SUPPORTED_RULES_VERSION = 1
NIGHT_RULES_FILENAME = "night-rules.yaml"

# Generous absolute sanity limits. Cross-field checks below are stricter and
# catch the common mistakes (e.g. tasks/phase > tasks total).
MAX_TASKS_PER_PHASE = 1_000
MAX_TASKS_TOTAL = 10_000
MAX_PHASE_MINUTES = 7 * 24 * 60

RULE_FIELDS = frozenset(
    {
        "require_phases",
        "max_tasks_per_phase",
        "max_phase_minutes",
        "min_phase_minutes",
        "require_scope",
        "require_verify",
        "require_phase_budget",
        "max_tasks_total",
        "allow_blind_without_vault",
        "default_profile",
        "stop_on_failure",
        "no_auto_merge",
        "auto_resume_interrupted",
        "max_auto_resumes",
    }
)


@dataclass(frozen=True, slots=True)
class NightRules:
    """Night Queue hard-rules with defaults matching the plan."""

    require_phases: bool = True
    max_tasks_per_phase: int = 3
    max_phase_minutes: int = 30
    min_phase_minutes: int = 0
    require_scope: bool = True
    require_verify: bool = True
    require_phase_budget: bool = True
    max_tasks_total: int = 12
    allow_blind_without_vault: bool = False
    default_profile: str = "overnight"
    stop_on_failure: bool = True
    no_auto_merge: bool = True
    auto_resume_interrupted: bool = True
    max_auto_resumes: int = 2
    auto_resume_interrupted_explicit: bool = field(
        default=False, compare=False, repr=False
    )
    max_auto_resumes_explicit: bool = field(
        default=False, compare=False, repr=False
    )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "require_phases": self.require_phases,
            "max_tasks_per_phase": self.max_tasks_per_phase,
            "max_phase_minutes": self.max_phase_minutes,
            "min_phase_minutes": self.min_phase_minutes,
            "require_scope": self.require_scope,
            "require_verify": self.require_verify,
            "require_phase_budget": self.require_phase_budget,
            "max_tasks_total": self.max_tasks_total,
            "allow_blind_without_vault": self.allow_blind_without_vault,
            "default_profile": self.default_profile,
            "stop_on_failure": self.stop_on_failure,
            "no_auto_merge": self.no_auto_merge,
        }
        if self.auto_resume_interrupted is not True or self.auto_resume_interrupted_explicit:
            data["auto_resume_interrupted"] = self.auto_resume_interrupted
        if self.max_auto_resumes != 2 or self.max_auto_resumes_explicit:
            data["max_auto_resumes"] = self.max_auto_resumes
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> "NightRules":
        if not isinstance(data, Mapping):
            raise ValueError("night rules must be a mapping")

        unknown = [key for key in data if key not in RULE_FIELDS]
        if unknown:
            raise ValueError(
                "unknown night rule(s): "
                + ", ".join(sorted(str(key) for key in unknown))
            )

        def raw(name: str) -> object:
            if name in data:
                return data[name]
            return getattr(DEFAULT_NIGHT_RULES, name)

        require_phases = _expect_bool("require_phases", raw("require_phases"))
        require_scope = _expect_bool("require_scope", raw("require_scope"))
        require_verify = _expect_bool("require_verify", raw("require_verify"))
        require_phase_budget = _expect_bool(
            "require_phase_budget", raw("require_phase_budget")
        )
        allow_blind_without_vault = _expect_bool(
            "allow_blind_without_vault", raw("allow_blind_without_vault")
        )
        stop_on_failure = _expect_bool("stop_on_failure", raw("stop_on_failure"))
        no_auto_merge = _expect_bool("no_auto_merge", raw("no_auto_merge"))

        max_tasks_per_phase = _expect_int(
            "max_tasks_per_phase",
            raw("max_tasks_per_phase"),
            minimum=1,
            maximum=MAX_TASKS_PER_PHASE,
        )
        max_tasks_total = _expect_int(
            "max_tasks_total",
            raw("max_tasks_total"),
            minimum=1,
            maximum=MAX_TASKS_TOTAL,
        )
        if max_tasks_per_phase > max_tasks_total:
            raise ValueError(
                "max_tasks_per_phase must be <= max_tasks_total "
                f"({max_tasks_per_phase} > {max_tasks_total})"
            )

        max_phase_minutes = _parse_minutes(
            "max_phase_minutes", raw("max_phase_minutes")
        )
        min_phase_minutes = _parse_minutes(
            "min_phase_minutes", raw("min_phase_minutes")
        )
        if max_phase_minutes <= 0:
            raise ValueError("max_phase_minutes must be > 0")
        if max_phase_minutes > MAX_PHASE_MINUTES:
            raise ValueError(
                f"max_phase_minutes must be <= {MAX_PHASE_MINUTES}"
            )
        if min_phase_minutes > MAX_PHASE_MINUTES:
            raise ValueError(
                f"min_phase_minutes must be <= {MAX_PHASE_MINUTES}"
            )
        if min_phase_minutes > max_phase_minutes:
            raise ValueError(
                "min_phase_minutes must be <= max_phase_minutes "
                f"({min_phase_minutes} > {max_phase_minutes})"
            )

        default_profile = _expect_string(
            "default_profile", raw("default_profile")
        ).lower()
        if default_profile not in PROFILE_NAMES:
            raise ValueError(
                f"default_profile must be one of {', '.join(PROFILE_NAMES)}; "
                f"got {default_profile!r}"
            )
        auto_resume_explicit = "auto_resume_interrupted" in data
        auto_resume_interrupted = _expect_bool(
            "auto_resume_interrupted", raw("auto_resume_interrupted")
        )
        max_auto_explicit = "max_auto_resumes" in data
        max_auto_resumes = _expect_int(
            "max_auto_resumes",
            raw("max_auto_resumes"),
            minimum=0,
            maximum=1_000,
        )

        return cls(
            require_phases=require_phases,
            max_tasks_per_phase=max_tasks_per_phase,
            max_phase_minutes=max_phase_minutes,
            min_phase_minutes=min_phase_minutes,
            require_scope=require_scope,
            require_verify=require_verify,
            require_phase_budget=require_phase_budget,
            max_tasks_total=max_tasks_total,
            allow_blind_without_vault=allow_blind_without_vault,
            default_profile=default_profile,
            stop_on_failure=stop_on_failure,
            no_auto_merge=no_auto_merge,
            auto_resume_interrupted=auto_resume_interrupted,
            max_auto_resumes=max_auto_resumes,
            auto_resume_interrupted_explicit=auto_resume_explicit,
            max_auto_resumes_explicit=max_auto_explicit,
        )


DEFAULT_NIGHT_RULES = NightRules()


def _expect_bool(name: str, value: object) -> bool:
    if not isinstance(value, bool):
        raise ValueError(
            f"{name} must be a boolean, got {type(value).__name__}: {value!r}"
        )
    return value


def _expect_int(
    name: str,
    value: object,
    *,
    minimum: int,
    maximum: int,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(
            f"{name} must be an integer, got {type(value).__name__}: {value!r}"
        )
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {value}")
    if value > maximum:
        raise ValueError(f"{name} must be <= {maximum}, got {value}")
    return value


def _expect_string(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(
            f"{name} must be a non-empty string, got "
            f"{type(value).__name__}: {value!r}"
        )
    return value.strip()


def _parse_minutes(name: str, value: object) -> int:
    if isinstance(value, bool):
        raise ValueError(
            f"{name} must be an integer or duration, got bool: {value!r}"
        )
    if isinstance(value, int):
        minutes = value
    elif isinstance(value, str):
        text = value.strip().lower()
        if not text:
            raise ValueError(f"{name} must not be empty")
        if text.isdigit():
            minutes = int(text)
        else:
            try:
                seconds = parse_duration(text)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"{name} has invalid duration: {value!r}"
                ) from exc
            if seconds % 60 != 0:
                raise ValueError(
                    f"{name} must be a whole number of minutes, got {value!r}"
                )
            minutes = int(seconds // 60)
    else:
        raise ValueError(
            f"{name} must be an integer or duration string, got "
            f"{type(value).__name__}: {value!r}"
        )
    if minutes < 0:
        raise ValueError(f"{name} must be >= 0, got {minutes}")
    return minutes


def load_night_rules(repo: str | Path = ".") -> NightRules:
    """Load ``.waker/night-rules.yaml`` for *repo*.

    Missing or empty files return ``DEFAULT_NIGHT_RULES``. Any malformed
    schema/types/values raise ``ValueError`` (fail closed).
    """

    path = Path(repo) / ".waker" / NIGHT_RULES_FILENAME
    if not path.exists():
        return DEFAULT_NIGHT_RULES

    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ValueError(f"cannot read night rules {path}: {exc}") from exc

    if not text.strip():
        return DEFAULT_NIGHT_RULES

    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid YAML in night rules {path}: {exc}") from exc

    if raw is None:
        return DEFAULT_NIGHT_RULES
    if not isinstance(raw, Mapping):
        raise ValueError(f"night rules {path} must be a mapping")

    unknown_top = [key for key in raw if key not in {"version", "rules"}]
    if unknown_top:
        raise ValueError(
            f"unknown top-level night-rules key(s) in {path}: "
            f"{', '.join(sorted(str(key) for key in unknown_top))}"
        )
    if "version" not in raw:
        raise ValueError(f"night rules {path} is missing version")

    version = raw["version"]
    if (
        isinstance(version, bool)
        or not isinstance(version, int)
        or version != SUPPORTED_RULES_VERSION
    ):
        raise ValueError(
            f"unsupported night-rules version in {path}: {version!r} "
            f"(expected {SUPPORTED_RULES_VERSION})"
        )

    rules_raw = raw.get("rules")
    if rules_raw is None:
        return DEFAULT_NIGHT_RULES
    if not isinstance(rules_raw, Mapping):
        raise ValueError(f"night-rules 'rules' in {path} must be a mapping")

    try:
        return NightRules.from_dict(rules_raw)
    except ValueError as exc:
        raise ValueError(f"invalid night rules in {path}: {exc}") from exc


def has_blocking_issues(issues: list[LintIssue]) -> bool:
    """Return True if any issue should block arming/running a job."""

    return any(
        getattr(issue, "level", None) in {"error", "blocking"}
        for issue in issues
    )


def validate_night_contract(
    bundle: PlanBundle,
    rules: NightRules = DEFAULT_NIGHT_RULES,
    *,
    profile: str | Profile | None = "overnight",
    has_vault: bool = False,
) -> list[LintIssue]:
    """Validate the extra Night Queue hard-rules on top of planner lint.

    This function intentionally does not replace :func:`planner.lint_contract`;
    callers should run both and treat either blocking result as a failure.
    """

    issues: list[LintIssue] = []
    all_tasks = bundle.all_tasks()
    phases = list(bundle.phases or [])

    if rules.require_phases and not phases:
        issues.append(
            LintIssue(
                "error",
                None,
                "[contract] phases are required — declare explicit phases; "
                "auto-wrap is disabled",
            )
        )

    if rules.max_tasks_total and len(all_tasks) > rules.max_tasks_total:
        issues.append(
            LintIssue(
                "error",
                None,
                f"[contract] {len(all_tasks)} tasks/constraints > "
                f"max_tasks_total={rules.max_tasks_total} — split into another job",
            )
        )

    phase_ids = {phase.id for phase in phases if phase.id}
    phase_counts = {phase.id: 0 for phase in phases if phase.id}
    phase_budget_valid = True
    valid_budgets: list[str | int | float] = []

    for phase in phases:
        phase_id = phase.id or "?"
        raw_budget = phase.budget
        missing_budget = raw_budget is None or (
            isinstance(raw_budget, str) and not raw_budget.strip()
        )
        if missing_budget:
            phase_budget_valid = False
            if rules.require_phase_budget:
                issues.append(
                    LintIssue(
                        "error",
                        None,
                        f"[{phase_id}] phase budget is missing — add "
                        "`budget: 15m` or lower max_phase_minutes",
                    )
                )
            continue

        try:
            seconds = phase.budget_seconds
        except (TypeError, ValueError) as exc:
            phase_budget_valid = False
            issues.append(
                LintIssue(
                    "error",
                    None,
                    f"[{phase_id}] invalid phase budget {raw_budget!r}: {exc} "
                    "— use a duration like `15m`",
                )
            )
            continue

        if seconds is None:
            phase_budget_valid = False
            if rules.require_phase_budget:
                issues.append(
                    LintIssue(
                        "error",
                        None,
                        f"[{phase_id}] phase budget is missing — add "
                        "`budget: 15m` or lower max_phase_minutes",
                    )
                )
            continue

        if seconds <= 0:
            phase_budget_valid = False
            issues.append(
                LintIssue(
                    "error",
                    None,
                    f"[{phase_id}] phase budget must be > 0 — add a positive "
                    "duration",
                )
            )
            continue

        if seconds > rules.max_phase_minutes * 60:
            issues.append(
                LintIssue(
                    "error",
                    None,
                    f"[{phase_id}] budget {raw_budget!s} ({seconds / 60:g}m) > "
                    f"max_phase_minutes={rules.max_phase_minutes} — split phase "
                    "or lower budget",
                )
            )

        if rules.min_phase_minutes > 0 and seconds < rules.min_phase_minutes * 60:
            issues.append(
                LintIssue(
                    "error",
                    None,
                    f"[{phase_id}] budget {raw_budget!s} ({seconds / 60:g}m) < "
                    f"min_phase_minutes={rules.min_phase_minutes} — increase "
                    "phase budget",
                )
            )

        valid_budgets.append(raw_budget)

    effective_profile: str | Profile | None
    if profile is None:
        effective_profile = bundle.profile or rules.default_profile
    else:
        effective_profile = profile

    profile_ok = True
    if isinstance(effective_profile, str):
        try:
            resolve_profile(effective_profile)
        except (TypeError, ValueError) as exc:
            profile_ok = False
            issues.append(
                LintIssue(
                    "error",
                    None,
                    f"[contract] {exc} — choose one of "
                    f"{', '.join(PROFILE_NAMES)}",
                )
            )
    elif not isinstance(effective_profile, Profile):
        profile_ok = False
        issues.append(
            LintIssue(
                "error",
                None,
                f"[contract] invalid profile {effective_profile!r} — choose "
                f"one of {', '.join(PROFILE_NAMES)}",
            )
        )

    if phases and phase_budget_valid and profile_ok and valid_budgets:
        try:
            validate_phase_budget(valid_budgets, effective_profile)
        except (TypeError, ValueError) as exc:
            issues.append(
                LintIssue(
                    "error",
                    None,
                    f"[contract] phase budgets exceed profile limit: {exc} — "
                    "reduce phase budgets or split into another job",
                )
            )

    for task in all_tasks:
        if phases:
            task_phase = (task.phase or "").strip()
            if not task_phase:
                issues.append(
                    LintIssue(
                        "error",
                        task.id,
                        "task is missing `phase` — assign a declared phase "
                        f"(one of {', '.join(sorted(phase_ids)) or 'P1'})",
                    )
                )
            elif task_phase not in phase_ids:
                issues.append(
                    LintIssue(
                        "error",
                        task.id,
                        f"task phase `{task_phase}` is not declared in phases "
                        f"— use one of {', '.join(sorted(phase_ids))}",
                    )
                )
            else:
                phase_counts[task_phase] += 1

        if task.kind == "work":
            if rules.require_scope:
                scope = [
                    str(item).strip()
                    for item in (task.scope or [])
                    if str(item).strip()
                ]
                if not scope:
                    issues.append(
                        LintIssue(
                            "error",
                            task.id,
                            "missing `scope` — add scope globs for this task",
                        )
                    )
            if rules.require_verify:
                verify = (
                    task.verify.strip()
                    if isinstance(task.verify, str)
                    else ""
                )
                if not verify:
                    issues.append(
                        LintIssue(
                            "error",
                            task.id,
                            "missing `verify` — add a command that proves "
                            "completion",
                        )
                    )

        if task.blind and not rules.allow_blind_without_vault:
            vault_id = getattr(task, "vault_id", None)
            if not vault_id and isinstance(task.blind, Mapping):
                vault_id = task.blind.get("vault_id")
            if not has_vault and not (
                isinstance(vault_id, str) and vault_id.strip()
            ):
                issues.append(
                    LintIssue(
                        "error",
                        task.id,
                        "blind task has no `vault_id`/configured vault — "
                        "pass has_vault=True or enable allow_blind_without_vault",
                    )
                )

    for phase in phases:
        count = phase_counts.get(phase.id, 0)
        if count > rules.max_tasks_per_phase:
            issues.append(
                LintIssue(
                    "error",
                    None,
                    f"[{phase.id}] {count} tasks > "
                    f"max_tasks_per_phase={rules.max_tasks_per_phase} — "
                    "split phase",
                )
            )

    return issues
