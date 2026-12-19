from __future__ import annotations

from pathlib import Path

import pytest
from yaml import YAMLError

from waker import llm_plan, planner
from waker.queue_rules import DEFAULT_NIGHT_RULES, validate_night_contract

YAML = """tasks:
  - id: T1
    desc: auth
    scope: ["src/auth/**"]
    verify: "pytest tests/auth -q"
  - id: C1
    desc: no tailwind
    kind: constraint
    check: "python -c \\"import sys;sys.exit(0)\\""
"""

NIGHT_YAML = """profile: overnight
phases:
  - id: P1
    name: "Plan"
    budget: 15m
  - id: P2
    name: "Build"
    budget: 20m
tasks:
  - id: T1
    desc: "auth contract"
    phase: P1
    scope: ["src/auth/**"]
    verify: "pytest tests/auth -q"
  - id: T2
    desc: "auth handler"
    phase: P2
    scope: ["src/handler/**"]
    verify: "pytest tests/handler -q"
"""

NIGHT_YAML_NO_PHASES = """tasks:
  - id: T1
    desc: "auth contract"
    phase: P1
    scope: ["src/auth/**"]
    verify: "pytest tests/auth -q"
"""


def test_extract_yaml_from_fence():
    text = "Sure, here is the plan:\n```yaml\n" + YAML + "```\nDone."
    extracted = llm_plan.extract_yaml(text)
    assert extracted.startswith("tasks:")
    assert "T1" in extracted


def test_extract_yaml_plain_text():
    extracted = llm_plan.extract_yaml("Here you go:\n" + YAML)
    assert extracted.startswith("tasks:")


def test_extract_yaml_missing_raises():
    with pytest.raises(ValueError):
        llm_plan.extract_yaml("I cannot help with that")


def test_generate_contract_with_fake_runner(repo: Path):
    bundle = llm_plan.generate_contract(
        "làm module auth",
        repo,
        runner=lambda meta: "```yaml\n" + YAML + "```",
    )
    assert [task.id for task in bundle.tasks] == ["T1"]
    assert bundle.tasks[0].scope == ["src/auth/**"]
    assert bundle.constraints[0].kind == "constraint"
    issues = planner.lint_tasks(bundle.all_tasks(), repo=repo)
    assert not planner.has_errors(issues)


def test_generate_contract_rejects_empty(repo: Path):
    with pytest.raises(ValueError):
        llm_plan.generate_contract("x", repo, runner=lambda meta: "no plan here")


def test_meta_prompt_contains_prompt_and_repo(repo: Path):
    meta = llm_plan.build_meta_prompt("làm điều gì đó", repo)
    assert "làm điều gì đó" in meta
    assert str(repo.resolve()) in meta
    assert "scope" in meta.lower()


def test_default_meta_prompt_stays_legacy(repo: Path):
    meta = llm_plan.build_meta_prompt("fix auth", repo)
    assert "night-queue planning compiler" not in meta.lower()
    assert "phases:" not in meta


def test_night_meta_prompt_contains_queue_requirements(repo: Path):
    meta = llm_plan.build_night_meta_prompt("fix auth", repo)
    assert "night-queue planning compiler" in meta.lower()
    lowered = meta.lower()
    for token in (
        "phases",
        "budget",
        "15m",
        "20m",
        "30m",
        "max_tasks_per_phase",
        "scope",
        "verify",
        "questions",
        "do not invent",
        "12",
    ):
        assert token in lowered, token

    direct = llm_plan.build_meta_prompt("fix auth", repo, night_mode=True)
    assert direct == meta


def test_extract_yaml_keeps_phases_before_tasks():
    extracted = llm_plan.extract_yaml(
        "Here is the night plan:\n" + NIGHT_YAML
    )
    assert extracted.startswith("profile: overnight")
    bundle = planner.parse_contract_text(extracted)
    assert [phase.id for phase in bundle.phases] == ["P1", "P2"]
    assert [task.phase for task in bundle.tasks] == ["P1", "P2"]


def test_generate_contract_night_mode_keeps_phases(repo: Path):
    seen: list[str] = []

    def runner(meta: str) -> str:
        seen.append(meta)
        return "```yaml\n" + NIGHT_YAML + "```"

    bundle = llm_plan.generate_contract(
        "fix auth",
        repo,
        runner=runner,
        night_mode=True,
    )

    assert [phase.id for phase in bundle.phases] == ["P1", "P2"]
    assert [phase.budget for phase in bundle.phases] == ["15m", "20m"]
    assert [task.id for task in bundle.tasks] == ["T1", "T2"]
    assert [task.phase for task in bundle.tasks] == ["P1", "P2"]
    assert "night-queue planning compiler" in seen[0].lower()
    assert validate_night_contract(bundle, DEFAULT_NIGHT_RULES) == []


def test_night_mode_missing_phases_parses_for_queue_rules(repo: Path):
    bundle = llm_plan.generate_contract(
        "fix auth",
        repo,
        runner=lambda meta: "```yaml\n" + NIGHT_YAML_NO_PHASES + "```",
        night_mode=True,
    )
    assert bundle.phases == []
    issues = validate_night_contract(bundle, DEFAULT_NIGHT_RULES)
    assert any("phases are required" in issue.message for issue in issues)


def test_night_mode_broken_yaml_and_empty_tasks_fail_clearly(repo: Path):
    with pytest.raises(YAMLError):
        llm_plan.generate_contract(
            "fix auth",
            repo,
            runner=lambda meta: "```yaml\nphases: [\n```",
            night_mode=True,
        )

    with pytest.raises(ValueError, match="zero tasks"):
        llm_plan.generate_contract(
            "fix auth",
            repo,
            runner=lambda meta: (
                "```yaml\n"
                "phases:\n"
                "  - id: P1\n"
                "    name: Plan\n"
                "    budget: 15m\n"
                "tasks: []\n"
                "```"
            ),
            night_mode=True,
        )
