"""Tests for faraday box CLI commands."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from faraday_ops.box.cli import cmd_box


@pytest.fixture
def tmp_workspace(tmp_path: Path) -> Path:
    """Create a temporary workspace with test files."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "secret.txt").write_text("Card: 4242424242424242")
    (workspace / "public.txt").write_text("This is public content")
    (workspace / ".env").write_text("SECRET_KEY=abc123")
    return workspace


@pytest.fixture
def enabled_cfg() -> dict:
    """Return a config with box enabled."""
    return {
        "box": {
            "enabled": True,
            "paths": [".env", "**/secrets/**"],
            "projects_from_improve": False,
            "keywords_from_seats": False,
            "content_scan": True,
            "scan_secrets": True,
        }
    }


@pytest.fixture
def disabled_cfg() -> dict:
    """Return a config with box disabled."""
    return {
        "box": {
            "enabled": False,
        }
    }


class TestBoxCheck:
    """Test faraday box check command."""

    def test_check_path_boxed(self, tmp_workspace: Path, enabled_cfg: dict, capsys):
        """Check a path that matches box policy."""
        import argparse

        args = argparse.Namespace(action="check", targets=[str(tmp_workspace / ".env")], workspace=str(tmp_workspace), json=False)
        exit_code = cmd_box(enabled_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 0
        assert "boxed" in captured.out
        assert ".env" in captured.out

    def test_check_path_not_boxed(self, tmp_workspace: Path, enabled_cfg: dict, capsys):
        """Check a path that does not match box policy."""
        import argparse

        args = argparse.Namespace(action="check", targets=[str(tmp_workspace / "public.txt")], workspace=str(tmp_workspace), json=False)
        exit_code = cmd_box(enabled_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 0
        assert "not boxed" in captured.out

    def test_check_stdin_secret_canary(self, enabled_cfg: dict, capsys, monkeypatch):
        """Check stdin text with a secret canary; canary must never appear in output."""
        import argparse
        import sys
        from io import StringIO

        canary = "SECRET_CANARY_XYZ_123"
        secret_text = f"Card: {canary}"

        # Mock stdin
        monkeypatch.setattr(sys, "stdin", StringIO(secret_text))

        args = argparse.Namespace(action="check", targets=["-"], workspace=None, json=False)
        exit_code = cmd_box(enabled_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 0
        assert "boxed" in captured.out
        # Canary must never appear in output
        assert canary not in captured.out
        assert canary not in captured.err

    def test_check_json_output(self, tmp_workspace: Path, enabled_cfg: dict, capsys):
        """Check with --json flag produces valid JSON."""
        import argparse

        args = argparse.Namespace(action="check", targets=[str(tmp_workspace / ".env")], workspace=str(tmp_workspace), json=True)
        exit_code = cmd_box(enabled_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 0
        data = json.loads(captured.out)
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["boxed"] is True
        assert "reason" in data[0]

    def test_check_malformed_config_exit_1(self, capsys):
        """Check with malformed config returns exit code 1."""
        import argparse

        malformed_cfg = {"box": {"enabled": "not a boolean"}}
        args = argparse.Namespace(action="check", targets=["/some/path"], workspace=None, json=False)
        exit_code = cmd_box(malformed_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "config error" in captured.err.lower()

    def test_check_full_cfg_honors_private_projects_and_keywords(self, tmp_path: Path, capsys, monkeypatch):
        import argparse
        import sys
        from io import StringIO

        proj = tmp_path / "client-x"
        proj.mkdir()
        target = proj / "notes.txt"
        target.write_text("plain", encoding="utf-8")
        full_cfg = {
            "box": {"enabled": True, "paths": []},
            "improve": {"private_projects": [str(proj)]},
            "seats": {"private_keywords": ["TopSecretProject"]},
        }
        args = argparse.Namespace(action="check", targets=[str(target)], workspace=str(tmp_path), json=True)
        assert cmd_box(full_cfg, args) == 0
        out = json.loads(capsys.readouterr().out)
        assert out[0]["boxed"] is True
        assert out[0]["reason"] == "private project"

        monkeypatch.setattr(sys, "stdin", StringIO("Discuss TopSecretProject rollout"))
        args_kw = argparse.Namespace(action="check", targets=["-"], workspace=None, json=True)
        assert cmd_box(full_cfg, args_kw) == 0
        out_kw = json.loads(capsys.readouterr().out)
        assert out_kw[0]["boxed"] is True
        assert out_kw[0]["reason"] == "private keyword"

    def test_check_disabled_box(self, tmp_workspace: Path, disabled_cfg: dict, capsys):
        """Check with box disabled returns disabled reason."""
        import argparse

        args = argparse.Namespace(action="check", targets=[str(tmp_workspace / ".env")], workspace=str(tmp_workspace), json=False)
        exit_code = cmd_box(disabled_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 0
        assert "not boxed" in captured.out
        assert "disabled" in captured.out


class TestBoxExplain:
    """Test faraday box explain command."""

    def test_explain_path(self, tmp_workspace: Path, enabled_cfg: dict, capsys):
        """Explain a path that matches box policy."""
        import argparse

        args = argparse.Namespace(action="explain", path=str(tmp_workspace / ".env"), workspace=str(tmp_workspace), json=False)
        exit_code = cmd_box(enabled_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 0
        assert "boxed" in captured.out
        assert "reason" in captured.out.lower() or "pattern" in captured.out.lower()

    def test_explain_json_output(self, tmp_workspace: Path, enabled_cfg: dict, capsys):
        """Explain with --json flag produces valid JSON."""
        import argparse

        args = argparse.Namespace(action="explain", path=str(tmp_workspace / ".env"), workspace=str(tmp_workspace), json=True)
        exit_code = cmd_box(enabled_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 0
        data = json.loads(captured.out)
        assert "path" in data
        assert "boxed" in data
        assert "reason" in data

    def test_explain_never_prints_content(self, tmp_workspace: Path, enabled_cfg: dict, capsys):
        """Explain never prints file content."""
        import argparse

        secret_content = "SECRET_CONTENT_SHOULD_NOT_APPEAR"
        (tmp_workspace / "secret.txt").write_text(secret_content)

        args = argparse.Namespace(action="explain", path=str(tmp_workspace / "secret.txt"), workspace=str(tmp_workspace), json=False)
        exit_code = cmd_box(enabled_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 0
        # Content must never appear in output
        assert secret_content not in captured.out
        assert secret_content not in captured.err


class TestBoxStatus:
    """Test faraday box status command."""

    def test_status_enabled(self, enabled_cfg: dict, capsys):
        """Status with box enabled."""
        import argparse

        args = argparse.Namespace(action="status", json=False)
        exit_code = cmd_box(enabled_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 0
        assert "enabled" in captured.out.lower()
        assert "true" in captured.out.lower()

    def test_status_disabled(self, disabled_cfg: dict, capsys):
        """Status with box disabled."""
        import argparse

        args = argparse.Namespace(action="status", json=False)
        exit_code = cmd_box(disabled_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 0
        assert "enabled" in captured.out.lower()
        assert "false" in captured.out.lower()

    def test_status_json_output(self, enabled_cfg: dict, capsys):
        """Status with --json flag produces valid JSON."""
        import argparse

        args = argparse.Namespace(action="status", json=True)
        exit_code = cmd_box(enabled_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 0
        data = json.loads(captured.out)
        assert "enabled" in data
        assert "paths_count" in data
        assert data["enabled"] is True

    def test_status_malformed_config_exit_1(self, capsys):
        """Status with malformed config returns exit code 1."""
        import argparse

        malformed_cfg = {"box": {"enabled": "not a boolean"}}
        args = argparse.Namespace(action="status", json=False)
        exit_code = cmd_box(malformed_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "config error" in captured.err.lower()