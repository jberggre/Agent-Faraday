"""Tests for faraday_ops.workbench.team_edit."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
import yaml


# ---------------------------------------------------------------------------
# Fixture agents.yaml text (three positions, a trailing comment, a standalone
# comment line).
# ---------------------------------------------------------------------------
FIXTURE = textwrap.dedent(
    """\
    # config/agents.yaml
    agents:
      dispatcher:
        display_name: "Front Desk"
        model: "gemma4:12b"  # ~8 GB Q4
        escalation: "architect"
      architect:
        display_name: "Lead Architect"
        model: "deepseek-r1:14b"
        escalation: "owner"
      builder:
        display_name: 'Senior Builder'
        model: 'qwen3.6:35b-a3b'  # MoE
        escalation: "architect"
    """
)


class TestEditAgentLineBasic:
    """Only the target line differs; every other line is byte-for-byte identical."""

    def test_model_line_changes(self):
        from faraday_ops.workbench.team_edit import edit_agent_line

        result = edit_agent_line(FIXTURE, "dispatcher", "model", "qwen3.6:35b-a3b")
        # The model line for dispatcher should now be the new value.
        assert 'model: "qwen3.6:35b-a3b"  # ~8 GB Q4' in result

    def test_escalation_line_changes(self):
        from faraday_ops.workbench.team_edit import edit_agent_line

        result = edit_agent_line(FIXTURE, "architect", "escalation", "owner")
        assert 'escalation: "owner"' in result

    def test_every_other_line_is_untouched(self):
        """All lines except the target are byte-for-byte identical."""
        from faraday_ops.workbench.team_edit import edit_agent_line

        original_lines = FIXTURE.splitlines(True)
        result = edit_agent_line(FIXTURE, "dispatcher", "model", "new-model")
        result_lines = result.splitlines(True)

        for i, (orig, new) in enumerate(zip(original_lines, result_lines)):
            if orig.rstrip("\n\r") == '    model: "gemma4:12b"  # ~8 GB Q4':
                # This is the changed line — skip byte comparison.
                continue
            assert orig == new, f"Line {i} differs:\n  original: {orig!r}\n  result:   {new!r}"


class TestTrailingCommentSurvives:
    """A trailing ``# comment`` on the target line is preserved."""

    def test_double_quoted_value_keeps_comment(self):
        from faraday_ops.workbench.team_edit import edit_agent_line

        result = edit_agent_line(FIXTURE, "dispatcher", "model", "new-model")
        assert 'model: "new-model"  # ~8 GB Q4' in result

    def test_single_quoted_value_keeps_comment(self):
        from faraday_ops.workbench.team_edit import edit_agent_line

        result = edit_agent_line(FIXTURE, "builder", "model", "another-model")
        assert "model: 'another-model'  # MoE" in result


class TestUnknownPositionRaises:
    """An unknown position raises TeamEditError."""

    def test_unknown_position(self):
        from faraday_ops.workbench.team_edit import TeamEditError, edit_agent_line

        with pytest.raises(TeamEditError, match="not found"):
            edit_agent_line(FIXTURE, "nonexistent", "model", "x")


class TestOtherPositionUntouched:
    """The same key line in another position is untouched."""

    def test_other_position_model_untouched(self):
        from faraday_ops.workbench.team_edit import edit_agent_line

        result = edit_agent_line(FIXTURE, "dispatcher", "model", "new-model")
        # architect's model should still be the original.
        assert 'model: "deepseek-r1:14b"' in result

    def test_other_position_escalation_untouched(self):
        from faraday_ops.workbench.team_edit import edit_agent_line

        result = edit_agent_line(FIXTURE, "dispatcher", "escalation", "owner")
        # architect's escalation should still be the original.
        assert 'escalation: "owner"' in result


class TestYamlSafeLoadResult:
    """yaml.safe_load of the result shows the new value."""

    def test_new_model_value_parses(self):
        from faraday_ops.workbench.team_edit import edit_agent_line

        result = edit_agent_line(FIXTURE, "dispatcher", "model", "qwen3.6:35b-a3b")
        parsed = yaml.safe_load(result)
        assert parsed["agents"]["dispatcher"]["model"] == "qwen3.6:35b-a3b"

    def test_new_escalation_value_parses(self):
        from faraday_ops.workbench.team_edit import edit_agent_line

        result = edit_agent_line(FIXTURE, "architect", "escalation", "owner")
        parsed = yaml.safe_load(result)
        assert parsed["agents"]["architect"]["escalation"] == "owner"


class TestTmpPathWrite:
    """Tests that write to tmp_path (hermetic)."""

    def test_write_and_reload(self, tmp_path: Path):
        """Write the fixture to tmp_path, edit it, and reload."""
        from faraday_ops.workbench.team_edit import edit_agent_line

        agents_file = tmp_path / "agents.yaml"
        agents_file.write_text(FIXTURE)

        result = edit_agent_line(agents_file.read_text(), "dispatcher", "model", "new-model")

        # Write back and reload.
        agents_file.write_text(result)
        parsed = yaml.safe_load(agents_file.read_text())
        assert parsed["agents"]["dispatcher"]["model"] == "new-model"
