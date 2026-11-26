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

