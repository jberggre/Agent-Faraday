from __future__ import annotations

import base64
import contextlib
import http.server
import json
import threading
from types import SimpleNamespace

from faraday_ops.outbox import Draft, Outbox
from faraday_ops.outbox_google import GoogleTransport


@contextlib.contextmanager
def gmail_fake(monkeypatch, payload):
    seen = []

    class FakeHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, _format, *args):
            return

        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeHandler)
    monkeypatch.setattr(
        "faraday_ops.outbox_google.GMAIL_API",
        f"http://127.0.0.1:{server.server_port}/gmail/v1/users/me/messages",
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def draft() -> Draft:
    return Draft(
        id="d-1",
        account="acct",
        from_address="owner@example.com",
        to=("person@example.com",),
        cc=("copy@example.com",),
        bcc=("hidden@example.com",),
        subject="Hello",
        body="Mail body",
        in_reply_to="",
        references="",
        source="owner",
        run_id="",
        private=False,
        state="sending",
        created_at="",
        updated_at="",
        sent_at="",
        detail="",
    )


def stored_draft(outbox: Outbox) -> Draft:
    value = draft()
    return outbox.create(
        account=value.account,
        from_address=value.from_address,
        to=value.to,
        cc=value.cc,
        bcc=value.bcc,
        subject=value.subject,
        body=value.body,
        in_reply_to=value.in_reply_to,
        references=value.references,
    )


class FakeSession:
    def __init__(self, *, elicitation_callback):
        self.elicitation_callback = elicitation_callback
        self.calls = []

    async def list_tools(self):
        # MCP tools/list returns available tools with their documented "inputSchema".
        return SimpleNamespace(
            tools=[
                SimpleNamespace(
                    name="send_message",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "to": {"type": "string"},
                            "cc": {"type": "string"},
                            "bcc": {"type": "string"},
                            "subject": {"type": "string"},
                            "body": {"type": "string"},
                        },
                    },
                )
            ]
        )

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        # MCP documents the elicitation actions "accept" and "decline".
        response = await self.elicitation_callback(
            None,
            SimpleNamespace(
                message="Confirm exact message",
                requestedSchema={
                    "type": "object",
                    "properties": {
                        "to": {"type": "string"},
                        "cc": {"type": "string"},
                        "bcc": {"type": "string"},
                        "subject": {"type": "string"},
                        "body": {"type": "string"},
                    },
                },
            ),
        )
        # MCP tool results expose the documented "isError" flag.
        return SimpleNamespace(isError=False, structuredContent={"elicitation": response}, content=[])


class FakeSessionContext:
    def __init__(self, token, *, elicitation_callback):
        self.token = token
        self.session = FakeSession(elicitation_callback=elicitation_callback)

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *_args):
        return False


def test_google_send_lists_tools_then_accepts_exact_one_elicitation(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    contexts = []
    outbox = Outbox(tmp_path / "outbox.db")
    pending = stored_draft(outbox)

    def session_factory(token, *, elicitation_callback):
        context = FakeSessionContext(token, elicitation_callback=elicitation_callback)
        contexts.append(context)
        return context

    transport = GoogleTransport(
        "acct",
        {
            "send": {
                "token": {
                    "access_token": "google-" + "token",
                    "scope": "https://www.googleapis.com/auth/gmail.compose",
                }
            }
        },
        session_factory=session_factory,
        outbox=outbox,
    )

    result = outbox.send(pending.id, outbox.digest(pending), transport)

    assert result.state == "sent"
    assert contexts[0].token == "google-" + "token"
    assert contexts[0].session.calls[0][0] == "send_message"
    assert contexts[0].session.calls[0][1] == {
        "to": "person@example.com",
        "cc": "copy@example.com",
        "bcc": "hidden@example.com",
        "subject": "Hello",
        "body": "Mail body",
    }


def test_google_refuses_tool_with_unrecognized_input_schema(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    class BadSchemaSession(FakeSession):
        async def list_tools(self):
            return SimpleNamespace(
                tools=[
                    SimpleNamespace(
                        name="send_message",
                        inputSchema={"type": "object", "properties": {"recipient": {"type": "string"}}},
                    )
                ]
            )

    contexts = []
    outbox = Outbox(tmp_path / "outbox.db")
    pending = stored_draft(outbox)

    def session_factory(token, *, elicitation_callback):
        context = FakeSessionContext(token, elicitation_callback=elicitation_callback)
        context.session = BadSchemaSession(elicitation_callback=elicitation_callback)
        contexts.append(context)
        return context

    transport = GoogleTransport(
        "acct",
        {
            "send": {
                "token": {
                    "access_token": "google-" + "token",
                    "scope": "https://www.googleapis.com/auth/gmail.compose",
                }
            }
        },
        session_factory=session_factory,
        outbox=outbox,
    )

    result = outbox.send(pending.id, outbox.digest(pending), transport)

    assert result.state == "failed"
    assert contexts[0].session.calls == []


def test_declined_google_elicitation_is_a_certain_failure(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path))
    class DecliningSession(FakeSession):
        async def call_tool(self, name, arguments):
            self.calls.append((name, arguments))
            return await self.elicitation_callback(
                None,
                SimpleNamespace(
                    message="Confirm a different subject",
                    requestedSchema={
                        "type": "object",
                        "properties": {
                            "subject": {"type": "string", "default": "Other"}
                        },
                    },
                ),
            )

    contexts = []
    outbox = Outbox(tmp_path / "outbox.db")
    pending = stored_draft(outbox)

    def session_factory(token, *, elicitation_callback):
        context = FakeSessionContext(token, elicitation_callback=elicitation_callback)
        context.session = DecliningSession(elicitation_callback=elicitation_callback)
        contexts.append(context)
        return context

    transport = GoogleTransport(
        "acct",
        {
            "send": {
                "token": {
                    "access_token": "google-" + "token",
                    "scope": "https://www.googleapis.com/auth/gmail.compose",
                }
            }
        },
        session_factory=session_factory,
        outbox=outbox,
    )

    result = outbox.send(pending.id, outbox.digest(pending), transport)

    assert result.state == "failed"


def test_google_send_refuses_an_unclaimed_draft() -> None:
    transport = GoogleTransport(
        "acct",
        {
            "send": {
                "token": {
                    "access_token": "google-" + "token",
                    "scope": "https://www.googleapis.com/auth/gmail.compose",
                }
            }
        },
        session_factory=lambda *_args, **_kwargs: None,
    )

    result = transport.send(draft())

    assert result.ok is False
    assert result.certain is True


def test_google_read_one_returns_bounded_plain_text_without_fetching_html(monkeypatch) -> None:
    # Gmail documents: "format=full returns the full message resource."
    body = base64.urlsafe_b64encode(("<p>" + "x" * 20_100 + "</p>").encode()).decode().rstrip("=")
    payload = {
        "payload": {
            "headers": [
                {"name": "From", "value": "owner@example.com"},
                {"name": "To", "value": "person@example.com"},
                {"name": "Cc", "value": "copy@example.com"},
                {"name": "Subject", "value": "Hello"},
                {"name": "Date", "value": "Mon, 30 Nov 2026 10:00:00 -0700"},
                {"name": "Message-ID", "value": "<mail@example.com>"},
                {"name": "References", "value": "<prior@example.com>"},
            ],
            "mimeType": "text/html",
            "body": {"data": body},
        }
    }

    transport = GoogleTransport(
        "acct",
        {
            "read_one": {
                "client": {"client_id": "id-" + "value", "client_secret": "secret-" + "value"},
                "token": {
                    "access_token": "read-" + "token",
                    "scope": "https://www.googleapis.com/auth/gmail.readonly",
                },
            }
        },
    )

    with gmail_fake(monkeypatch, payload) as calls:
        result = transport.read_one("message-1")

    assert result["From"] == "owner@example.com"
    assert result["Message-ID"] == "<mail@example.com>"
    assert len(result["body"]) == 20_000
    assert calls == [
        ("/gmail/v1/users/me/messages/message-1?format=full", "Bearer read-" + "token")
    ]
