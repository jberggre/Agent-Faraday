from __future__ import annotations

import copy

import pytest
import yaml

from faraday_ops.workbench.customization import (
    CONFIRM_APPLY_ROSTER,
    CONFIRM_APPLY_SKILL,
    CONFIRM_REVERT,
    CustomizationService,
)
from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.store import WorkbenchStore

ROSTER = """\
version: "1.0"
custom_metadata:
  keep: "this unknown top-level key"
policy:
  unknown_task: "refuse"
  owner_only_tools:
    - ops_notify
agents:
  demo:
    display_name: "Demo Agent"
    kind: "model"
    model: "none"
    status: "cold"
    persona_scope: ["nebula"]
    mandate: "Do one bounded demo task."
    tools: [ops_health, verifier_gate.verify_artifact]
    skills: [demo-skill]
    escalation: "owner"
    max_attempts: 1
    tasks:
      - id: "demo_task"
        trigger: "a test asks"
        tools: [ops_health]
        done_when: "one answer is returned"
        escalate_when: "the answer needs a write"
"""

SKILL = """\
---
skill: demo-skill
agent: demo
tasks: [demo_task]
tools: [ops_health]
max_steps: 3
stop_when: "the demo answer is stated"
escalate: "owner"
---
# Demo

Read the health result, then state the answer.
"""


def service(tmp_path, **kwargs):
    root = tmp_path / "repo"
    skills = root / "skills"
    (skills / "demo").mkdir(parents=True)
    roster = root / "config" / "agents.yaml"
    roster.parent.mkdir()
    roster.write_text(ROSTER, encoding="utf-8")
    (skills / "demo" / "demo-skill.md").write_text(SKILL, encoding="utf-8")
    return (
        CustomizationService(
            roster_path=roster,
            skills_dir=skills,
            store=WorkbenchStore(tmp_path / "workbench.db"),
            revisions_dir=tmp_path / "revisions",
            **kwargs,
        ),
        roster,
        skills / "demo" / "demo-skill.md",
    )


def edited_roster(change):
    value = copy.deepcopy(yaml.safe_load(ROSTER))
    change(value)
    return value


def test_valid_roster_edit_preserves_unknown_top_level_keys(tmp_path):
    item, roster, skill = service(tmp_path)
    draft = edited_roster(lambda value: value.update({"version": "1.1"}))
    validated = item.validate_roster(draft)
    assert validated["valid"] is True
    preview = item.preview_roster(draft)
    assert preview["confirm"] == CONFIRM_APPLY_ROSTER
    assert "version" in preview["diff"]
    applied = item.apply_roster(preview["preview_id"], CONFIRM_APPLY_ROSTER)
    assert applied["version"] == "1.1"
    saved = yaml.safe_load(roster.read_text(encoding="utf-8"))
    assert saved["custom_metadata"]["keep"] == "this unknown top-level key"
    assert saved["version"] == "1.1"
    assert skill.read_text(encoding="utf-8") == SKILL
    revision = item.revisions()["revisions"][0]
    assert revision["kind"] == "roster"
    assert revision["applied"] is True


@pytest.mark.parametrize(
    "change",
    [
        lambda value: value["agents"]["demo"].update({"tools": ["not_a_real_tool"]}),
        lambda value: value["agents"]["demo"].update({"tools": ["ops_notify"]}),
        lambda value: value["agents"]["demo"]["tasks"][0].update(
            {"tools": ["ops_orders_open"]}
        ),
        lambda value: value["agents"]["demo"]["tasks"][0].update({"id": ""}),
    ],
)
def test_invalid_roster_draft_writes_nothing(tmp_path, change):
    item, roster, skill = service(tmp_path)
    before = roster.read_bytes()
    with pytest.raises(WorkbenchError) as exc:
        item.preview_roster(edited_roster(change))
    assert exc.value.code in {"roster_lint_failed", "invalid_roster"}
    assert roster.read_bytes() == before
    assert skill.read_text(encoding="utf-8") == SKILL


def test_a_skill_whose_frontmatter_disagrees_is_refused(tmp_path):
    item, roster, skill = service(tmp_path)
    before = skill.read_bytes()
    text = SKILL.replace("agent: demo", "agent: other")
    with pytest.raises(WorkbenchError) as exc:
        item.validate_skill("demo", "demo-skill", text)
    assert exc.value.code == "skill_lint_failed"
    with pytest.raises(WorkbenchError):
        item.preview_skill(
            "demo",
            "demo-skill",
            SKILL.replace("tasks: [demo_task]", "tasks: [other_task]"),
        )
    assert skill.read_bytes() == before
    assert roster.read_text(encoding="utf-8") == ROSTER


def test_valid_skill_edit_creates_a_backup_and_reverts_byte_identically(tmp_path):
    item, roster, skill = service(tmp_path)
    original = skill.read_bytes()
    text = SKILL.replace("Read the health result", "Read the health result twice")
    preview = item.preview_skill("demo", "demo-skill", text)
    assert preview["confirm"] == CONFIRM_APPLY_SKILL
    assert "health result twice" in preview["diff"]
    with pytest.raises(WorkbenchError) as exc:
        item.apply_skill(preview["preview_id"], "wrong")
    assert exc.value.code == "confirmation_mismatch"
    assert skill.read_bytes() == original

    second = item.preview_skill("demo", "demo-skill", text)
    applied = item.apply_skill(second["preview_id"], CONFIRM_APPLY_SKILL)
    assert applied["name"] == "demo-skill"
    assert skill.read_bytes() == text.encode()
    revision = item.revisions()["revisions"][0]
    assert revision["kind"] == "skill"
    assert revision["applied"] is True

    restored = item.revert(revision["id"], CONFIRM_REVERT)
    assert restored["reverted"] == revision["id"]
    assert skill.read_bytes() == original
    assert roster.read_text(encoding="utf-8") == ROSTER


def test_secret_environment_values_are_absent_from_responses_and_diffs(tmp_path):
    item, roster, skill = service(tmp_path)
    raw = ROSTER.replace(
        "custom_metadata:\n",
        'env:\n  API_TOKEN: "do-not-leak-this-value"\ncustom_metadata:\n',
    )
    roster.write_text(raw, encoding="utf-8")
    skill.write_text(
        SKILL.replace(
            'stop_when: "the demo answer is stated"',
            'stop_when: "the demo answer is stated"\nenv:\n  SAMPLE_TOKEN: "do-not-leak-skill"',
        ),
        encoding="utf-8",
    )
    read = item.roster()
    assert "do-not-leak-this-value" not in repr(read)
    assert "<redacted>" in read["raw"]
    skill_read = item.read_skill("demo", "demo-skill")
    assert "do-not-leak-skill" not in repr(skill_read)
    preview = item.preview_roster({"version": "1.2"})
    assert "do-not-leak-this-value" not in repr(preview)
    skill_preview = item.preview_skill(
        "demo", "demo-skill", skill.read_text(encoding="utf-8") + "\n"
    )
    assert "do-not-leak-this-value" not in repr(skill_preview)
    assert "do-not-leak-skill" not in repr(skill_preview)


def test_skill_paths_must_be_declared(tmp_path):
    item, _roster, skill = service(tmp_path)
    with pytest.raises(WorkbenchError) as exc:
        item.read_skill("demo", "../../config/config")
    assert exc.value.code in {"invalid_skill", "skill_not_declared"}
    with pytest.raises(WorkbenchError) as exc:
        item.read_skill("demo", "not-declared")
    assert exc.value.code == "skill_not_declared"
    with pytest.raises(WorkbenchError) as exc:
        item.read_skill("../demo", "demo-skill")
    assert exc.value.code == "invalid_skill"
    assert skill.exists()


def test_stale_skill_preview_refuses_after_an_external_edit(tmp_path):
    item, _roster, skill = service(tmp_path)
    preview = item.preview_skill(
        "demo",
        "demo-skill",
        SKILL.replace("state the answer", "state the measured answer"),
    )
    skill.write_text(SKILL + "\n# external edit\n", encoding="utf-8")
    before = skill.read_bytes()
    with pytest.raises(WorkbenchError) as exc:
        item.apply_skill(preview["preview_id"], CONFIRM_APPLY_SKILL)
    assert exc.value.code == "customization_changed"
    assert skill.read_bytes() == before


def test_a_failed_post_write_lint_restores_the_backup(tmp_path, monkeypatch):
    item, roster, _skill = service(tmp_path)
    before = roster.read_bytes()
    preview = item.preview_roster({"version": "1.3"})
    monkeypatch.setattr(
        item,
        "_post_write_check",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            WorkbenchError(500, "post_write_lint_failed", "forced lint failure")
        ),
    )
    with pytest.raises(WorkbenchError) as exc:
        item.apply_roster(preview["preview_id"], CONFIRM_APPLY_ROSTER)
    assert exc.value.code == "post_write_lint_failed"
    assert roster.read_bytes() == before
    assert item.revisions()["revisions"] == []


def test_failed_new_skill_creation_unlinks_partial_file(tmp_path, monkeypatch):
    item, roster, _skill = service(tmp_path)
    roster.write_text(
        ROSTER.replace("skills: [demo-skill]", "skills: [demo-skill, extra-skill]"),
        encoding="utf-8",
    )
    extra_path = roster.parent.parent / "skills" / "demo" / "extra-skill.md"
    assert not extra_path.exists()
    extra_text = SKILL.replace("skill: demo-skill", "skill: extra-skill")
    preview = item.preview_skill("demo", "extra-skill", extra_text)
    monkeypatch.setattr(
        item,
        "_post_write_check",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            WorkbenchError(500, "post_write_lint_failed", "forced lint failure")
        ),
    )
    with pytest.raises(WorkbenchError) as exc:
        item.apply_skill(preview["preview_id"], CONFIRM_APPLY_SKILL)
    assert exc.value.code == "post_write_lint_failed"
    assert not extra_path.exists()


def test_load_roster_invalidates_cache_on_external_disk_edit(tmp_path):
    item, roster, _skill = service(tmp_path)
    first = item.skills()
    assert [row["name"] for row in first["skills"]] == ["demo-skill"]

    roster.write_text(
        ROSTER.replace("skills: [demo-skill]", "skills: [demo-skill, extra-skill]"),
        encoding="utf-8",
    )
    second = item.skills()
    assert [row["name"] for row in second["skills"]] == ["demo-skill", "extra-skill"]
