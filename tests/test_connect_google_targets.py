"""Gemini CLI, Qwen Code and Antigravity get the same connectors.

Shapes measured 2026-11-30 with each tool's own `mcp add` in a scratch HOME
(gemini 0.70.0, qwen 0.28.0, agy 1.5.20). Antigravity's remote key comes from
its documentation and was not run.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from faraday_ops import connect_export as ce

STDIO = ce.ShareServer("notes", ("/bin/echo", "hi"), None, ("TV",), None)
HTTP = ce.ShareServer("web", None, "http://127.0.0.1:9/mcp", (), "TOK")


@pytest.mark.parametrize(
    ("name", "where"),
    [
        ("gemini", ".gemini/settings.json"),
        ("qwen", ".qwen/settings.json"),
        ("antigravity", ".gemini/config/mcp_config.json"),
    ],
)
def test_each_tool_writes_to_its_own_file(tmp_path: Path, name: str, where: str) -> None:
    assert ce.TARGETS[name].path(tmp_path, tmp_path) == tmp_path / where


@pytest.mark.parametrize("name", ["gemini", "qwen", "antigravity"])
def test_a_local_server_names_its_variables_and_never_their_values(name: str, monkeypatch) -> None:
    monkeypatch.setenv("TV", "the-secret-value")
    text = ce.TARGETS[name].render("", [STDIO])
    entry = json.loads(text)["mcpServers"]["faraday-notes"]
    assert entry["command"] == "/bin/echo"
    assert entry["args"] == ["hi"]
    assert entry["env"] == {"TV": "${TV}"}
    assert "the-secret-value" not in text


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("gemini", {"url": HTTP.url, "type": "http"}),
        ("qwen", {"httpUrl": HTTP.url}),
        ("antigravity", {"serverUrl": HTTP.url}),
    ],
)
def test_a_remote_server_uses_each_tools_own_key(name: str, expected: dict) -> None:
    entry = json.loads(ce.TARGETS[name].render("", [HTTP]))["mcpServers"]["faraday-web"]
    assert entry.pop("headers") == {"Authorization": "Bearer ${TOK}"}
    assert entry == expected


@pytest.mark.parametrize("name", ["gemini", "qwen", "antigravity"])
def test_the_owners_other_settings_are_kept(name: str) -> None:
    mine = json.dumps({"theme": "dark", "mcpServers": {"mine": {"command": "x"}}})
    data = json.loads(ce.TARGETS[name].render(mine, [STDIO]))
    assert data["theme"] == "dark"
    assert data["mcpServers"]["mine"] == {"command": "x"}


@pytest.mark.parametrize("name", ["gemini", "qwen", "antigravity"])
def test_a_tool_the_owner_never_connected_is_not_drift(tmp_path: Path, name: str) -> None:
    target = ce.TARGETS[name]
    path = target.path(tmp_path, tmp_path)
    assert ce.in_use(target, path) is False
    path.parent.mkdir(parents=True)
    path.write_text('{"theme": "dark"}')
    assert ce.in_use(target, path) is False
    ce.apply(target, path, [STDIO])
    assert ce.in_use(target, path) is True


def test_the_first_three_tools_are_always_checked(tmp_path: Path) -> None:
    for name in ("claude", "copilot", "opencode"):
        assert ce.in_use(ce.TARGETS[name], tmp_path / "missing.json") is True


def test_an_unreadable_config_is_reported_not_skipped(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("{broken")
    assert ce.in_use(ce.TARGETS["gemini"], path) is True
