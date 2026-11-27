"""Installing the skill files in the layout Hermes actually scans.

Measured 2026-11-20: a plain copy of `skills/` left every procedure as
`<agent>/<skill>.md`, which Hermes does not load, and the front desk improvised
instead of following its own procedure. These tests pin the translation.
"""
from __future__ import annotations

from faraday_ops import agents, hermes_skills


def test_every_declared_skill_lands_where_hermes_looks(tmp_path):
    report = hermes_skills.install(tmp_path)
    roster = agents.load_roster()
    for agent in roster.agents.values():
        for skill in agent.skills:
            target = hermes_skills.skill_file(agent.name, skill, tmp_path)
            assert target.is_file(), f"{agent.name}/{skill} was not installed"
            assert str(target) in report["written"]


def test_the_file_carries_name_and_description(tmp_path):
    hermes_skills.install(tmp_path)
    text = hermes_skills.skill_file("dispatcher", "route-request", tmp_path).read_text(
        encoding="utf-8"
    )
    assert text.startswith("---\nname: route-request\n")
    assert "description: " in text
    assert "agent: dispatcher" in text
    assert "## Procedure" in text


def test_the_loose_copy_is_removed(tmp_path):
    legacy = tmp_path / "dispatcher"
    legacy.mkdir()
    (legacy / "route-request.md").write_text("old layout", encoding="utf-8")

    report = hermes_skills.install(tmp_path)

    assert not (legacy / "route-request.md").exists()
    assert not legacy.exists()
    assert any("route-request.md" in path for path in report["removed"])


def test_a_category_that_shares_an_agent_name_is_left_alone(tmp_path):
    bundled = tmp_path / "architect" / "spatial-reasoning"
    bundled.mkdir(parents=True)
    (bundled / "SKILL.md").write_text("---\nname: spatial-reasoning\n---\n", encoding="utf-8")

    hermes_skills.install(tmp_path)

    assert (bundled / "SKILL.md").is_file()
    assert (tmp_path / "architect").is_dir()


def test_install_is_idempotent(tmp_path):
    first = hermes_skills.install(tmp_path)
    second = hermes_skills.install(tmp_path)
    assert first["written"] == second["written"]


def test_uninstall_removes_only_the_translated_tree(tmp_path):
    hermes_skills.install(tmp_path)
    (tmp_path / "creative").mkdir()
    hermes_skills.uninstall(tmp_path)
    assert not (tmp_path / hermes_skills.CATEGORY).exists()
    assert (tmp_path / "creative").is_dir()
