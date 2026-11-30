"""Opt-in: a delegated helper's worktree gets the shared MCP servers, nothing else does."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from faraday_ops import config as config_mod
from faraday_ops import offload
from test_offload import make_cfg

PY = sys.executable
REGISTRY = (
    'version: "1"\nservers:\n  demo:\n    command: ["/bin/demo"]\n    share: true\n'
)


@pytest.fixture
def world(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "config").mkdir(parents=True)
    (repo / "config" / "mcp_servers.yaml").write_text(REGISTRY, encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "fhome"))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(config_mod, "REPO_ROOT", repo)
    return repo, home, work


def _cfg(tmp_path: Path, name: str, share: bool | None) -> dict:
    provider = {
        "name": name,
        "mode": "batch",
        "command": [PY, "-c", "import sys; print(sys.argv[1])", "{prompt}"],
        "timeout_s": 10,
    }
    extra = {} if share is None else {"share_connectors": share}
    return make_cfg(tmp_path, providers=[provider], **extra)


def _go(cfg: dict, name: str, work: Path, tmp_path: Path, **kw) -> dict:
    return offload.run(cfg, name, "hi", cwd=str(work), log_dir=tmp_path / "logs", **kw)


def _snapshot(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*")}


def test_helper_worktree_gets_the_projection_when_enabled(tmp_path, world):
    _, _, work = world
    claude = _go(_cfg(tmp_path, "claude", True), "claude", work, tmp_path)
    assert claude["ok"], claude["reason"]
    data = json.loads((work / ".mcp.json").read_text())
    assert "faraday-demo" in data["mcpServers"]

    zen = _go(_cfg(tmp_path, "opencode-zen", True), "opencode-zen", work, tmp_path)
    assert zen["ok"], zen["reason"]
    assert "faraday-demo" in json.loads((work / "opencode.json").read_text())["mcp"]


def test_nothing_is_written_when_disabled(tmp_path, world):
    _, _, work = world
    for share in (None, False):
        result = _go(_cfg(tmp_path, "claude", share), "claude", work, tmp_path)
        assert result["ok"], result["reason"]
    dry = _go(_cfg(tmp_path, "claude", True), "claude", work, tmp_path, dry_run=True)
    assert dry["ok"]
    assert not (work / ".mcp.json").exists()
    assert not (work / "opencode.json").exists()


def test_the_owners_repo_and_home_are_untouched(tmp_path, world):
    repo, home, work = world
    before = (_snapshot(repo), _snapshot(home))
    result = _go(_cfg(tmp_path, "opencode", True), "opencode", work, tmp_path)
    assert result["ok"], result["reason"]
    assert (work / "opencode.json").exists()
    assert (_snapshot(repo), _snapshot(home)) == before


def test_a_broken_registry_does_not_break_the_run(tmp_path, world):
    repo, _, work = world
    (repo / "config" / "mcp_servers.yaml").write_text("servers: [not, a, map\n")
    result = _go(_cfg(tmp_path, "claude", True), "claude", work, tmp_path)
    assert result["ok"], result["reason"]
    assert "connectors not shared" in result["connectors_note"]
