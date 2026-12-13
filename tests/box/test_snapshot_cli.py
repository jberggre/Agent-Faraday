"""Tests for faraday box snapshot CLI and auto-refresh on scan."""
from __future__ import annotations

import argparse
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


class TestSnapshotCLI:
    """Test faraday box snapshot command."""

    def test_snapshot_json_output(self, tmp_workspace: Path, enabled_cfg: dict, capsys, monkeypatch):
        """Snapshot with --json flag produces valid JSON and writes policy.json."""
        monkeypatch.setenv("FARADAY_HOME", str(tmp_workspace.parent / "fh"))
        args = argparse.Namespace(action="snapshot", workspace=str(tmp_workspace), json=True)
        exit_code = cmd_box(enabled_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 0
        data = json.loads(captured.out)
        assert isinstance(data, dict)
        assert "path" in data
        assert "enabled" in data
        assert "workspaces" in data
        assert data["enabled"] is True
        # workspaces list may be empty if no .faraday-box.yaml exists in workspace
        assert isinstance(data["workspaces"], list)

        # Verify policy.json was written with correct permissions
        policy_path = Path(data["path"])
        assert policy_path.exists()
        assert policy_path.stat().st_mode & 0o777 == 0o600

        # Verify parent directory is 0700
        assert policy_path.parent.stat().st_mode & 0o777 == 0o700

    def test_snapshot_text_output(self, tmp_workspace: Path, enabled_cfg: dict, capsys, monkeypatch):
        """Snapshot without --json produces human-readable summary."""
        monkeypatch.setenv("FARADAY_HOME", str(tmp_workspace.parent / "fh"))
        args = argparse.Namespace(action="snapshot", workspace=str(tmp_workspace), json=False)
        exit_code = cmd_box(enabled_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 0
        assert "policy snapshot written:" in captured.out
        assert "enabled:" in captured.out
        assert "workspaces:" in captured.out

    def test_snapshot_no_workspace(self, tmp_path: Path, enabled_cfg: dict, capsys, monkeypatch):
        """Snapshot without --workspace flag uses default workspace."""
        monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "fh"))
        args = argparse.Namespace(action="snapshot", workspace=None, json=True)
        exit_code = cmd_box(enabled_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 0
        data = json.loads(captured.out)
        assert data["enabled"] is True
        assert len(data["workspaces"]) == 0

    def test_snapshot_malformed_config_exit_1(self, capsys):
        """Snapshot with malformed config returns exit code 1."""
        malformed_cfg = {"box": {"enabled": "not a boolean"}}
        args = argparse.Namespace(action="snapshot", workspace=None, json=False)
        exit_code = cmd_box(malformed_cfg, args)
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "config error" in captured.err.lower()


class TestScanAutoRefresh:
    """Test that scan auto-refreshes policy.json."""

    def test_scan_creates_policy_json(self, tmp_workspace: Path, enabled_cfg: dict, capsys, monkeypatch):
        """Scan creates policy.json alongside index.json."""
        monkeypatch.setenv("FARADAY_HOME", str(tmp_workspace.parent / "fh"))
        args = argparse.Namespace(action="scan", workspace=str(tmp_workspace), json=True, refresh=False, max_files=2000)
        exit_code = cmd_box(enabled_cfg, args)
        capsys.readouterr()

        assert exit_code == 0

        # Verify both index.json and policy.json exist
        fh_dir = tmp_workspace.parent / "fh"
        box_dir = fh_dir / "box"
        assert box_dir.exists()
        assert (box_dir / "index.json").exists()
        assert (box_dir / "policy.json").exists()

        # Verify policy.json has correct permissions
        policy_path = box_dir / "policy.json"
        assert policy_path.stat().st_mode & 0o777 == 0o600

    def test_scan_updates_existing_policy_json(self, tmp_workspace: Path, enabled_cfg: dict, capsys, monkeypatch):
        """Scan updates existing policy.json."""
        monkeypatch.setenv("FARADAY_HOME", str(tmp_workspace.parent / "fh"))
        args = argparse.Namespace(action="scan", workspace=str(tmp_workspace), json=True, refresh=False, max_files=2000)
        cmd_box(enabled_cfg, args)
        capsys.readouterr()

        # Read initial policy.json
        policy_path = tmp_workspace.parent / "fh" / "box" / "policy.json"
        assert policy_path.exists()
        with policy_path.open("r", encoding="utf-8") as f:
            initial = json.load(f)

        # Run scan again
        cmd_box(enabled_cfg, args)
        capsys.readouterr()

        # Verify policy.json was updated (generated_at should change)
        with policy_path.open("r", encoding="utf-8") as f:
            updated = json.load(f)

        assert updated["generated_at"] >= initial["generated_at"]