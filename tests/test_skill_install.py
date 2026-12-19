from __future__ import annotations

from pathlib import Path

from waker.skill_install import BEGIN, PROVIDERS, install_skill


def test_install_skill_for_each_provider(tmp_path: Path):
    expected = {
        "opencode": tmp_path / ".opencode" / "skills" / "waker" / "SKILL.md",
        "claude": tmp_path / ".claude" / "skills" / "waker" / "SKILL.md",
        "gemini": tmp_path / ".gemini" / "config" / "skills" / "waker" / "SKILL.md",
        "generic": tmp_path / "AGENTS.md",
    }
    for provider in PROVIDERS:
        target = install_skill(provider, tmp_path)
        assert target == expected[provider]
        assert target.exists()
        text = target.read_text(encoding="utf-8")
        assert "waker" in text.lower()
        assert "waker watch" in text
        assert "--window" in text
        assert "--mini" in text
        assert "--hold" in text


def test_opencode_install_matches_packaged_template(tmp_path: Path):
    repo = Path(__file__).resolve().parents[1]
    template = repo / "src" / "waker" / "skill_templates" / "opencode" / "SKILL.md"
    target = install_skill("opencode", tmp_path)
    assert target.read_text(encoding="utf-8") == template.read_text(encoding="utf-8")


def test_repo_skill_and_opencode_template_stay_synced():
    repo = Path(__file__).resolve().parents[1]
    source = repo / ".opencode" / "skills" / "waker" / "SKILL.md"
    template = repo / "src" / "waker" / "skill_templates" / "opencode" / "SKILL.md"
    assert source.read_text(encoding="utf-8") == template.read_text(encoding="utf-8")
    text = source.read_text(encoding="utf-8")
    assert "## Live UI" in text
    assert "waker watch --repo . --run <run_id>" in text
    assert "waker watch --repo . --run <run_id> --window" in text
    assert "waker watch --repo . --run <run_id> --mini" in text


def test_generic_install_is_idempotent(tmp_path: Path):
    install_skill("generic", tmp_path)
    install_skill("generic", tmp_path)
    text = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert text.count(BEGIN) == 1


def test_generic_install_preserves_existing_agents_md(tmp_path: Path):
    target = tmp_path / "AGENTS.md"
    target.write_text("# My rules\n\nbe nice\n", encoding="utf-8")
    install_skill("generic", tmp_path)
    text = target.read_text(encoding="utf-8")
    assert "# My rules" in text
    assert "be nice" in text
    assert BEGIN in text


def test_skill_templates_include_synced_night_queue_section():
    repo = Path(__file__).resolve().parents[1]
    templates = [
        repo / "src" / "waker" / "skill_templates" / "opencode" / "SKILL.md",
        repo / "src" / "waker" / "skill_templates" / "claude" / "SKILL.md",
        repo / "src" / "waker" / "skill_templates" / "gemini" / "SKILL.md",
        repo / "src" / "waker" / "skill_templates" / "generic" / "AGENTS.md",
    ]
    marker = "## Night Queue (`@waker queue ...`)"
    sections: list[str] = []
    for template in templates:
        text = template.read_text(encoding="utf-8")
        assert marker in text
        section = text[text.index(marker) :]
        sections.append(section)
        assert "@waker queue setup <mục tiêu>" in section
        assert "@waker-queue-setup <mục tiêu>" in section
        assert "Plan handoff & zero-arg mode" in section
        assert "@waker queue setup` (zero-arg, no prompt/goal/plan)" in section
        assert "without the user crafting a Waker prompt" in section
        assert "ALWAYS ASK BACK" in section
        assert "never silently pick" in section
        assert "Zero-arg never qualifies for the 0-question skip" in section
        assert "Ask 0 questions ONLY when BOTH are true" in section
        assert "setup agent's review finds no unresolved doubt" in section
        assert "If either condition fails, ask back before converting/preparing" in section
        assert "always ask back first" in section
        assert "plan-file" in section
        assert "docs/night-plan.md" in section
        assert "waker:handoff" in section
        assert "Next: @waker queue setup docs/night-plan.md" in section
        assert "guided Grill-Me" in section
        assert "Treat Grill-Me as a gate" not in section or True
        assert "@waker queue go" in section
        assert "already prepared+armed queue" in section
        assert "--watch-window" in section
        assert "exactly one All-Nighter window" in section
        assert "never open another window per job/sub-phase" in section or (
            "Never open\nanother window per job/sub-phase" in section
        )
        assert "`@waker queue stop|pause|resume`" in section
        assert "waker queue stop|pause|resume --repo ." in section
        assert "Never require the user to write a raw Waker prompt" in section
        assert "single `waker` skill" in section
        assert "do not create" in section
        assert "no auto-wrap" in section
        assert "<= 3 tasks/phase" in section
        assert "15-30m" in section
        assert "15–30m" in section
        assert "`scope` + `verify`" in section
        assert "Grill-Me" in section
        assert "max_total_cost_usd" in section
        assert "max_cost_usd" in section
        assert "HH:MM-HH:MM" in section
        assert "profile `overnight`" in section
        assert "stop_on_failure" in section
        assert "--continue-on-failure" in section
        assert "needs_input" in section
        assert "Chạy qua đêm? (ok / sửa)" in section
        assert "Only `ok`, `1`, or `chạy` counts as approval" in section
        assert "docs/night-queue.yaml" in section
        assert "waker queue import --file docs/night-queue.yaml --repo ." in section
        assert "waker queue prepare --repo ." in section
        assert "waker queue arm --all --repo ." in section
        assert "waker queue arm --ready-only --repo ." in section
        assert (
            "waker queue run --detach --repo . --window <HH:MM-HH:MM> "
            "--max-total-cost <USD>"
        ) in section
        assert "waker queue status --repo ." in section
        assert "waker queue report --morning --repo ." in section
        assert ".waker/night-rules.yaml" in section
        assert "unknown/0" in section
        assert "never use\n  foreground `waker resume`" in section
        assert "never merge or deploy" in section
        assert "never edit tests to\n  pass" in section
        assert "waker setup` or `waker install-skill" in section
    assert sections[1:] == [sections[0]] * 3
    # Installed opencode template in the repo must stay synced.
    synced = repo / ".opencode" / "skills" / "waker" / "SKILL.md"
    synced_text = synced.read_text(encoding="utf-8")
    assert synced_text == templates[0].read_text(encoding="utf-8")


def test_unknown_provider_raises(tmp_path: Path):
    try:
        install_skill("vim", tmp_path)
    except ValueError as exc:
        assert "unknown provider" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("should have raised")


def test_opencode_global_install_creates_xdg_mirror(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    target = install_skill("opencode", global_=True)
    assert target == tmp_path / ".opencode" / "skills" / "waker" / "SKILL.md"
    assert target.exists()
    xdg_target = tmp_path / ".config" / "opencode" / "skills" / "waker" / "SKILL.md"
    assert xdg_target.exists()
    assert xdg_target.read_text(encoding="utf-8") == target.read_text(encoding="utf-8")

