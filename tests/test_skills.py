"""Skills load from this checkout and import without churn."""
from __future__ import annotations

from faraday_ops import config, skills


def test_repo_skills_load_with_their_frontmatter():
    rows = skills.list_skills()
    assert any(skill.name == "dispatcher/route-request" for skill in rows)
    skill = skills.find(None, "dispatcher/route-request")
    assert skill is not None
    assert skill.agent == "dispatcher"
    assert skill.tasks == ["route_request"]
    assert skill.source == "repo"


def test_search_reads_the_body_not_just_the_name():
    hits = skills.search(None, "escalate")
    assert hits


def test_import_is_a_copy_and_is_idempotent(tmp_path):
    first = skills.import_tree(config.REPO_ROOT / "skills", tmp_path)
    assert first["ok"] is True
    assert first["copied"] > 0
    second = skills.import_tree(config.REPO_ROOT / "skills", tmp_path)
    assert second["copied"] == 0
    assert second["skipped"] == first["copied"]
    assert (tmp_path / "dispatcher" / "route-request.md").is_file()
