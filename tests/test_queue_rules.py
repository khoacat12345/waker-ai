from __future__ import annotations

from pathlib import Path

import pytest

from waker.models import PhaseSpec, PlanBundle, Task
from waker.planner import LintIssue
from waker.queue_rules import (
    DEFAULT_NIGHT_RULES,
    NightRules,
    has_blocking_issues,
    load_night_rules,
    validate_night_contract,
)


def write_rules(repo: Path, text: str) -> Path:
    path = repo / ".waker" / "night-rules.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_defaults_match_plan():
    assert DEFAULT_NIGHT_RULES.require_phases is True
    assert DEFAULT_NIGHT_RULES.max_tasks_per_phase == 3
    assert DEFAULT_NIGHT_RULES.max_phase_minutes == 30
    assert DEFAULT_NIGHT_RULES.min_phase_minutes == 0
    assert DEFAULT_NIGHT_RULES.require_scope is True
    assert DEFAULT_NIGHT_RULES.require_verify is True
    assert DEFAULT_NIGHT_RULES.require_phase_budget is True
    assert DEFAULT_NIGHT_RULES.max_tasks_total == 12
    assert DEFAULT_NIGHT_RULES.allow_blind_without_vault is False
    assert DEFAULT_NIGHT_RULES.default_profile == "overnight"
    assert DEFAULT_NIGHT_RULES.stop_on_failure is True
    assert DEFAULT_NIGHT_RULES.no_auto_merge is True
    assert DEFAULT_NIGHT_RULES.to_dict() == {
        "require_phases": True,
        "max_tasks_per_phase": 3,
        "max_phase_minutes": 30,
        "min_phase_minutes": 0,
        "require_scope": True,
        "require_verify": True,
        "require_phase_budget": True,
        "max_tasks_total": 12,
        "allow_blind_without_vault": False,
        "default_profile": "overnight",
        "stop_on_failure": True,
        "no_auto_merge": True,
    }


def test_missing_file_returns_defaults(tmp_path: Path):
    assert load_night_rules(tmp_path) == DEFAULT_NIGHT_RULES
    assert load_night_rules(str(tmp_path)) == DEFAULT_NIGHT_RULES


@pytest.mark.parametrize(
    "text",
    [
        "",
        "\n\n",
        "# only comments\n",
        "version: 1\n",
        "version: 1\nrules: {}\n",
    ],
)
def test_empty_or_rulesless_file_returns_defaults(tmp_path: Path, text: str):
    write_rules(tmp_path, text)
    assert load_night_rules(tmp_path) == DEFAULT_NIGHT_RULES


def test_valid_overrides(tmp_path: Path):
    write_rules(
        tmp_path,
        """
version: 1
rules:
  require_phases: false
  max_tasks_per_phase: 5
  max_phase_minutes: "45m"
  min_phase_minutes: "5m"
  require_scope: false
  require_verify: false
  require_phase_budget: false
  max_tasks_total: 20
  allow_blind_without_vault: true
  default_profile: large
  stop_on_failure: false
  no_auto_merge: false
""",
    )

    rules = load_night_rules(tmp_path)
    assert rules == NightRules(
        require_phases=False,
        max_tasks_per_phase=5,
        max_phase_minutes=45,
        min_phase_minutes=5,
        require_scope=False,
        require_verify=False,
        require_phase_budget=False,
        max_tasks_total=20,
        allow_blind_without_vault=True,
        default_profile="large",
        stop_on_failure=False,
        no_auto_merge=False,
    )


def test_duration_and_string_minutes_are_normalized(tmp_path: Path):
    write_rules(
        tmp_path,
        """
version: 1
rules:
  max_phase_minutes: "1h30m"
  min_phase_minutes: "15"
  default_profile: "OVERNIGHT"
""",
    )

    rules = load_night_rules(tmp_path)
    assert rules.max_phase_minutes == 90
    assert rules.min_phase_minutes == 15
    assert rules.default_profile == "overnight"


def test_from_dict_roundtrip_and_partial_override():
    full = NightRules.from_dict(DEFAULT_NIGHT_RULES.to_dict())
    assert full == DEFAULT_NIGHT_RULES

    partial = NightRules.from_dict({"max_tasks_per_phase": 4})
    assert partial.max_tasks_per_phase == 4
    assert partial.max_tasks_total == DEFAULT_NIGHT_RULES.max_tasks_total
    assert partial.require_phases is True


def test_from_dict_rejects_unknown_field_and_wrong_container():
    with pytest.raises(ValueError, match="unknown night rule"):
        NightRules.from_dict({"unknown": True})
    with pytest.raises(ValueError, match="must be a mapping"):
        NightRules.from_dict([])  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("version: 2\nrules: {}\n", "unsupported night-rules version"),
        ('version: "1"\nrules: {}\n', "unsupported night-rules version"),
        ("version: true\nrules: {}\n", "unsupported night-rules version"),
        ("version: 1.0\nrules: {}\n", "unsupported night-rules version"),
        ("rules: {}\n", "missing version"),
        ("version: 1\nextra: true\n", "unknown top-level"),
        ("version: 1\nrules: []\n", "must be a mapping"),
        ("version: 1\nrules:\n  unknown: true\n", "unknown night rule"),
        ('version: 1\nrules:\n  require_phases: "yes"\n', "boolean"),
        ("version: 1\nrules:\n  max_tasks_per_phase: three\n", "integer"),
        ("version: 1\nrules:\n  max_tasks_per_phase: true\n", "integer"),
        ("version: 1\nrules:\n  max_tasks_total: 2.5\n", "integer"),
        ("version: 1\nrules:\n  max_tasks_per_phase: -1\n", ">= 1"),
        ("version: 1\nrules:\n  max_tasks_per_phase: 0\n", ">= 1"),
        ("version: 1\nrules:\n  max_tasks_total: 0\n", ">= 1"),
        ("version: 1\nrules:\n  max_phase_minutes: 0\n", "> 0"),
        ('version: 1\nrules:\n  max_phase_minutes: "0m"\n', "> 0"),
        ("version: 1\nrules:\n  max_phase_minutes: -5\n", ">= 0"),
        ('version: 1\nrules:\n  max_phase_minutes: "-5m"\n', "invalid duration"),
        ("version: 1\nrules:\n  min_phase_minutes: -1\n", ">= 0"),
        (
            'version: 1\nrules:\n  max_phase_minutes: "bad"\n',
            "invalid duration",
        ),
        (
            'version: 1\nrules:\n  max_phase_minutes: "90s"\n',
            "whole number of minutes",
        ),
        (
            "version: 1\nrules:\n  max_phase_minutes: 20\n  min_phase_minutes: 30\n",
            "min_phase_minutes must be <=",
        ),
        (
            "version: 1\nrules:\n  max_tasks_per_phase: 5\n  max_tasks_total: 4\n",
            "max_tasks_per_phase must be <=",
        ),
        (
            "version: 1\nrules:\n  default_profile: huge\n",
            "default_profile",
        ),
        (
            "version: 1\nrules:\n  default_profile: 123\n",
            "non-empty string",
        ),
        (
            "version: 1\nrules:\n  max_tasks_total: 10001\n",
            "<= 10000",
        ),
        (
            "version: 1\nrules:\n  max_phase_minutes: 20000\n",
            "<= 10080",
        ),
    ],
)
def test_invalid_rules_fail_closed(tmp_path: Path, text: str, match: str):
    write_rules(tmp_path, text)
    with pytest.raises(ValueError, match=match):
        load_night_rules(tmp_path)


def test_malformed_yaml_and_non_mapping_root_fail_closed(tmp_path: Path):
    write_rules(tmp_path, "version: [1\n")
    with pytest.raises(ValueError, match="invalid YAML"):
        load_night_rules(tmp_path)

    write_rules(tmp_path, "- not-a-mapping\n")
    with pytest.raises(ValueError, match="must be a mapping"):
        load_night_rules(tmp_path)


def work_task(
    task_id: str,
    phase: str | None,
    *,
    scope: list[str] | None = None,
    verify: str | None = "pytest -q",
    blind: dict | None = None,
) -> Task:
    return Task(
        id=task_id,
        desc=f"task {task_id}",
        phase=phase,
        scope=["src/**"] if scope is None else scope,
        verify=verify,
        blind=blind,
    )


def constraint_task(
    task_id: str,
    phase: str | None,
    *,
    check: str | None = "pytest -q",
) -> Task:
    return Task(
        id=task_id,
        desc=f"constraint {task_id}",
        phase=phase,
        kind="constraint",
        check=check,
    )


def standard_bundle() -> PlanBundle:
    return PlanBundle(
        phases=[
            PhaseSpec(id="P1", name="Plan", budget="15m"),
            PhaseSpec(id="P2", name="Build", budget="20m"),
        ],
        tasks=[
            work_task("T1", "P1", scope=["src/a.py"]),
            work_task("T2", "P2", scope=["src/b.py"]),
        ],
    )


def messages(issues: list[LintIssue]) -> str:
    return "\n".join(issue.message for issue in issues)


def test_validate_night_contract_passes_standard_bundle():
    issues = validate_night_contract(standard_bundle(), DEFAULT_NIGHT_RULES)
    assert issues == []
    assert has_blocking_issues(issues) is False


def test_validate_night_contract_requires_phases_without_auto_wrap():
    bundle = PlanBundle(
        phases=[],
        tasks=[work_task("T1", "P1", scope=["src/a.py"])],
    )
    issues = validate_night_contract(bundle, DEFAULT_NIGHT_RULES)
    assert any("phases are required" in issue.message for issue in issues)
    assert has_blocking_issues(issues) is True

    relaxed = validate_night_contract(
        bundle,
        NightRules(require_phases=False),
    )
    assert relaxed == []


def test_validate_night_contract_rejects_missing_and_unknown_task_phase():
    phases = [PhaseSpec(id="P1", name="Plan", budget="15m")]

    missing = validate_night_contract(
        PlanBundle(
            phases=phases,
            tasks=[work_task("T1", None, scope=["src/a.py"])],
        ),
        DEFAULT_NIGHT_RULES,
    )
    assert any(
        issue.task_id == "T1" and "missing `phase`" in issue.message
        for issue in missing
    )

    unknown = validate_night_contract(
        PlanBundle(
            phases=phases,
            tasks=[work_task("T1", "P9", scope=["src/a.py"])],
        ),
        DEFAULT_NIGHT_RULES,
    )
    assert any(
        issue.task_id == "T1" and "not declared in phases" in issue.message
        for issue in unknown
    )


def test_validate_night_contract_counts_constraints_and_skips_their_verify():
    phases = [PhaseSpec(id="P1", name="Plan", budget="20m")]
    bundle = PlanBundle(
        phases=phases,
        tasks=[
            work_task("T1", "P1", scope=["src/a.py"]),
            work_task("T2", "P1", scope=["src/b.py"]),
            work_task("T3", "P1", scope=["src/c.py"]),
        ],
        constraints=[constraint_task("C1", "P1", check="pytest -q")],
    )

    issues = validate_night_contract(bundle, DEFAULT_NIGHT_RULES)
    assert any(
        issue.message.startswith(
            "[P1] 4 tasks > max_tasks_per_phase=3"
        )
        and "split phase" in issue.message
        for issue in issues
    )
    assert not any(
        issue.task_id == "C1"
        and ("verify" in issue.message or "scope" in issue.message)
        for issue in issues
    )


def test_validate_night_contract_phase_budget_rules():
    phases = [PhaseSpec(id="P1", name="Plan", budget=None)]
    bundle = PlanBundle(
        phases=phases,
        tasks=[work_task("T1", "P1", scope=["src/a.py"])],
    )
    missing = validate_night_contract(bundle, DEFAULT_NIGHT_RULES)
    assert any(
        "[P1] phase budget is missing" in issue.message for issue in missing
    )
    relaxed = validate_night_contract(
        bundle,
        NightRules(require_phase_budget=False),
    )
    assert relaxed == []

    too_long = PlanBundle(
        phases=[PhaseSpec(id="P1", name="Plan", budget="45m")],
        tasks=[work_task("T1", "P1", scope=["src/a.py"])],
    )
    issues = validate_night_contract(too_long, DEFAULT_NIGHT_RULES)
    assert any(
        "[P1]" in issue.message
        and "max_phase_minutes=30" in issue.message
        for issue in issues
    )

    invalid = PlanBundle(
        phases=[PhaseSpec(id="P1", name="Plan", budget="bad")],
        tasks=[work_task("T1", "P1", scope=["src/a.py"])],
    )
    issues = validate_night_contract(invalid, DEFAULT_NIGHT_RULES)
    assert any("invalid phase budget" in issue.message for issue in issues)


def test_validate_night_contract_enforces_profile_budget_and_reserve():
    bundle = standard_bundle()
    # small profile: max_wall_clock=1200s, reserve=180s; 10m+10m = 1200s.
    bundle.phases[0].budget = "10m"
    bundle.phases[1].budget = "10m"

    issues = validate_night_contract(
        bundle,
        DEFAULT_NIGHT_RULES,
        profile="small",
    )
    assert any(
        "exceed profile limit" in issue.message
        and "max_wall_clock" in issue.message
        for issue in issues
    )

    unknown = validate_night_contract(
        standard_bundle(),
        DEFAULT_NIGHT_RULES,
        profile="huge",
    )
    assert any("unknown profile" in issue.message for issue in unknown)


def test_validate_night_contract_scope_verify_and_total_count():
    phases = [PhaseSpec(id="P1", name="Plan", budget="20m")]
    bundle = PlanBundle(
        phases=phases,
        tasks=[
            work_task("T1", "P1", scope=[], verify="pytest -q"),
            work_task("T2", "P1", scope=["src/b.py"], verify=None),
            work_task("T3", "P1", scope=["src/c.py"], verify="pytest -q"),
        ],
    )
    issues = validate_night_contract(
        bundle,
        NightRules(max_tasks_per_phase=3, max_tasks_total=2),
    )
    assert any(
        issue.task_id == "T1" and "missing `scope`" in issue.message
        for issue in issues
    )
    assert any(
        issue.task_id == "T2" and "missing `verify`" in issue.message
        for issue in issues
    )
    assert any("max_tasks_total=2" in issue.message for issue in issues)

    relaxed = validate_night_contract(
        PlanBundle(
            phases=phases,
            tasks=[work_task("T1", "P1", scope=[], verify=None)],
        ),
        NightRules(require_scope=False, require_verify=False),
    )
    assert relaxed == []


def test_validate_night_contract_blind_requires_vault_unless_allowed():
    phases = [PhaseSpec(id="P1", name="Plan", budget="20m")]
    bundle = PlanBundle(
        phases=phases,
        tasks=[
            work_task(
                "T1",
                "P1",
                scope=["src/a.py"],
                verify="pytest -q",
                blind={"suite": "hidden", "baseline": "red", "leak": "message"},
            )
        ],
    )

    issues = validate_night_contract(bundle, DEFAULT_NIGHT_RULES)
    assert any(
        issue.task_id == "T1" and "blind task has no `vault_id`" in issue.message
        for issue in issues
    )

    assert (
        validate_night_contract(
            bundle,
            DEFAULT_NIGHT_RULES,
            has_vault=True,
        )
        == []
    )
    assert (
        validate_night_contract(
            bundle,
            NightRules(allow_blind_without_vault=True),
        )
        == []
    )


def test_has_blocking_issues_distinguishes_errors_and_warnings():
    assert has_blocking_issues([]) is False
    assert has_blocking_issues([LintIssue("warning", "T1", "heads up")]) is False
    assert has_blocking_issues([LintIssue("error", "T1", "broken")]) is True
