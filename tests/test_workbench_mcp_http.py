"""Remote MCP servers over streamable HTTP, next to the local stdio ones."""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from faraday_ops.workbench.mcp import McpError, McpManager

uvicorn_config_kwargs = {"log_level": "error", "lifespan": "on"}


class _Roster:
    def authorize(self, *args, **kwargs):
        return {"ok": True}


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def http_server():
    from mcp.server.mcpserver import MCPServer

    seen: dict[str, str] = {}
    server = MCPServer("remote-demo")

    @server.tool()
    def echo(text: str) -> str:
        """Echo the text back."""
        return f"echo: {text}"

    app = server.streamable_http_app()

    async def capture(scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope.get("headers") or [])
            seen["auth"] = headers.get(b"authorization", b"").decode()
        await app(scope, receive, send)

    port = _free_port()
    config = uvicorn.Config(capture, host="127.0.0.1", port=port, **uvicorn_config_kwargs)
    runner = uvicorn.Server(config)
    thread = threading.Thread(target=runner.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not runner.started and time.monotonic() < deadline:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp", seen
    runner.should_exit = True
    thread.join(timeout=5)


def _config(tmp_path: Path, url: str, **extra) -> Path:
    lines = ["version: '1.0'", "servers:", "  remote:", f"    url: {url!r}", "    agents: [builder]"]
    lines += [f"    {key}: {value!r}" for key, value in extra.items()]
    path = tmp_path / "mcp.yaml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_a_remote_server_lists_its_tools(tmp_path, http_server):
    url, _ = http_server
    manager = McpManager(config_path=_config(tmp_path, url), repo_root=tmp_path, roster=_Roster())
    try:
        listed = manager.list()
        assert listed["servers"][0]["url"] == url
        tools = manager.tools("remote")["tools"]
        assert [t["remote"] for t in tools] == ["echo"]
    finally:
        manager.close()


def test_a_bearer_token_comes_from_the_environment(tmp_path, http_server, monkeypatch):
    url, seen = http_server
    monkeypatch.setenv("REMOTE_MCP_TOKEN", "t0ken")
    manager = McpManager(
        config_path=_config(tmp_path, url, bearer_env="REMOTE_MCP_TOKEN"),
        repo_root=tmp_path,
        roster=_Roster(),
    )
    try:
        manager.tools("remote", refresh=True)
        assert seen["auth"] == "Bearer t0ken"
        assert "t0ken" not in str(manager.list())
    finally:
        manager.close()


def test_a_server_needs_a_command_or_an_http_url(tmp_path):
    path = tmp_path / "mcp.yaml"
    path.write_text("version: '1.0'\nservers:\n  bad:\n    url: 'ftp://x'\n", encoding="utf-8")
    manager = McpManager(config_path=path, repo_root=tmp_path, roster=_Roster())
    try:
        with pytest.raises(McpError):
            manager.list()
    finally:
        manager.close()
