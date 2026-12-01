from __future__ import annotations

import contextlib
import http.server
import json
import socket
import threading

from faraday_ops.outbox import Draft
from faraday_ops.outbox_microsoft import MicrosoftTransport


@contextlib.contextmanager
def graph_fake(monkeypatch, handler):
    seen = []

    class FakeHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, _format, *args):
            return

        def _dispatch(self):
            size = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(size) if size else b""
            seen.append((self.command, self.path, self.headers.get("Authorization"), body))
            result = handler(self.command, self.path, body)
            if result is None:
                self.close_connection = True
                self.connection.shutdown(socket.SHUT_RDWR)
                self.connection.close()
                return
            status, payload = result
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if payload:
                self.wfile.write(payload)

        do_GET = _dispatch
        do_POST = _dispatch

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeHandler)

    class LocalTls:
        # A local-only stand-in; no TLS library or external connection is involved in this fake.
        def wrap_socket(self, raw, *, server_hostname):
            assert server_hostname == "127.0.0.1"
            return raw

    monkeypatch.setattr("faraday_ops.outbox_microsoft.GRAPH_HOST", "127.0.0.1")
    monkeypatch.setattr("faraday_ops.outbox_microsoft.GRAPH_PORT", server.server_port)
    monkeypatch.setattr("faraday_ops.outbox_microsoft.ssl.create_default_context", LocalTls)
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
        state="draft",
        created_at="",
        updated_at="",
        sent_at="",
        detail="",
    )


def test_combined_microsoft_grants_create_then_send(monkeypatch) -> None:
    # Graph documents: "Create a draft message by posting to /me/messages."
    transport = MicrosoftTransport(
        "acct",
        {
            "save_draft": {
                "access_token": "draft-" + "token",
                "scope": "https://graph.microsoft.com/Mail.ReadWrite",
            },
            "send": {
                "access_token": "send-" + "token",
                "scope": "https://graph.microsoft.com/Mail.Send",
            },
        },
    )

    with graph_fake(
        monkeypatch,
        lambda _method, path, _body: (
            (201, b'{"id":"message-1"}') if path == "/v1.0/me/messages" else (202, b"")
        ),
    ) as calls:
        result = transport.send(draft())

    assert result.ok
    assert calls[0][:3] == ("POST", "/v1.0/me/messages", "Bearer draft-" + "token")
    assert calls[1][:3] == ("POST", "/v1.0/me/messages/message-1/send", "Bearer send-" + "token")
    payload = json.loads(calls[0][3])
    assert payload["body"] == {"contentType": "Text", "content": "Mail body"}
    assert payload["bccRecipients"] == [
        {"emailAddress": {"address": "hidden@example.com"}}
    ]
    assert "saveToSentItems" not in payload
    assert calls[1][3] == b""


def test_send_only_microsoft_grant_uses_sendmail_once(monkeypatch) -> None:
    # Graph documents: "A successful response is 202 Accepted."
    transport = MicrosoftTransport(
        "acct",
        {
            "send": {
                "access_token": "send-" + "token",
                "scope": "https://graph.microsoft.com/Mail.Send",
            }
        },
    )

    with graph_fake(
        monkeypatch,
        lambda _method, _path, _body: (202, b""),
    ) as calls:
        result = transport.send(draft())

    assert result.ok
    assert len(calls) == 1
    assert calls[0][1] == "/v1.0/me/sendMail"
    payload = json.loads(calls[0][3])
    assert payload["message"]["bccRecipients"][0]["emailAddress"]["address"] == "hidden@example.com"
    assert payload["saveToSentItems"] is True


def test_lost_microsoft_response_is_unknown_and_never_retried(monkeypatch) -> None:
    # Graph documents: "A successful response is 202 Accepted."; the fake drops that response.
    transport = MicrosoftTransport(
        "acct",
        {"send": {"access_token": "send-" + "token", "scope": "Mail.Send"}},
    )

    with graph_fake(monkeypatch, lambda _method, _path, _body: None) as calls:
        result = transport.send(draft())

    assert result.ok is False
    assert result.certain is False
    assert len(calls) == 1


def test_microsoft_read_one_extracts_html_as_bounded_text(monkeypatch) -> None:
    # Graph returns message headers and body in the message resource selected by GET /me/messages/{id}.
    def handle(method, path, _body):
        assert method == "GET"
        assert path.startswith("/v1.0/me/messages/message-1?")
        return 200, json.dumps({
            "from": {"emailAddress": {"address": "owner@example.com"}},
            "toRecipients": [{"emailAddress": {"address": "person@example.com"}}],
            "ccRecipients": [],
            "subject": "Hello",
            "receivedDateTime": "2026-11-30T10:00:00Z",
            "internetMessageId": "<mail@example.com>",
            "internetMessageHeaders": [{"name": "References", "value": "<prior@example.com>"}],
            "body": {"contentType": "html", "content": "<p>" + "x" * 20_100 + "</p>"},
        }).encode()

    transport = MicrosoftTransport(
        "acct",
        {
            "read_one": {
                "access_token": "read-" + "token",
                "scope": "https://graph.microsoft.com/Mail.Read",
            }
        },
    )

    with graph_fake(monkeypatch, handle) as calls:
        result = transport.read_one("message-1")

    assert result["From"] == "owner@example.com"
    assert result["References"] == "<prior@example.com>"
    assert len(result["body"]) == 20_000
    assert calls[0][2] == "Bearer read-" + "token"
