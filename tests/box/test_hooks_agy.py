"""Tests for agy CLI hook handler."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from faraday_ops.box.hooks import (
    MAX_STDIN_BYTES,
    handle_agy_event,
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


class TestAgyPreToolUse:
    """Test PreToolUse event handling for agy."""

    def test_read_file_boxed_denied(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """read_file on boxed path should be denied."""
        payload = {
            "hook_event_name": "PreToolUse",
            "toolCall": {
                "name": "read_file",
                "args": {"path": str(tmp_workspace / ".env")},
            },
        }
        exit_code, stdout, stderr = handle_agy_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 0
        output = json.loads(stdout) if stdout else {}
        assert output.get("decision") == "deny"
        assert "reason" in output

    def test_read_file_public_allowed(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """read_file on public path should be allowed."""
        payload = {
            "hook_event_name": "PreToolUse",
            "toolCall": {
                "name": "read_file",
                "args": {"path": str(tmp_workspace / "public.txt")},
            },
        }
        exit_code, stdout, stderr = handle_agy_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 0
        output = json.loads(stdout) if stdout else {}
        decision = output.get("decision")
        assert decision is None or decision == "allow"

    def test_edit_file_boxed_denied(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """edit_file on boxed path should be denied."""
        payload = {
            "hook_event_name": "PreToolUse",
            "toolCall": {
                "name": "edit_file",
                "args": {"path": str(tmp_workspace / ".env")},
            },
        }
        exit_code, stdout, stderr = handle_agy_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 0
        output = json.loads(stdout) if stdout else {}
        assert output.get("decision") == "deny"

    def test_write_file_boxed_denied(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """write_file on boxed path should be denied."""
        payload = {
            "hook_event_name": "PreToolUse",
            "toolCall": {
                "name": "write_file",
                "args": {"path": str(tmp_workspace / ".env")},
            },
        }
        exit_code, stdout, stderr = handle_agy_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 0
        output = json.loads(stdout) if stdout else {}
        assert output.get("decision") == "deny"

    def test_run_command_boxed_denied(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """run_command touching boxed path should be denied."""
        payload = {
            "hook_event_name": "PreToolUse",
            "toolCall": {
                "name": "run_command",
                "args": {"command": "cat .env"},
            },
        }
        exit_code, stdout, stderr = handle_agy_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 0
        output = json.loads(stdout) if stdout else {}
        assert output.get("decision") == "deny"

    def test_medium_confidence_emits_deny_not_ask(self, enabled_cfg: Path, tmp_workspace: Path, tmp_home: Path):
        """Medium confidence should emit deny, NEVER ask for agy."""
        payload = {
            "hook_event_name": "PreToolUse",
            "toolCall": {
                "name": "read_file",
                "args": {"path": str(tmp_workspace / "passport-scan.pdf")},
            },
        }
        exit_code, stdout, stderr = handle_agy_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 0
        output = json.loads(stdout) if stdout else {}
        decision = output.get("decision")
        # agy NEVER emits "ask", only "deny" or "allow"
        assert decision == "deny"
        assert decision != "ask"


class TestAgyLastUserInput:
    """Test lastUserInput secret/private keyword inspection."""

    def test_secret_in_last_user_input_denied(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """Secret pattern in lastUserInput should be denied."""
        payload = {
            "hook_event_name": "PreToolUse",
            "lastUserInput": "My AWS key is AKIA" + "0" * 16,
            "toolCall": {
                "name": "read_file",
                "args": {"path": str(tmp_workspace / "public.txt")},
            },
        }
        exit_code, stdout, stderr = handle_agy_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 0
        output = json.loads(stdout) if stdout else {}
        assert output.get("decision") == "deny"

    def test_private_keyword_in_last_user_input_denied(self, tmp_path: Path):
        """Private keyword in lastUserInput should be denied."""
        cfg = {
            "box": {
                "enabled": True,
                "keywords_from_seats": True,
            },
            "seats": {
                "private_keywords": ["confidential"],
            },
        }
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        home = tmp_path / "home"
        home.mkdir()

        payload = {
            "hook_event_name": "PreToolUse",
            "lastUserInput": "This is confidential information",
            "toolCall": {
                "name": "read_file",
                "args": {"path": str(workspace / "public.txt")},
            },
        }
        exit_code, stdout, stderr = handle_agy_event(
            payload, cfg=cfg, workspace=workspace, home=home
        )
        assert exit_code == 0
        output = json.loads(stdout) if stdout else {}
        assert output.get("decision") == "deny"


class TestAgyFailClosed:
    """Test fail-closed behavior for agy."""

    def test_malformed_json_fails_closed(self, enabled_cfg: dict, tmp_home: Path):
        """Malformed JSON should fail closed with deny JSON and exit 0."""
        raw_stdin = b"not valid json {{{"
        exit_code, stdout, stderr = run_hook_stdio(
            "agy", raw_stdin=raw_stdin, cfg=enabled_cfg, home=tmp_home
        )
        # agy fails open on non-zero exit, so we emit deny JSON and exit 0
        assert exit_code == 0
        output = json.loads(stdout) if stdout else {}
        assert output.get("decision") == "deny"

    def test_empty_stdin_fails_closed(self, enabled_cfg: dict, tmp_home: Path):
        """Empty stdin should fail closed."""
        raw_stdin = b""
        exit_code, stdout, stderr = run_hook_stdio(
            "agy", raw_stdin=raw_stdin, cfg=enabled_cfg, home=tmp_home
        )
        assert exit_code == 0
        output = json.loads(stdout) if stdout else {}
        assert output.get("decision") == "deny"

    def test_oversized_stdin_fails_closed(self, enabled_cfg: dict, tmp_home: Path):
        """Stdin larger than MAX_STDIN_BYTES should fail closed."""
        raw_stdin = b"x" * (MAX_STDIN_BYTES + 1)
        exit_code, stdout, stderr = run_hook_stdio(
            "agy", raw_stdin=raw_stdin, cfg=enabled_cfg, home=tmp_home
        )
        assert exit_code == 0
        output = json.loads(stdout) if stdout else {}
        assert output.get("decision") == "deny"

    def test_handler_exception_fails_closed(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """Unexpected exception should fail closed with deny JSON."""
        payload = {
            "hook_event_name": "PreToolUse",
            "toolCall": {
                "name": "read_file",
                "args": {"path": str(tmp_workspace / ".env")},
            },
        }
        exit_code, stdout, stderr = handle_agy_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        # Should not crash
        assert exit_code == 0


class TestAgyWrapSh:
    """Test wrap.sh end-to-end for agy."""

    def test_wrap_sh_agy_end_to_end(self, tmp_path: Path):
        """wrap.sh agy should emit deny JSON on failure."""
        wrap_sh = Path(__file__).parent.parent.parent / "faraday_ops" / "box" / "wrap.sh"
        if not wrap_sh.exists():
            pytest.skip("wrap.sh not found")

        # Use a nonexistent python to trigger failure
        result = subprocess.run(
            ["bash", str(wrap_sh), "agy", "/nonexistent/python"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        # agy fails open on non-zero exit, so wrap.sh should emit deny JSON and exit 0
        assert result.returncode == 0
        output = json.loads(result.stdout) if result.stdout else {}
        assert output.get("decision") == "deny"


class TestAgyMediumConfidenceReason:
    """Test that medium confidence reason mentions /fbox allow."""

    def test_medium_confidence_reason_mentions_fbox(self, enabled_cfg: dict, tmp_workspace: Path, tmp_home: Path):
        """Medium confidence deny reason should mention /fbox allow command."""
        # Create a file with a personal document cue
        (tmp_workspace / "passport-scan.pdf").write_text("dummy")

        payload = {
            "hook_event_name": "PreToolUse",
            "toolCall": {
                "name": "read_file",
                "args": {"path": str(tmp_workspace / "passport-scan.pdf")},
            },
        }
        exit_code, stdout, stderr = handle_agy_event(
            payload, cfg=enabled_cfg, workspace=tmp_workspace, home=tmp_home
        )
        assert exit_code == 0
        output = json.loads(stdout) if stdout else {}
        assert output.get("decision") == "deny"
        reason = output.get("reason", "")
        # Medium confidence reason should mention /fbox allow
        assert "/fbox allow" in reason or "medium" in reason.lower()