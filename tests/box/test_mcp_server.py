"""Tests for the Faraday Box MCP server."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from mcp_servers.faraday_box import (
    TOOLS,
    box_check,
    box_receipt,
    box_result,
    box_review,
    box_status,
)


@pytest.fixture
def isolated_home(tmp_path, monkeypatch):
    """Set FARADAY_HOME to a temp directory for each test."""
    home = tmp_path / "faraday_home"
    home.mkdir()
    monkeypatch.setenv("FARADAY_HOME", str(home))
    return home


@pytest.fixture
def workspace(tmp_path):
    """Create a temp workspace with a synthetic canary .env."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    # Synthetic canary (never embed literal secret shapes).
    env_file = ws / ".env"
    env_file.write_text("SECRET_KEY=" + "x" * 32 + "\n", encoding="utf-8")
    return ws


class TestToolFunctions:
    def test_box_status(self, isolated_home):
        result = box_status()
        assert result["ok"] is True
        assert "enabled" in result
        assert "paths_count" in result

    def test_box_check(self, isolated_home, workspace):
        env_file = workspace / ".env"
        result = box_check([str(env_file)], workspace=str(workspace))
        assert result["ok"] is True
        assert len(result["results"]) == 1
        assert result["results"][0]["target"] == str(env_file)
        assert "boxed" in result["results"][0]
        assert "confidence" in result["results"][0]
        assert "reason" in result["results"][0]

    def test_box_review_refuses_without_model(self, isolated_home, workspace):
        env_file = workspace / ".env"
        result = box_review([str(env_file)], "test", workspace=str(workspace))
        # Without a local model, review should refuse.
        assert result["ok"] is False
        assert "refusal" in result

    def test_box_result_not_found(self, isolated_home):
        result = box_result("nonexistent-receipt-id")
        assert result["ok"] is False
        assert "error" in result

    def test_box_receipt_not_found(self, isolated_home):
        result = box_receipt("nonexistent-receipt-id")
        assert result["ok"] is False
        assert "error" in result


class TestToolsMapping:
    def test_tools_exposes_exactly_five(self):
        assert len(TOOLS) == 5
        expected = {
            "faraday_box.box_status",
            "faraday_box.box_check",
            "faraday_box.box_review",
            "faraday_box.box_result",
            "faraday_box.box_receipt",
        }
        assert set(TOOLS.keys()) == expected

    def test_no_allow_or_unbox_tools(self):
        for name in TOOLS.keys():
            assert "allow" not in name.lower()
            assert "unbox" not in name.lower()


class TestConnectExport:
    def test_connect_export_discovers_faraday_box(self, isolated_home, tmp_path):
        from faraday_ops import connect_export

        # Write a minimal mcp_servers.yaml with faraday_box.
        config_file = tmp_path / "mcp_servers.yaml"
        config_file.write_text(
            """
version: "1.0"
servers:
  faraday_box:
    command: ["{python}", "mcp_servers/faraday_box.py"]
    cwd: "."
    prefix: "faraday_box."
    enabled: true
    share: true
    agents: ["dispatcher", "builder", "architect"]
    read_only:
      - box_status
      - box_check
      - box_review
      - box_result
      - box_receipt
    timeout_s: 10
    tool_timeout_s: 180
""",
            encoding="utf-8",
        )
        servers = connect_export.shareable(registry_path=config_file)
        ids = [s.id for s in servers]
        assert "faraday_box" in ids, f"faraday_box not found in {ids}"


class TestSelfTest:
    def test_self_test_exits_zero(self, tmp_path):
        """Run the server's --self-test and verify it exits 0 with no canary leak."""
        repo_root = Path(__file__).resolve().parent.parent.parent
        server_script = repo_root / "mcp_servers" / "faraday_box.py"
        python = sys.executable
        result = subprocess.run(
            [python, str(server_script), "--self-test"],
            capture_output=True,
            text=True,
            timeout=10,
            cwd=str(repo_root),
        )
        assert result.returncode == 0, f"self-test failed: {result.stderr}"
        output = result.stdout.strip()
        # Should be valid JSON with ok: true.
        data = json.loads(output)
        assert data["ok"] is True
        # Assert no canary strings in output.
        canary = "x" * 32
        assert canary not in output