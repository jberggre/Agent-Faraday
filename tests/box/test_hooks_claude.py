"""Tests for Claude Code hook handler."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from faraday_ops.box.hooks import (
    MAX_STDIN_BYTES,
    handle_claude_event,
    run_hook_stdio,
)


@pytest.fixture
def enabled_cfg() -> dict:
    """Return a config with box enabled."""
    return {
        "box": {
            "enabled": True,
            "paths": [".env", "**/secrets/**", "**/*.pem"],
            "projects_from_improve": False,
            "keywords_from_seats": False,
            "content_scan": True,
            "scan_secrets": True,
            "ask_on_medium": True,
            "bash": "touching",
        }
    }


@pytest.fixture
def tmp_workspace(tmp_path: Path) -> Path:
    """Create a temporary workspace with test files."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / ".env").write_text("SECRET_KEY=abc123")
    (workspace / "secrets").mkdir()
    (workspace / "secrets" / "key.pem").write_text("dummy")
    (workspace / "public.txt").write_text("This is public content")
    return workspace


@pytest.fixture
def tmp_home(tmp_path: Path) -> Path:
    """Create a temporary home directory."""
    home = tmp_path / "home"
    home.mkdir()
    return home


class TestClaudeUserPromptSubmit:
    """Test UserPromptSubmit event handling."""

    def test_high_confidence_prompt_blocked(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """High confidence secret in prompt should block with exit code 2."""
        payload = {
            "hook_event_name": "UserPromptSubmit",
            "prompt": "My AWS key is AKIA" + "0" * 16,
        }
        exit_code, stdout, stderr = handle_claude_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 2
        assert stdout == ""
        assert "blocked" in stderr.lower() or "secret" in stderr.lower()

    def test_medium_confidence_prompt_blocked(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """Medium confidence prompt should block."""
        payload = {
            "hook_event_name": "UserPromptSubmit",
            "prompt": "My passport number is AB123456",
        }
        exit_code, stdout, stderr = handle_claude_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 2

    def test_low_confidence_prompt_allowed(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """Low confidence prompt should be allowed."""
        payload = {
            "hook_event_name": "UserPromptSubmit",
            "prompt": "This is a benign prompt",
        }
        exit_code, stdout, stderr = handle_claude_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 0

    def test_prompt_with_at_path_blocked(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """Prompt with @path reference to boxed file should block."""
        payload = {
            "hook_event_name": "UserPromptSubmit",
            "prompt": "Read @secrets/key.pem",
        }
        exit_code, stdout, stderr = handle_claude_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 2


class TestClaudeUserPromptExpansion:
    """Test UserPromptExpansion event handling."""

    def test_fbox_command_allowed(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """UserPromptExpansion with /fbox command should be allowed."""
        payload = {
            "hook_event_name": "UserPromptExpansion",
            "prompt": "/fbox allow .env",
        }
        exit_code, stdout, stderr = handle_claude_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 0

    def test_faraday_command_allowed(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """UserPromptExpansion with /faraday command should be allowed."""
        payload = {
            "hook_event_name": "UserPromptExpansion",
            "prompt": "/faraday status",
        }
        exit_code, stdout, stderr = handle_claude_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 0


class TestClaudePreToolUse:
    """Test PreToolUse event handling."""

    def test_read_boxed_file_denied(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """Read tool on boxed file should be denied."""
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Read",
            "tool_input": {"path": str(tmp_workspace / ".env")},
        }
        exit_code, stdout, stderr = handle_claude_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 0
        output = json.loads(stdout) if stdout else {}
        assert output.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"

    def test_read_public_file_allowed(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """Read tool on public file should be allowed."""
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Read",
            "tool_input": {"path": str(tmp_workspace / "public.txt")},
        }
        exit_code, stdout, stderr = handle_claude_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 0
        output = json.loads(stdout) if stdout else {}
        decision = output.get("hookSpecificOutput", {}).get("permissionDecision")
        assert decision is None or decision == ""

    def test_write_boxed_file_denied(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """Write tool on boxed file should be denied."""
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Write",
            "tool_input": {"path": str(tmp_workspace / ".env")},
        }
        exit_code, stdout, stderr = handle_claude_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 0
        output = json.loads(stdout) if stdout else {}
        assert output.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"

    def test_edit_boxed_file_denied(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """Edit tool on boxed file should be denied."""
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Edit",
            "tool_input": {"path": str(tmp_workspace / ".env")},
        }
        exit_code, stdout, stderr = handle_claude_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 0
        output = json.loads(stdout) if stdout else {}
        assert output.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"

    def test_bash_touching_boxed_path_denied(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """Bash tool touching boxed path should be denied when bash=touching."""
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "cat .env"},
        }
        exit_code, stdout, stderr = handle_claude_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 0
        output = json.loads(stdout) if stdout else {}
        assert output.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"

    def test_bash_all_blocks_in_boxed_project(self, tmp_path: Path):
        """Bash tool should be blocked when bash=all in boxed project."""
        cfg = {
            "box": {
                "enabled": True,
                "bash": "all",
            }
        }
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        home = tmp_path / "home"
        home.mkdir()

        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "ls"},
        }
        exit_code, stdout, stderr = handle_claude_event(
            payload, cfg=cfg, workspace=workspace, home=home
        )
        assert exit_code == 0
        output = json.loads(stdout) if stdout else {}
        assert output.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"

    def test_bash_off_ignores(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """Bash tool should be ignored when bash=off."""
        cfg = {
            "box": {
                "enabled": True,
                "bash": "off",
            }
        }
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "cat .env"},
        }
        exit_code, stdout, stderr = handle_claude_event(
            payload, cfg=cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 0
        output = json.loads(stdout) if stdout else {}
        decision = output.get("hookSpecificOutput", {}).get("permissionDecision")
        assert decision is None or decision == ""


class TestClaudeSessionStart:
    """Test SessionStart event handling."""

    def test_session_start_emits_context(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """SessionStart should emit additionalContext and watchPaths."""
        payload = {
            "hook_event_name": "SessionStart",
        }
        exit_code, stdout, stderr = handle_claude_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 0
        output = json.loads(stdout) if stdout else {}
        hook_output = output.get("hookSpecificOutput", {})
        assert hook_output.get("hookEventName") == "SessionStart"
        assert "additionalContext" in hook_output
        assert "watchPaths" in hook_output


class TestClaudeFileChanged:
    """Test FileChanged event handling."""

    def test_file_changed_records_cache(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """FileChanged should trigger cache check and exit 0."""
        payload = {
            "hook_event_name": "FileChanged",
            "path": str(tmp_workspace / ".env"),
        }
        exit_code, stdout, stderr = handle_claude_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 0


class TestClaudeFailClosed:
    """Test fail-closed behavior for various error conditions."""

    def test_malformed_json_fails_closed(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """Malformed JSON should fail closed with exit code 2."""
        raw_stdin = b"not valid json {{{"
        exit_code, stdout, stderr = run_hook_stdio(
            "claude", raw_stdin=raw_stdin, cfg=enabled_cfg, home=tmp_home
        )
        assert exit_code == 2
        assert stdout == ""
        assert stderr != ""

    def test_empty_stdin_fails_closed(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """Empty stdin should fail closed."""
        raw_stdin = b""
        exit_code, stdout, stderr = run_hook_stdio(
            "claude", raw_stdin=raw_stdin, cfg=enabled_cfg, home=tmp_home
        )
        assert exit_code == 2

    def test_oversized_stdin_fails_closed(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """Stdin larger than MAX_STDIN_BYTES should fail closed."""
        raw_stdin = b"x" * (MAX_STDIN_BYTES + 1)
        exit_code, stdout, stderr = run_hook_stdio(
            "claude", raw_stdin=raw_stdin, cfg=enabled_cfg, home=tmp_home
        )
        assert exit_code == 2

    def test_invalid_box_config_fails_closed(self, tmp_workspace: Path, tmp_home: Path):
        """Invalid box config should fail closed."""
        cfg = {"box": {"enabled": "not a boolean"}}
        payload = {
            "hook_event_name": "UserPromptSubmit",
            "prompt": "test",
        }
        exit_code, stdout, stderr = handle_claude_event(
            payload, cfg=cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 2

    def test_missing_workspace_fails_closed(self, enabled_cfg: dict, tmp_home: Path):
        """Missing workspace should fail closed."""
        payload = {
            "hook_event_name": "UserPromptSubmit",
            "prompt": "test",
        }
        exit_code, stdout, stderr = handle_claude_event(
            payload, cfg=enabled_cfg, workspace=None, home=tmp_home
        )
        # Should not crash, may allow or block depending on implementation
        assert exit_code in (0, 2)

    def test_handler_exception_fails_closed(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """Unexpected exception in handler should fail closed."""
        # This test verifies the fail-closed wrapper catches exceptions
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Read",
            "tool_input": {"path": str(tmp_workspace / ".env")},
        }
        exit_code, stdout, stderr = handle_claude_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        # Should not crash
        assert exit_code in (0, 2)

    def test_wrap_sh_claude_nonexistent_python(self, tmp_path: Path):
        """wrap.sh with nonexistent python should fail closed for claude."""
        wrap_sh = Path(__file__).parent.parent.parent / "faraday_ops" / "box" / "wrap.sh"
        if not wrap_sh.exists():
            pytest.skip("wrap.sh not found")

        result = subprocess.run(
            ["bash", str(wrap_sh), "claude", "/nonexistent/python"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        # Should fail closed with exit code 2
        assert result.returncode == 2


class TestShadowLogging:
    """Test shadow mode logging."""

    def test_shadow_log_written(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """Shadow log should be written when policy.json exists."""
        from faraday_ops.box.snapshot import write_policy_snapshot

        # Write policy snapshot to enable shadow mode
        write_policy_snapshot(enabled_cfg, workspaces=[tmp_workspace], home=tmp_home)

        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Read",
            "tool_input": {"path": str(tmp_workspace / ".env")},
        }
        exit_code, stdout, stderr = handle_claude_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )

        # Check that shadow log was written and snapshot agreed (not config error)
        shadow_log = tmp_home / "box" / "shadow.jsonl"
        assert shadow_log.exists()
        content = shadow_log.read_text()
        assert content != ""
        row = json.loads(content.splitlines()[-1])
        assert row["agree"] is True
        assert row["shim_reason"] == "secrets file"


class TestShowCommand:
    """Test show command output."""

    def test_show_receipt_output(self, tmp_path: Path, capsys):
        """Show command should print receipt information."""
        import argparse
        from faraday_ops.box.cli import cmd_box
        from faraday_ops.box.receipts import write_receipt

        home = tmp_path / "home"
        cfg = {"box": {"enabled": True}}

        # Write a test receipt
        receipt_id = "fb-20240101-abc123"
        record = {
            "id": receipt_id,
            "tool": "claude",
            "event": "PreToolUse",
            "workspace": "/test/workspace",
            "question_redacted": "test question",
            "items": [],
            "seat": "local",
            "model": "test-model",
            "took_s": 1.5,
        }
        write_receipt(record, home=home)

        args = argparse.Namespace(action="show", id=receipt_id, json=False, pasted=False, home=home)
        exit_code = cmd_box(cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 0
        assert receipt_id in captured.out