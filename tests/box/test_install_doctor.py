"""Tests for faraday box install, uninstall, doctor, profile, and status commands."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from faraday_ops.box.install import (
    InstallAction,
    PROFILES,
    get_profile,
    install_box,
    preview_install,
    run_doctor,
    set_profile,
    tool_rungs,
    uninstall_box,
)


@pytest.fixture
def scratch_home(tmp_path: Path) -> Path:
    """Create a scratch HOME directory."""
    home = tmp_path / "home"
    home.mkdir()
    return home


@pytest.fixture
def scratch_faraday_home(tmp_path: Path) -> Path:
    """Create a scratch FARADAY_HOME directory."""
    faraday_home = tmp_path / "faraday"
    faraday_home.mkdir()
    return faraday_home


@pytest.fixture
def minimal_cfg() -> dict:
    """Return a minimal config with box enabled."""
    return {
        "box": {
            "enabled": True,
            "paths": [".env", "**/secrets/**"],
        }
    }


class TestPreviewInstall:
    """Test preview_install function."""

    def test_preview_install_returns_actions(self, scratch_home: Path, scratch_faraday_home: Path):
        """preview_install returns a list of InstallAction."""
        actions = preview_install(
            user_home=scratch_home,
            faraday_home=scratch_faraday_home,
        )
        assert isinstance(actions, list)
        assert len(actions) > 0
        for action in actions:
            assert isinstance(action, InstallAction)
            assert action.tool in ("claude", "agy", "faraday")
            assert action.kind in ("hooks", "mcp", "skills", "config", "snapshot")
            assert isinstance(action.summary, str)
            assert isinstance(action.existed, bool)

    def test_preview_install_with_tools_filter(self, scratch_home: Path, scratch_faraday_home: Path):
        """preview_install respects tools filter."""
        actions = preview_install(
            tools=["claude"],
            user_home=scratch_home,
            faraday_home=scratch_faraday_home,
        )
        # When tools filter is set, only that tool's actions should appear (plus faraday config)
        tool_actions = [a for a in actions if a.tool != "faraday"]
        assert all(action.tool == "claude" for action in tool_actions)

    def test_preview_install_detects_existing_files(self, scratch_home: Path, scratch_faraday_home: Path):
        """preview_install marks existed=True for files that already exist."""
        # Create a pre-existing settings file
        claude_dir = scratch_home / ".claude"
        claude_dir.mkdir()
        settings_file = claude_dir / "settings.json"
        settings_file.write_text('{"existing": true}')

        actions = preview_install(
            user_home=scratch_home,
            faraday_home=scratch_faraday_home,
        )
        # Find the hooks action for claude
        hooks_actions = [a for a in actions if a.tool == "claude" and a.kind == "hooks"]
        assert len(hooks_actions) > 0
        # At least one should have existed=True
        assert any(a.existed for a in hooks_actions)


class TestInstallBox:
    """Test install_box function."""

    def test_install_box_dry_run_no_writes(self, scratch_home: Path, scratch_faraday_home: Path, minimal_cfg: dict):
        """install_box with dry_run=True does not write any files."""
        result = install_box(
            cfg=minimal_cfg,
            user_home=scratch_home,
            faraday_home=scratch_faraday_home,
            dry_run=True,
        )
        assert "actions" in result
        assert len(result["actions"]) > 0
        # Verify no files were written
        assert not (scratch_home / ".claude" / "settings.json").exists()
        assert not (scratch_home / ".claude.json").exists()

    def test_install_box_yes_installs_files(self, scratch_home: Path, scratch_faraday_home: Path, minimal_cfg: dict):
        """install_box with yes=True installs hooks, MCP, and skills."""
        result = install_box(
            cfg=minimal_cfg,
            user_home=scratch_home,
            faraday_home=scratch_faraday_home,
            yes=True,
        )
        assert "actions" in result
        assert len(result["actions"]) > 0
        # Verify files were written
        assert (scratch_home / ".claude" / "settings.json").exists()
        assert (scratch_home / ".claude.json").exists()

    def test_install_box_decline_aborts(self, scratch_home: Path, scratch_faraday_home: Path, minimal_cfg: dict):
        """install_box with confirm_fn returning False aborts with zero writes."""
        def decline_confirm(prompt: str) -> bool:
            return False

        result = install_box(
            cfg=minimal_cfg,
            user_home=scratch_home,
            faraday_home=scratch_faraday_home,
            yes=False,
            confirm_fn=decline_confirm,
        )
        assert result.get("ok") is False
        assert result.get("cancelled") is True
        # Verify no files were written
        assert not (scratch_home / ".claude" / "settings.json").exists()

    def test_install_box_preserves_existing_settings(self, scratch_home: Path, scratch_faraday_home: Path, minimal_cfg: dict):
        """install_box preserves pre-existing keys in settings files."""
        # Create pre-existing settings with custom keys
        claude_dir = scratch_home / ".claude"
        claude_dir.mkdir()
        settings_file = claude_dir / "settings.json"
        settings_file.write_text('{"custom_key": "custom_value", "other": 123}')

        result = install_box(
            cfg=minimal_cfg,
            user_home=scratch_home,
            faraday_home=scratch_faraday_home,
            yes=True,
        )
        assert "actions" in result
        # Verify the settings file still has the custom keys
        updated = json.loads(settings_file.read_text())
        assert "custom_key" in updated
        assert updated["custom_key"] == "custom_value"


class TestUninstallBox:
    """Test uninstall_box function."""

    def test_uninstall_box_restores_byte_identical(self, scratch_home: Path, scratch_faraday_home: Path, minimal_cfg: dict):
        """uninstall_box restores settings files byte-identically."""
        # Create pre-existing settings with custom formatting
        claude_dir = scratch_home / ".claude"
        claude_dir.mkdir()
        settings_file = claude_dir / "settings.json"
        original_content = b'{"custom": "value", "number": 42}\n'
        settings_file.write_bytes(original_content)

        # Install
        install_result = install_box(
            cfg=minimal_cfg,
            user_home=scratch_home,
            faraday_home=scratch_faraday_home,
            yes=True,
        )
        assert install_result.get("ok") is True

        # Uninstall
        uninstall_result = uninstall_box(
            cfg=minimal_cfg,
            user_home=scratch_home,
            faraday_home=scratch_faraday_home,
        )
        assert uninstall_result.get("ok") is True

        # Verify byte-identical restoration
        assert settings_file.read_bytes() == original_content

    def test_uninstall_box_idempotent(self, scratch_home: Path, scratch_faraday_home: Path, minimal_cfg: dict):
        """uninstall_box can be run twice without error."""
        # Install
        install_result = install_box(
            cfg=minimal_cfg,
            user_home=scratch_home,
            faraday_home=scratch_faraday_home,
            yes=True,
        )
        assert install_result.get("ok") is True

        # Uninstall twice
        uninstall_result1 = uninstall_box(
            cfg=minimal_cfg,
            user_home=scratch_home,
            faraday_home=scratch_faraday_home,
        )
        assert uninstall_result1.get("ok") is True

        uninstall_result2 = uninstall_box(
            cfg=minimal_cfg,
            user_home=scratch_home,
            faraday_home=scratch_faraday_home,
        )
        assert uninstall_result2.get("ok") is True


class TestToolRungs:
    """Test tool_rungs function."""

    def test_tool_rungs_returns_dict(self, minimal_cfg: dict):
        """tool_rungs returns a dict of tool -> rung info."""
        rungs = tool_rungs(cfg=minimal_cfg)
        assert isinstance(rungs, dict)
        assert len(rungs) > 0
        for tool, info in rungs.items():
            assert isinstance(info, dict)
            assert "rung" in info
            assert "reason" in info

    def test_tool_rungs_agy_ide_capped_at_rung_1(self, minimal_cfg: dict):
        """tool_rungs caps agy_ide at Rung 1 (asked)."""
        rungs = tool_rungs(cfg=minimal_cfg)
        if "agy_ide" in rungs:
            assert rungs["agy_ide"]["rung"] <= 1


class TestRunDoctor:
    """Test run_doctor function."""

    def test_run_doctor_returns_checks(self, minimal_cfg: dict):
        """run_doctor returns a dict with checks and rungs."""
        result = run_doctor(cfg=minimal_cfg)
        # run_doctor returns a flat dict with check keys
        assert "bwrap" in result
        assert "pdftotext" in result
        assert "pdftoppm" in result
        assert "tesseract" in result
        assert "rungs" in result
        assert isinstance(result["rungs"], dict)

    def test_run_doctor_checks_bwrap(self, minimal_cfg: dict):
        """run_doctor checks for bwrap availability."""
        result = run_doctor(cfg=minimal_cfg)
        assert "bwrap" in result

    def test_run_doctor_checks_pdftotext(self, minimal_cfg: dict):
        """run_doctor checks for pdftotext availability."""
        result = run_doctor(cfg=minimal_cfg)
        assert "pdftotext" in result

    def test_run_doctor_checks_hooks(self, minimal_cfg: dict):
        """run_doctor checks if hooks are installed."""
        result = run_doctor(cfg=minimal_cfg)
        assert "claude_hooks" in result
        assert "agy_hooks" in result


class TestProfiles:
    """Test PROFILES, get_profile, and set_profile."""

    def test_profiles_dict_exists(self):
        """PROFILES is a dict with strict, balanced, audit."""
        assert isinstance(PROFILES, dict)
        assert "strict" in PROFILES
        assert "balanced" in PROFILES
        assert "audit" in PROFILES

    def test_get_profile_returns_config(self, minimal_cfg: dict):
        """get_profile returns a dict with name and settings."""
        result = get_profile(cfg=minimal_cfg)
        assert "name" in result
        assert "settings" in result
        assert isinstance(result["settings"], dict)

    def test_set_profile_preset(self, scratch_faraday_home: Path, minimal_cfg: dict):
        """set_profile with a preset name updates config."""
        result = set_profile("strict", cfg=minimal_cfg, faraday_home=scratch_faraday_home)
        assert "name" in result
        assert "settings" in result

    def test_set_profile_key_value(self, scratch_faraday_home: Path, minimal_cfg: dict):
        """set_profile with key=value pairs updates config."""
        updates = {"enabled": True, "paths": [".env"]}
        result = set_profile(updates, cfg=minimal_cfg, faraday_home=scratch_faraday_home)
        assert "name" in result
        assert "settings" in result


class TestCLIIntegration:
    """Test CLI integration for install, uninstall, doctor, profile, status."""

    def test_cli_install_dry_run(self, capsys):
        """faraday box install --dry-run --json works."""
        import argparse
        from faraday_ops.box.cli import cmd_box

        args = argparse.Namespace(action="install", yes=False, dry_run=True, tools=None, json=True)
        exit_code = cmd_box({}, args)
        captured = capsys.readouterr()
        assert exit_code == 0
        data = json.loads(captured.out)
        assert "actions" in data

    def test_cli_uninstall(self, capsys):
        """faraday box uninstall --json works."""
        import argparse
        from faraday_ops.box.cli import cmd_box

        args = argparse.Namespace(action="uninstall", json=True)
        exit_code = cmd_box({}, args)
        captured = capsys.readouterr()
        assert exit_code == 0
        data = json.loads(captured.out)
        assert "actions" in data

    def test_cli_doctor(self, capsys):
        """faraday box doctor --json works."""
        import argparse
        from faraday_ops.box.cli import cmd_box

        args = argparse.Namespace(action="doctor", json=True)
        exit_code = cmd_box({}, args)
        captured = capsys.readouterr()
        assert exit_code == 0
        data = json.loads(captured.out)
        assert "checks" in data
        assert "rungs" in data

    def test_cli_profile_show(self, capsys):
        """faraday box profile show --json works."""
        import argparse
        from faraday_ops.box.cli import cmd_box

        args = argparse.Namespace(action="profile", profile_action="show", json=True)
        exit_code = cmd_box({}, args)
        captured = capsys.readouterr()
        assert exit_code == 0
        data = json.loads(captured.out)
        assert "name" in data
        assert "config" in data

    def test_cli_profile_set_preset(self, capsys):
        """faraday box profile set strict --json works."""
        import argparse
        from faraday_ops.box.cli import cmd_box

        args = argparse.Namespace(action="profile", profile_action="set", preset="strict", keys=[], json=True)
        exit_code = cmd_box({}, args)
        captured = capsys.readouterr()
        assert exit_code == 0
        data = json.loads(captured.out)
        assert "name" in data

    def test_cli_status_includes_rungs(self, capsys):
        """faraday box status --json includes rungs."""
        import argparse
        from faraday_ops.box.cli import cmd_box

        args = argparse.Namespace(action="status", json=True)
        exit_code = cmd_box({"box": {"enabled": True}}, args)
        captured = capsys.readouterr()
        assert exit_code == 0
        data = json.loads(captured.out)
        assert "rungs" in data
        assert isinstance(data["rungs"], dict)

    def test_doctor_and_rungs_ignore_non_box_hooks(self, scratch_home: Path, scratch_faraday_home: Path):
        """Pre-existing settings/hooks files without Box hooks report False and not Rung 2."""
        (scratch_home / ".claude").mkdir(parents=True)
        (scratch_home / ".claude" / "settings.json").write_text('{"hooks": {"PreToolUse": [{"command": "echo hi"}]}}')
        (scratch_home / ".gemini" / "config").mkdir(parents=True)
        (scratch_home / ".gemini" / "config" / "hooks.json").write_text('{"PreToolUse": [{"command": "echo hi"}]}')

        doc = run_doctor(cfg={"box": {"enabled": True}}, user_home=scratch_home, faraday_home=scratch_faraday_home)
        assert doc["claude_hooks"] is False
        assert doc["agy_hooks"] is False

        rungs = tool_rungs(
            cfg={"box": {"enabled": True}},
            user_home=scratch_home,
            faraday_home=scratch_faraday_home,
            which_fn=lambda name: f"/usr/bin/{name}",
        )
        assert rungs["claude"]["rung"] == 1
        assert rungs["agy"]["rung"] == 1

    def test_tool_rungs_reports_disabled_when_box_off(self, scratch_home: Path, scratch_faraday_home: Path):
        """Installed Box hooks report Rung 0 (box disabled) when box.enabled is False."""
        install_box(cfg={"box": {"enabled": True}}, user_home=scratch_home, faraday_home=scratch_faraday_home, yes=True)
        rungs = tool_rungs(
            cfg={"box": {"enabled": False}},
            user_home=scratch_home,
            faraday_home=scratch_faraday_home,
            which_fn=lambda name: f"/usr/bin/{name}",
        )
        assert rungs["claude"] == {"rung": 0, "reason": "box disabled"}
        assert rungs["agy"] == {"rung": 0, "reason": "box disabled"}

    def test_install_box_idempotent_and_uses_mcp_entrypoint(self, scratch_home: Path, scratch_faraday_home: Path, minimal_cfg: dict):
        """Calling install_box twice does not duplicate hooks and configures mcp_servers/faraday_box.py."""
        install_box(cfg=minimal_cfg, user_home=scratch_home, faraday_home=scratch_faraday_home, yes=True)
        install_box(cfg=minimal_cfg, user_home=scratch_home, faraday_home=scratch_faraday_home, yes=True)

        claude_settings = json.loads((scratch_home / ".claude" / "settings.json").read_text())
        assert len(claude_settings["hooks"]["PreToolUse"]) == 1
        assert len(claude_settings["hooks"]["UserPromptSubmit"]) == 1
        assert claude_settings["hooks"]["PreToolUse"][0]["matcher"] == "*"
        assert "wrap.sh claude" in claude_settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        assert "wrap.sh claude" in claude_settings["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]

        agy_hooks = json.loads((scratch_home / ".gemini" / "config" / "hooks.json").read_text())
        assert len(agy_hooks["PreToolUse"]) == 1
        assert "wrap.sh agy" in agy_hooks["PreToolUse"][0]["command"]

        claude_mcp = json.loads((scratch_home / ".claude.json").read_text())
        assert claude_mcp["mcpServers"]["faraday-box"]["args"][0].endswith("mcp_servers/faraday_box.py")

        agy_mcp = json.loads((scratch_home / ".gemini" / "config" / "mcp_config.json").read_text())
        assert agy_mcp["mcpServers"]["faraday-box"]["args"][0].endswith("mcp_servers/faraday_box.py")

    def test_get_profile_empty_cfg_returns_normalized_defaults(self):
        """get_profile returns normalized Box settings even when cfg is empty."""
        prof = get_profile(cfg={})
        assert prof["name"] == "custom"
        assert "enabled" in prof["settings"]
        assert "paths" in prof["settings"]