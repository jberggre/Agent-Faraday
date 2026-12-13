"""Tests for /fbox, /faraday commands, skills, and plugin bundles."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from faraday_ops.box.commands import (
    SNIPPET_TOOLS,
    dispatch_user_command,
    handle_faraday,
    handle_fbox,
    is_allowed,
    parse_command,
    record_allow,
    render_snippet,
)
from faraday_ops import market


@pytest.fixture
def tmp_home(tmp_path: Path) -> Path:
    """Create a temporary FARADAY_HOME."""
    home = tmp_path / "faraday_home"
    home.mkdir()
    return home


@pytest.fixture
def tmp_workspace(tmp_path: Path) -> Path:
    """Create a temporary workspace."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    return ws


@pytest.fixture
def enabled_cfg() -> dict:
    """Return a config with box enabled."""
    return {
        "box": {
            "enabled": True,
            "paths": [".env", "**/secrets/**"],
            "projects_from_improve": False,
            "keywords_from_seats": False,
        },
        "improve": {"private_projects": []},
    }


class TestParseCommand:
    """Test parse_command function."""

    def test_parse_fbox_box(self):
        """Parse /fbox box."""
        result = parse_command("/fbox box")
        assert result is not None
        cmd, args = result
        assert cmd == "fbox"
        assert args == ["box"]

    def test_parse_fbox_status(self):
        """Parse /fbox status."""
        result = parse_command("/fbox status")
        assert result is not None
        cmd, args = result
        assert cmd == "fbox"
        assert args == ["status"]

    def test_parse_fbox_add(self):
        """Parse /fbox add with glob."""
        result = parse_command('/fbox add "**/*.pem"')
        assert result is not None
        cmd, args = result
        assert cmd == "fbox"
        assert args == ["add", "**/*.pem"]

    def test_parse_fbox_remove(self):
        """Parse /fbox remove with glob."""
        result = parse_command('/fbox remove "**/*.pem"')
        assert result is not None
        cmd, args = result
        assert cmd == "fbox"
        assert args == ["remove", "**/*.pem"]

    def test_parse_fbox_allow(self):
        """Parse /fbox allow with path."""
        result = parse_command("/fbox allow /path/to/file.txt")
        assert result is not None
        cmd, args = result
        assert cmd == "fbox"
        assert args == ["allow", "/path/to/file.txt"]

    def test_parse_fbox_allow_once(self):
        """Parse /fbox allow with --once flag."""
        result = parse_command("/fbox allow /path/to/file.txt --once")
        assert result is not None
        cmd, args = result
        assert cmd == "fbox"
        assert args == ["allow", "/path/to/file.txt", "--once"]

    def test_parse_fbox_explain(self):
        """Parse /fbox explain with path."""
        result = parse_command("/fbox explain src/config.py")
        assert result is not None
        cmd, args = result
        assert cmd == "fbox"
        assert args == ["explain", "src/config.py"]

    def test_parse_fbox_share(self):
        """Parse /fbox share."""
        result = parse_command("/fbox share")
        assert result is not None
        cmd, args = result
        assert cmd == "fbox"
        assert args == ["share"]

    def test_parse_fbox_off(self):
        """Parse /fbox off."""
        result = parse_command("/fbox off")
        assert result is not None
        cmd, args = result
        assert cmd == "fbox"
        assert args == ["off"]

    def test_parse_fbox_on(self):
        """Parse /fbox on."""
        result = parse_command("/fbox on")
        assert result is not None
        cmd, args = result
        assert cmd == "fbox"
        assert args == ["on"]

    def test_parse_fbox_undo(self):
        """Parse /fbox undo."""
        result = parse_command("/fbox undo")
        assert result is not None
        cmd, args = result
        assert cmd == "fbox"
        assert args == ["undo"]

    def test_parse_faraday_box_fbox(self):
        """Parse /faraday-box:fbox."""
        result = parse_command("/faraday-box:fbox box")
        assert result is not None
        cmd, args = result
        assert cmd == "fbox"
        assert args == ["box"]

    def test_parse_faraday_box_faraday(self):
        """Parse /faraday-box:faraday."""
        result = parse_command("/faraday-box:faraday review src/app.py")
        assert result is not None
        cmd, args = result
        assert cmd == "faraday"
        assert args == ["review", "src/app.py"]

    def test_parse_faraday_question(self):
        """Parse /faraday with question text."""
        result = parse_command("/faraday review the authentication code")
        assert result is not None
        cmd, args = result
        assert cmd == "faraday"
        assert args == ["review", "the", "authentication", "code"]

    def test_parse_faraday_with_path(self):
        """Parse /faraday with file path."""
        result = parse_command("/faraday check src/app.py")
        assert result is not None
        cmd, args = result
        assert cmd == "faraday"
        assert args == ["check", "src/app.py"]

    def test_parse_unknown_command(self):
        """Parse unknown command returns None."""
        result = parse_command("/unknown command")
        assert result is None

    def test_parse_empty(self):
        """Parse empty string returns None."""
        result = parse_command("")
        assert result is None


class TestRecordAllow:
    """Test record_allow and is_allowed."""

    def test_record_allow_session(self, tmp_path: Path, tmp_home: Path):
        """Record an allow entry with session mode."""
        target = tmp_path / "secret.txt"
        target.write_text("sensitive data")

        result = record_allow(target, mode="session", session_id="test-session", home=tmp_home)
        assert result["mode"] == "session"
        assert result["session_id"] == "test-session"
        assert "realpath" in result
        assert "size" in result
        assert "mtime_ns" in result
        assert "sha256_64k" in result

    def test_record_allow_once(self, tmp_path: Path, tmp_home: Path):
        """Record an allow entry with once mode."""
        target = tmp_path / "secret.txt"
        target.write_text("sensitive data")

        result = record_allow(target, mode="once", session_id="test-session", home=tmp_home)
        assert result["mode"] == "once"

    def test_is_allowed_session(self, tmp_path: Path, tmp_home: Path):
        """Check is_allowed for session mode."""
        target = tmp_path / "secret.txt"
        target.write_text("sensitive data")

        record_allow(target, mode="session", session_id="test-session", home=tmp_home)
        assert is_allowed(target, home=tmp_home, session_id="test-session") is True

    def test_is_allowed_once_consumed(self, tmp_path: Path, tmp_home: Path):
        """Check that once mode is consumed."""
        target = tmp_path / "secret.txt"
        target.write_text("sensitive data")

        record_allow(target, mode="once", session_id="test-session", home=tmp_home)
        assert is_allowed(target, home=tmp_home, session_id="test-session", consume_once=True) is True
        # Second check should fail (consumed)
        assert is_allowed(target, home=tmp_home, session_id="test-session", consume_once=True) is False

    def test_is_allowed_file_changed(self, tmp_path: Path, tmp_home: Path):
        """Check that file change invalidates allow."""
        target = tmp_path / "secret.txt"
        target.write_text("sensitive data")

        record_allow(target, mode="session", session_id="test-session", home=tmp_home)
        assert is_allowed(target, home=tmp_home, session_id="test-session") is True

        # Modify the file
        target.write_text("modified data")
        assert is_allowed(target, home=tmp_home, session_id="test-session") is False


class TestHandleFbox:
    """Test handle_fbox command handler."""

    def test_fbox_box(self, tmp_workspace: Path, tmp_home: Path, enabled_cfg: dict):
        """Test /fbox box command."""
        result = handle_fbox(["box"], workspace=tmp_workspace, cfg=enabled_cfg, home=tmp_home)
        assert result["action"] == "box"
        assert result["enabled"] is True
        assert "scanned" in result

    def test_fbox_status(self, tmp_workspace: Path, tmp_home: Path, enabled_cfg: dict):
        """Test /fbox status command."""
        result = handle_fbox(["status"], workspace=tmp_workspace, cfg=enabled_cfg, home=tmp_home)
        assert "enabled" in result
        assert "paths_count" in result

    def test_fbox_add(self, tmp_workspace: Path, tmp_home: Path, enabled_cfg: dict):
        """Test /fbox add command."""
        result = handle_fbox(["add", "**/*.pem"], workspace=tmp_workspace, cfg=enabled_cfg, home=tmp_home)
        assert "action" in result
        assert "paths_count" in result

    def test_fbox_remove(self, tmp_workspace: Path, tmp_home: Path, enabled_cfg: dict):
        """Test /fbox remove command."""
        # First add
        handle_fbox(["add", "**/*.pem"], workspace=tmp_workspace, cfg=enabled_cfg, home=tmp_home)
        # Then remove
        result = handle_fbox(["remove", "**/*.pem"], workspace=tmp_workspace, cfg=enabled_cfg, home=tmp_home)
        assert "action" in result

    def test_fbox_allow(self, tmp_workspace: Path, tmp_home: Path, enabled_cfg: dict):
        """Test /fbox allow command."""
        target = tmp_workspace / "secret.txt"
        target.write_text("sensitive data")
        result = handle_fbox(["allow", str(target)], workspace=tmp_workspace, cfg=enabled_cfg, home=tmp_home)
        assert "action" in result
        assert result["action"] == "allow"
        assert "recorded" in result

    def test_fbox_allow_once(self, tmp_workspace: Path, tmp_home: Path, enabled_cfg: dict):
        """Test /fbox allow --once command."""
        target = tmp_workspace / "secret.txt"
        target.write_text("sensitive data")
        result = handle_fbox(["allow", str(target), "--once"], workspace=tmp_workspace, cfg=enabled_cfg, home=tmp_home)
        assert result["mode"] == "once"

    def test_fbox_explain(self, tmp_workspace: Path, tmp_home: Path, enabled_cfg: dict):
        """Test /fbox explain command."""
        target = tmp_workspace / ".env"
        result = handle_fbox(["explain", str(target)], workspace=tmp_workspace, cfg=enabled_cfg, home=tmp_home)
        assert "boxed" in result
        assert "reason" in result

    def test_fbox_share(self, tmp_workspace: Path, tmp_home: Path, enabled_cfg: dict):
        """Test /fbox share command."""
        result = handle_fbox(["share"], workspace=tmp_workspace, cfg=enabled_cfg, home=tmp_home)
        assert "action" in result

        # Verify the file was created
        share_file = tmp_workspace / ".faraday-box.yaml"
        assert share_file.is_file()

    def test_fbox_off_on(self, tmp_workspace: Path, tmp_home: Path, enabled_cfg: dict):
        """Test /fbox off and on commands."""
        result_off = handle_fbox(["off"], workspace=tmp_workspace, cfg=enabled_cfg, home=tmp_home)
        assert result_off["paused"] is True

        result_on = handle_fbox(["on"], workspace=tmp_workspace, cfg=enabled_cfg, home=tmp_home)
        assert result_on["paused"] is False

    def test_fbox_undo(self, tmp_workspace: Path, tmp_home: Path, enabled_cfg: dict):
        """Test /fbox undo command."""
        result = handle_fbox(["undo"], workspace=tmp_workspace, cfg=enabled_cfg, home=tmp_home)
        assert "action" in result

    def test_fbox_unknown_action(self, tmp_workspace: Path, tmp_home: Path, enabled_cfg: dict):
        """Test /fbox with unknown action."""
        result = handle_fbox(["unknown"], workspace=tmp_workspace, cfg=enabled_cfg, home=tmp_home)
        assert "error" in result


class TestHandleFaraday:
    """Test handle_faraday command handler."""

    def test_faraday_with_paths(self, tmp_workspace: Path, tmp_home: Path, enabled_cfg: dict):
        """Test /faraday with file paths."""
        def mock_model_fn(messages):
            return "mock response"

        result = handle_faraday(
            "review src/app.py",
            workspace=tmp_workspace,
            cfg=enabled_cfg,
            home=tmp_home,
            model_fn=mock_model_fn,
        )
        assert "action" in result

    def test_faraday_question_only(self, tmp_workspace: Path, tmp_home: Path, enabled_cfg: dict):
        """Test /faraday with question only (no paths)."""
        def mock_model_fn(messages):
            return "mock response"

        result = handle_faraday(
            "what is this file",
            workspace=tmp_workspace,
            cfg=enabled_cfg,
            home=tmp_home,
            model_fn=mock_model_fn,
        )
        assert "action" in result


class TestDispatchUserCommand:
    """Test dispatch_user_command function."""

    def test_dispatch_fbox(self, tmp_workspace: Path, tmp_home: Path, enabled_cfg: dict):
        """Test dispatching /fbox command."""
        result = dispatch_user_command(
            "/fbox status",
            workspace=tmp_workspace,
            cfg=enabled_cfg,
            home=tmp_home,
        )
        assert result is not None
        assert "enabled" in result

    def test_dispatch_faraday(self, tmp_workspace: Path, tmp_home: Path, enabled_cfg: dict):
        """Test dispatching /faraday command."""
        def mock_model_fn(messages):
            return "mock response"

        result = dispatch_user_command(
            "/faraday review src/app.py",
            workspace=tmp_workspace,
            cfg=enabled_cfg,
            home=tmp_home,
            model_fn=mock_model_fn,
        )
        assert result is not None
        assert "action" in result

    def test_dispatch_unknown(self, tmp_workspace: Path, tmp_home: Path):
        """Test dispatching unknown command."""
        result = dispatch_user_command(
            "/unknown command",
            workspace=tmp_workspace,
            home=tmp_home,
        )
        assert result is None


class TestRenderSnippet:
    """Test render_snippet function."""

    def test_render_snippet_cursor(self):
        """Test rendering snippet for cursor."""
        result = render_snippet("cursor")
        assert result["tool"] == "cursor"
        assert result["rung"] == 1
        assert "mcp_config" in result
        assert "instructions" in result
        assert "text" in result

    def test_render_snippet_windsurf(self):
        """Test rendering snippet for windsurf."""
        result = render_snippet("windsurf")
        assert result["tool"] == "windsurf"
        assert result["rung"] == 1

    def test_render_snippet_cline(self):
        """Test rendering snippet for cline."""
        result = render_snippet("cline")
        assert result["tool"] == "cline"
        assert result["rung"] == 1

    def test_render_snippet_kilo(self):
        """Test rendering snippet for kilo."""
        result = render_snippet("kilo")
        assert result["tool"] == "kilo"
        assert result["rung"] == 1

    def test_render_snippet_invalid_tool(self):
        """Test rendering snippet with invalid tool raises ValueError."""
        with pytest.raises(ValueError):
            render_snippet("invalid_tool")

    def test_snippet_tools_constant(self):
        """Test SNIPPET_TOOLS constant."""
        assert SNIPPET_TOOLS == ("cursor", "windsurf", "cline", "kilo")


class TestSkills:
    """Test skill files exist and are valid."""

    def test_fbox_skill_exists(self):
        """Test fbox skill file exists."""
        skill_path = Path("box/skills/fbox/SKILL.md")
        assert skill_path.is_file()

    def test_faraday_skill_exists(self):
        """Test faraday skill file exists."""
        skill_path = Path("box/skills/faraday/SKILL.md")
        assert skill_path.is_file()

    def test_faraday_box_skill_exists(self):
        """Test faraday-box skill file exists."""
        skill_path = Path("box/skills/faraday-box/SKILL.md")
        assert skill_path.is_file()

    def test_skills_have_disable_model_invocation(self):
        """Test all skills have disable-model-invocation: true."""
        for skill_name in ["fbox", "faraday", "faraday-box"]:
            skill_path = Path(f"box/skills/{skill_name}/SKILL.md")
            content = skill_path.read_text()
            assert "disable-model-invocation: true" in content

    def test_market_scan_passes(self):
        """Test market.scan passes with zero errors/warnings."""
        warnings = market.scan(Path("box/skills"))
        # market.scan returns a list of warning strings
        assert isinstance(warnings, list)
        # We expect no warnings for our clean skills
        assert len(warnings) == 0


class TestPluginBundles:
    """Test plugin bundle files exist and are valid."""

    def test_marketplace_json_exists(self):
        """Test .claude-plugin/marketplace.json exists."""
        marketplace_path = Path(".claude-plugin/marketplace.json")
        assert marketplace_path.is_file()

    def test_marketplace_json_valid(self):
        """Test marketplace.json is valid JSON."""
        marketplace_path = Path(".claude-plugin/marketplace.json")
        with marketplace_path.open("r") as f:
            data = json.load(f)
        assert "name" in data
        assert "plugins" in data

    def test_claude_plugin_exists(self):
        """Test box/claude-plugin directory exists."""
        plugin_path = Path("box/claude-plugin")
        assert plugin_path.is_dir()

    def test_claude_plugin_json_exists(self):
        """Test box/claude-plugin/.claude-plugin/plugin.json exists."""
        plugin_json = Path("box/claude-plugin/.claude-plugin/plugin.json")
        assert plugin_json.is_file()

    def test_claude_plugin_hooks_exists(self):
        """Test box/claude-plugin/hooks/hooks.json exists."""
        hooks_json = Path("box/claude-plugin/hooks/hooks.json")
        assert hooks_json.is_file()

    def test_claude_plugin_mcp_exists(self):
        """Test box/claude-plugin/.mcp.json exists."""
        mcp_json = Path("box/claude-plugin/.mcp.json")
        assert mcp_json.is_file()

    def test_agy_plugin_exists(self):
        """Test box/agy-plugin directory exists."""
        plugin_path = Path("box/agy-plugin")
        assert plugin_path.is_dir()

    def test_agy_plugin_json_exists(self):
        """Test box/agy-plugin/plugin.json exists."""
        plugin_json = Path("box/agy-plugin/plugin.json")
        assert plugin_json.is_file()

    def test_agy_plugin_hooks_exists(self):
        """Test box/agy-plugin/hooks.json exists."""
        hooks_json = Path("box/agy-plugin/hooks.json")
        assert hooks_json.is_file()

    def test_agy_plugin_mcp_exists(self):
        """Test box/agy-plugin/mcp_config.json exists."""
        mcp_json = Path("box/agy-plugin/mcp_config.json")
        assert mcp_json.is_file()

    def test_no_symlinks_in_plugins(self):
        """Test no symlinks in plugin bundles."""
        for plugin_dir in [Path("box/claude-plugin"), Path("box/agy-plugin")]:
            for path in plugin_dir.rglob("*"):
                assert not path.is_symlink(), f"Found symlink: {path}"


class TestBoxSnippetCLI:
    """Test faraday box snippet CLI command."""

    def test_snippet_cursor_plain(self):
        """Test snippet command for cursor in plain text."""
        from faraday_ops.box.cli import _cmd_snippet
        import argparse

        args = argparse.Namespace(tool="cursor", json=False)
        cfg = {}
        exit_code = _cmd_snippet(cfg, args)
        assert exit_code == 0

    def test_snippet_cursor_json(self):
        """Test snippet command for cursor in JSON."""
        from faraday_ops.box.cli import _cmd_snippet
        import argparse

        args = argparse.Namespace(tool="cursor", json=True)
        cfg = {}
        exit_code = _cmd_snippet(cfg, args)
        assert exit_code == 0

    def test_snippet_all_tools(self):
        """Test snippet command for all tools."""
        from faraday_ops.box.commands import render_snippet

        for tool in SNIPPET_TOOLS:
            result = render_snippet(tool)
            assert result["tool"] == tool
            assert result["rung"] == 1
            args = result["mcp_config"]["mcpServers"]["faraday-box"]["args"]
            assert any(str(a).endswith("mcp_servers/faraday_box.py") for a in args)

    def test_plugin_mcp_entrypoints_point_to_faraday_box_server(self):
        """Plugin MCP configs point to mcp_servers/faraday_box.py, not hooks or shim."""
        for mcp_path in [Path("box/claude-plugin/.mcp.json"), Path("box/agy-plugin/mcp_config.json")]:
            data = json.loads(mcp_path.read_text(encoding="utf-8"))
            args = data["mcpServers"]["faraday-box"]["args"]
            assert any(str(a).endswith("mcp_servers/faraday_box.py") for a in args)