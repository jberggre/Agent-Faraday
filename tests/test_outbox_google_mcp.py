"""Sending through the real MCP library, to a small MCP server on this computer."""
from __future__ import annotations

import socket
import threading
import time

import pytest
import uvicorn

from faraday_ops import outbox_google
from faraday_ops.outbox import Outbox
from faraday_ops.outbox_google import GoogleTransport

SCOPE = "https://www.googleapis.com/auth/gmail.compose"


@pytest.fixture(scope="module")
def gmail():
    from mcp.server.mcpserver import MCPServer

    server = MCPServer("gmail")
    state = {"mode": "ok", "got": []}

    @server.tool()
    def send_message(to: str, cc: str, bcc: str, subject: str, body: str) -> str:
        state["got"].append((to, cc, bcc, subject, body))
        if state["mode"] == "error":
            raise RuntimeError("after taking it")
        if state["mode"] == "hang":
            state["runner"].should_exit = True
            time.sleep(3)
        return "sent"

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    def start():
        runner = uvicorn.Server(
            uvicorn.Config(server.streamable_http_app(), host="127.0.0.1", port=port, log_level="critical")
        )
        threading.Thread(target=runner.run, daemon=True).start()
        deadline = time.monotonic() + 10
        while not runner.started and time.monotonic() < deadline:
            time.sleep(0.02)
        return runner

    state["runner"] = start()
    state["url"] = f"http://127.0.0.1:{port}/mcp"
    yield state
    state["runner"].should_exit = True


def attempt(tmp_path, monkeypatch, gmail, mode, url=None):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    monkeypatch.setattr(outbox_google, "MCP_URL", url or gmail["url"])
    gmail["mode"], gmail["got"][:] = mode, []
    outbox = Outbox(tmp_path / "o.db")
    draft = outbox.create(
        account="g", from_address="me@example.com", to=("pat@example.com",), cc=(), bcc=("boss@example.com",),
        subject="Thursday", body="Yes.",
    )
    grant = {"send": {"token": {"access_token": "to" + "ken", "scope": SCOPE, "expires_at": time.time() + 900}}}
    return outbox.send(draft.id, outbox.digest(draft), GoogleTransport("g", grant, outbox=outbox))


def test_it_is_sent_once_and_whole(tmp_path, monkeypatch, gmail):
    sent = attempt(tmp_path, monkeypatch, gmail, "ok")
    assert sent.state == "sent", sent.detail
    assert gmail["got"] == [("pat@example.com", "", "boss@example.com", "Thursday", "Yes.")]


def test_an_error_after_the_call_is_never_called_certain(tmp_path, monkeypatch, gmail):
    assert attempt(tmp_path, monkeypatch, gmail, "error").state == "unknown"
    assert len(gmail["got"]) == 1


def test_a_server_that_is_not_there_is_certain(tmp_path, monkeypatch, gmail):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        nowhere = f"http://127.0.0.1:{probe.getsockname()[1]}/mcp"
    failed = attempt(tmp_path, monkeypatch, gmail, "ok", nowhere)
    assert failed.state == "failed" and "token" not in failed.detail


def test_a_lost_answer_is_unknown_however_the_library_reports_it(tmp_path, monkeypatch, gmail):
    """The library raises its failures in a group, not as the error itself."""
    real = GoogleTransport._session_context

    def breaking(token, *, elicitation_callback):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def opened():
            async with real(token, elicitation_callback=elicitation_callback) as session:
                yield session
            raise ExceptionGroup("closing", [OSError("line lost")])

        return opened()

    monkeypatch.setattr(GoogleTransport, "_session_context", staticmethod(breaking))
    assert attempt(tmp_path, monkeypatch, gmail, "ok").state == "unknown"
    assert len(gmail["got"]) == 1


def test_a_message_nobody_pressed_send_on_is_not_sent(tmp_path, monkeypatch, gmail):
    """Called directly, without the outbox having claimed it for this press."""
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    monkeypatch.setattr(outbox_google, "MCP_URL", gmail["url"])
    gmail["mode"], gmail["got"][:] = "ok", []
    outbox = Outbox(tmp_path / "o.db")
    draft = outbox.create(
        account="g", from_address="me@example.com", to=("pat@example.com",), cc=(), bcc=(), subject="s", body="b"
    )
    grant = {"send": {"token": {"access_token": "to" + "ken", "scope": SCOPE, "expires_at": time.time() + 900}}}
    assert not GoogleTransport("g", grant, outbox=outbox).send(draft).ok
    assert gmail["got"] == []
