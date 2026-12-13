"""Tests for faraday box scan CLI and content-aware check."""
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


class TestBoxScan:
    """Test faraday box scan command."""

    def test_scan_json_output(self, tmp_workspace: Path, enabled_cfg: dict, capsys, monkeypatch):
        """Scan with --json flag produces valid JSON."""
        import argparse

        monkeypatch.setenv("FARADAY_HOME", str(tmp_workspace.parent / "fh"))
        args = argparse.Namespace(action="scan", workspace=str(tmp_workspace), json=True, refresh=False, max_files=2000)
        exit_code = cmd_box(enabled_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 0
        data = json.loads(captured.out)
        assert isinstance(data, dict)
        assert "workspace" in data
        assert "scanned" in data
        assert "cached" in data
        assert "boxed_high" in data
        assert "boxed_medium" in data
        assert "not_boxed" in data
        assert "skipped" in data
        assert "took_s" in data
        assert "items" in data

    def test_scan_text_output(self, tmp_workspace: Path, enabled_cfg: dict, capsys, monkeypatch):
        """Scan without --json produces concise summary lines."""
        import argparse

        monkeypatch.setenv("FARADAY_HOME", str(tmp_workspace.parent / "fh"))
        args = argparse.Namespace(action="scan", workspace=str(tmp_workspace), json=False, refresh=False, max_files=2000)
        exit_code = cmd_box(enabled_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 0
        assert "scanned:" in captured.out
        assert "cached:" in captured.out
        assert "boxed_high:" in captured.out
        assert "boxed_medium:" in captured.out

    def test_scan_refresh_flag(self, tmp_workspace: Path, enabled_cfg: dict, capsys, monkeypatch):
        """Scan with --refresh forces re-scan, ignoring cache."""
        import argparse

        monkeypatch.setenv("FARADAY_HOME", str(tmp_workspace.parent / "fh"))
        args = argparse.Namespace(action="scan", workspace=str(tmp_workspace), json=True, refresh=False, max_files=2000)
        cmd_box(enabled_cfg, args)
        captured = capsys.readouterr()
        data1 = json.loads(captured.out)
        assert data1["scanned"] > 0
        assert data1["cached"] == 0

        # Second scan without refresh should use cache
        args2 = argparse.Namespace(action="scan", workspace=str(tmp_workspace), json=True, refresh=False, max_files=2000)
        cmd_box(enabled_cfg, args2)
        captured2 = capsys.readouterr()
        data2 = json.loads(captured2.out)
        assert data2["scanned"] == 0
        assert data2["cached"] > 0

        # Third scan with refresh should re-scan
        args3 = argparse.Namespace(action="scan", workspace=str(tmp_workspace), json=True, refresh=True, max_files=2000)
        cmd_box(enabled_cfg, args3)
        captured3 = capsys.readouterr()
        data3 = json.loads(captured3.out)
        assert data3["scanned"] > 0
        assert data3["cached"] == 0

    def test_scan_max_files(self, tmp_workspace: Path, enabled_cfg: dict, capsys, monkeypatch):
        """Scan with --max-files limits the number of files scanned."""
        import argparse

        monkeypatch.setenv("FARADAY_HOME", str(tmp_workspace.parent / "fh"))
        args = argparse.Namespace(action="scan", workspace=str(tmp_workspace), json=True, refresh=False, max_files=2)
        cmd_box(enabled_cfg, args)
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["scanned"] <= 2
        assert len(data["items"]) <= 2

    def test_scan_malformed_config_exit_1(self, capsys):
        """Scan with malformed config returns exit code 1."""
        import argparse

        malformed_cfg = {"box": {"enabled": "not a boolean"}}
        args = argparse.Namespace(action="scan", workspace=None, json=False, refresh=False, max_files=2000)
        exit_code = cmd_box(malformed_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "config error" in captured.err.lower()


class TestBoxCheckContent:
    """Test faraday box check --content flag."""

    def test_check_content_detects_secret(self, tmp_workspace: Path, enabled_cfg: dict, capsys):
        """Check with --content flag detects secret content in file."""
        import argparse

        secret_file = tmp_workspace / "secret.txt"
        args = argparse.Namespace(action="check", targets=[str(secret_file)], workspace=str(tmp_workspace), json=True, content=True)
        exit_code = cmd_box(enabled_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 0
        data = json.loads(captured.out)
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["boxed"] is True
        assert data[0]["reason"] == "secret content"
        assert data[0]["confidence"] == "high"

    def test_check_path_only_not_boxed(self, tmp_workspace: Path, enabled_cfg: dict, capsys):
        """Check without --content flag uses path-only classification."""
        import argparse

        secret_file = tmp_workspace / "secret.txt"
        args = argparse.Namespace(action="check", targets=[str(secret_file)], workspace=str(tmp_workspace), json=True, content=False)
        exit_code = cmd_box(enabled_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 0
        data = json.loads(captured.out)
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["boxed"] is False
        assert data[0]["reason"] == "not boxed"

    def test_check_content_stdin_uses_path_only(self, enabled_cfg: dict, capsys, monkeypatch):
        """Check with --content flag but stdin target uses path-only classification."""
        import argparse
        import sys
        from io import StringIO

        monkeypatch.setattr(sys, "stdin", StringIO("Card: 4242424242424242"))
        args = argparse.Namespace(action="check", targets=["-"], workspace=None, json=True, content=True)
        exit_code = cmd_box(enabled_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 0
        data = json.loads(captured.out)
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["boxed"] is True
        assert data[0]["reason"] == "secret content"