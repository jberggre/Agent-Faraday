"""Tests for ``add_agent_block`` in faraday_ops.workbench.team_edit."""

import textwrap
import yaml

import pytest

from faraday_ops.workbench.team_edit import TeamEditError, add_agent_block


# ── fixtures ────────────────────────────────────────────────────────────────

SAMPLE_AGENTS = textwrap.dedent("""\
    # config/agents.yaml
    version: "1.0"

    agents:
      dispatcher:
        display_name: "Front Desk"
        kind: "model"
        model: "gemma4:12b"
        status: "resident"
        persona_scope: ["nebula", "sparky"]
        mandate: >-
          Classify one inbound prompt.
        tools: []
        skills: [route-request]
        escalation: "architect"
        max_attempts: 1
        tasks: []

    """)


def _make_change(
    id: str = "test_agent",
    display_name: str = "Test Agent",
    model: str = "qwen3.6:35b",
    mandate: str = "Do one thing.",
    task_id: str = "do_one_thing",
    task_text: str = "Perform the single action.",
    reports_to: str = "owner",
) -> dict:
    return {
        "id": id,
        "name": display_name,
        "model": model,
        "mandate": mandate,
        "task_id": task_id,
        "task_text": task_text,
        "reports_to": reports_to,
    }


# ── tests ───────────────────────────────────────────────────────────────────

class TestAddAgentBlock:
    """Functional tests for add_agent_block."""

    def test_returns_tuple(self):
        new_text, skill = add_agent_block(SAMPLE_AGENTS, _make_change())
        assert isinstance(new_text, str)
        assert isinstance(skill, dict)
        assert "path" in skill
        assert "text" in skill

    def test_new_position_parses_yaml(self):
        new_text, _ = add_agent_block(SAMPLE_AGENTS, _make_change())
        data = yaml.safe_load(new_text)
        positions = data["agents"]
        assert "test_agent" in positions
        pos = positions["test_agent"]

        # Check all expected keys exist.
        for key in (
            "display_name", "kind", "model", "status",
            "persona_scope", "mandate", "tools", "skills",
            "escalation", "max_attempts", "tasks",
        ):
            assert key in pos, f"missing key {key!r}"

    def test_new_position_has_right_values(self):
        change = _make_change(
            id="my_agent",
            display_name="My Agent",
            model="qwen3.6:35b",
            mandate="Do one thing.",
            task_id="do_one_thing",
            task_text="Perform the single action.",
            reports_to="architect",
        )
        new_text, _ = add_agent_block(SAMPLE_AGENTS, change)
        data = yaml.safe_load(new_text)
        pos = data["agents"]["my_agent"]

        assert pos["display_name"] == "My Agent"
        assert pos["kind"] == "model"
        assert pos["model"] == "qwen3.6:35b"
        assert pos["status"] == "resident"
        assert pos["persona_scope"] == ["nebula", "sparky"]
        assert pos["escalation"] == "architect"
        assert pos["max_attempts"] == 1

    def test_mandate_is_folded_block(self):
        change = _make_change(mandate="A long mandate that should be wrapped across multiple lines in the YAML output.")
        new_text, _ = add_agent_block(SAMPLE_AGENTS, change)
        data = yaml.safe_load(new_text)
        pos = data["agents"]["test_agent"]
        # The folded block should have been parsed into a single string.
        assert "A long mandate" in pos["mandate"]

    def test_skills_has_hyphenated_task_id(self):
        change = _make_change(task_id="do_one_thing")
        new_text, _ = add_agent_block(SAMPLE_AGENTS, change)
        data = yaml.safe_load(new_text)
        pos = data["agents"]["test_agent"]
        assert "do-one-thing" in pos["skills"]

    def test_tasks_list_has_correct_structure(self):
        change = _make_change(task_id="do_one_thing", task_text="Perform the single action.")
        new_text, _ = add_agent_block(SAMPLE_AGENTS, change)
        data = yaml.safe_load(new_text)
        pos = data["agents"]["test_agent"]
        tasks = pos["tasks"]
        assert len(tasks) == 1
        task = tasks[0]
        assert task["id"] == "do_one_thing"
        assert task["trigger"] == "Perform the single action."
        assert task["tools"] == []
        assert task["done_when"] == "Perform the single action."
        assert task["escalate_when"] == "the request is outside this role"

    def test_old_lines_byte_for_byte_unchanged(self):
        """Every line that was in the original must appear identically."""
        old_lines = SAMPLE_AGENTS.splitlines(True)
        new_text, _ = add_agent_block(SAMPLE_AGENTS, _make_change())
        new_lines = new_text.splitlines(True)

        # The new block is inserted after the last indented line of agents:.
        # All original lines before that insertion point must be identical.
        # We verify by checking that removing the inserted block yields the original.
        # Find where the new position starts (the "  test_agent:" line).
        # The lines before the block should match the original up to the insertion point.
        # Since we insert after the last indented line under agents:, and the original
        # ends with a blank line after dispatcher's tasks, we need to be careful.
        # Instead, verify that all OLD lines appear in order in NEW.
        old_iter = iter(old_lines)
        expected_next = next(old_iter, None)
        for nline in new_lines:
            if expected_next is not None and nline == expected_next:
                expected_next = next(old_iter, None)

        # All original lines should have been consumed.
        assert expected_next is None, f"missed line: {expected_next!r}"

    def test_skill_text_starts_with_dashes(self):
        _, skill = add_agent_block(SAMPLE_AGENTS, _make_change())
        assert skill["text"].startswith("---")

    def test_skill_frontmatter_parses_yaml(self):
        _, skill = add_agent_block(SAMPLE_AGENTS, _make_change())
        # Extract frontmatter between the two --- markers.
        parts = skill["text"].split("---")
        # First part is empty (before first ---), second is frontmatter.
        fm_text = parts[1].strip()
        fm = yaml.safe_load(fm_text)
        assert fm["skill"] == "do-one-thing"
        assert fm["agent"] == "test_agent"
        assert fm["tasks"] == ["do_one_thing"]
        assert fm["tools"] == []
        assert fm["max_steps"] == 3
        assert fm["stop_when"] == "Perform the single action."
        assert fm["escalate"] == "owner"

    def test_skill_path_format(self):
        _, skill = add_agent_block(SAMPLE_AGENTS, _make_change(id="my_agent"))
        assert skill["path"] == "skills/my_agent/do-one-thing.md"

    def test_skill_body_has_heading_and_procedure(self):
        _, skill = add_agent_block(SAMPLE_AGENTS, _make_change())
        # Two --- markers: opening and closing frontmatter. Body is after the second.
        parts = skill["text"].split("---")
        body = parts[2]  # after closing ---
        assert "# Do One Thing" in body
        assert "## Procedure" in body
        assert "1. Perform the single action." in body

    def test_kind_default_model(self):
        _, _ = add_agent_block(SAMPLE_AGENTS, _make_change())
        data = yaml.safe_load(
            add_agent_block(SAMPLE_AGENTS, _make_change())[0]
        )
        assert data["agents"]["test_agent"]["kind"] == "model"

    def test_kind_from_change(self):
        change = _make_change()
        change["kind"] = "utility"
        new_text, _ = add_agent_block(SAMPLE_AGENTS, change)
        data = yaml.safe_load(new_text)
        assert data["agents"]["test_agent"]["kind"] == "utility"

    def test_reports_to_default_owner(self):
        change = _make_change()
        del change["reports_to"]
        new_text, skill = add_agent_block(SAMPLE_AGENTS, change)
        data = yaml.safe_load(new_text)
        assert data["agents"]["test_agent"]["escalation"] == "owner"
        fm = yaml.safe_load(skill["text"].split("---", 2)[1].strip())
        assert fm["escalate"] == "owner"

    def test_reports_to_custom(self):
        change = _make_change(reports_to="architect")
        new_text, skill = add_agent_block(SAMPLE_AGENTS, change)
        data = yaml.safe_load(new_text)
        assert data["agents"]["test_agent"]["escalation"] == "architect"
        fm = yaml.safe_load(skill["text"].split("---", 2)[1].strip())
        assert fm["escalate"] == "architect"

    def test_no_model_key_when_empty(self):
        change = _make_change(model="")
        new_text, _ = add_agent_block(SAMPLE_AGENTS, change)
        data = yaml.safe_load(new_text)
        pos = data["agents"]["test_agent"]
        assert "model" not in pos

    def test_name_with_newline_raises(self):
        change = _make_change(display_name="Bad\nName")
        with pytest.raises(TeamEditError, match="name"):
            add_agent_block(SAMPLE_AGENTS, change)

    def test_name_with_double_quote_raises(self):
        change = _make_change(display_name='Bad"Name')
        with pytest.raises(TeamEditError, match="name"):
            add_agent_block(SAMPLE_AGENTS, change)

    def test_mandate_with_newline_raises(self):
        change = _make_change(mandate="Line1\nLine2")
        with pytest.raises(TeamEditError, match="mandate"):
            add_agent_block(SAMPLE_AGENTS, change)

    def test_task_text_with_newline_raises(self):
        change = _make_change(task_text="Trigger\nMore")
        with pytest.raises(TeamEditError, match="task_text"):
            add_agent_block(SAMPLE_AGENTS, change)

    def test_task_text_with_double_quote_raises(self):
        change = _make_change(task_text='Has "quote"')
        with pytest.raises(TeamEditError, match="task_text"):
            add_agent_block(SAMPLE_AGENTS, change)


class TestAddAgentBlockIntegration:
    """Higher-level checks."""

    def test_insertion_after_last_existing_position(self):
        """The new block should appear after all existing positions."""
        new_text, _ = add_agent_block(SAMPLE_AGENTS, _make_change(id="z_new"))
        data = yaml.safe_load(new_text)
        pos_order = list(data["agents"].keys())
        # dispatcher is the only existing position.
        assert pos_order.index("dispatcher") < pos_order.index("z_new")

    def test_multiple_additions(self):
        """Adding two agents should produce both."""
        text1, _ = add_agent_block(SAMPLE_AGENTS, _make_change(id="agent_a"))
        change_b = _make_change(id="agent_b", display_name="Agent B")
        text2, _ = add_agent_block(text1, change_b)
        data = yaml.safe_load(text2)
        assert "agent_a" in data["agents"]
        assert "agent_b" in data["agents"]
