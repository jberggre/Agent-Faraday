from __future__ import annotations

import socket
import ssl
from email import message_from_bytes
from email.policy import default
from pathlib import Path

from faraday_ops.outbox import Draft
from faraday_ops.outbox_smtp import SMTPTransport


def make_draft():
    return Draft(
        id="d-1",
        account="acct",
        from_address="owner@example.com",
        to=("person@example.com",),
        cc=(),
        bcc=("hidden@example.com",),
        subject="Hello",
        body="Mail body",
        in_reply_to="<prior@example.com>",
        references="<prior@example.com>",
        source="owner",
        run_id="",
        private=False,
        state="draft",
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
        sent_at="",
        detail="",
    )


def test_smtp_requires_tls_before_login_and_bcc_is_envelope_only(monkeypatch, tmp_path: Path) -> None:
    seen = {}

    class FakeSMTP:
        tls = True

        def login(self, username, password):
            assert self.tls
            seen["login"] = (username, password)

        def mail(self, from_addr):
            seen["from"] = from_addr
            return 250, b"ok"

        def rcpt(self, recipient):
            seen.setdefault("recipients", []).append(recipient)
            return 250, b"ok"

        def data(self, content):
            seen["message"] = message_from_bytes(content, policy=default)
            return 250, b"accepted"

        def rset(self):
            pass

        def quit(self):
            pass

    monkeypatch.setattr("faraday_ops.outbox_smtp.socket.getaddrinfo",
                        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 25))])
    transport = SMTPTransport(
        "acct",
        {"host": "smtp.example.com", "port": 587, "username": "owner@example.com"},
        secret_path=tmp_path / "secret.json",
        allow_local=True,
    )
    transport._password = "pa" + "ss"
    def connect(host, port, address, context):
        seen["connection"] = (host, port, address)
        assert context.check_hostname
        assert context.verify_mode != 0
        return FakeSMTP()
    monkeypatch.setattr(transport, "_connect", connect)
    result = transport.send(make_draft())
    assert result.ok
    assert seen["login"] == ("owner@example.com", "pa" + "ss")
    assert seen["connection"] == ("smtp.example.com", 587, "127.0.0.1")
    assert seen["recipients"] == ["person@example.com", "hidden@example.com"]
    assert "Bcc" not in seen["message"]
    assert seen["message"]["Message-ID"]
    assert seen["message"]["Date"]
    assert "X-Mailer" not in seen["message"]


def test_smtp_refuses_local_resolution_by_default(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "faraday_ops.outbox_smtp.socket.getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 25))],
    )
    transport = SMTPTransport(
        "acct", {"host": "smtp.example.com", "port": 465},
        secret_path=tmp_path / "secret.json",
    )
    result = transport.send(make_draft())
    assert result.ok is False
    assert result.certain is True
    assert "public" in result.message


def test_any_refused_recipient_stops_before_message_data(monkeypatch, tmp_path: Path) -> None:
    class RefusingSMTP:
        def __init__(self):
            self.data_called = False
            self.reset = False

        def login(self, username, password):
            pass

        def mail(self, from_addr):
            return 250, b"ok"

        def rcpt(self, recipient):
            return (550, b"refused") if recipient == "hidden@example.com" else (250, b"ok")

        def data(self, content):
            self.data_called = True
            return 250, b"accepted"

        def rset(self):
            self.reset = True

        def quit(self):
            pass

    server = RefusingSMTP()
    monkeypatch.setattr(
        "faraday_ops.outbox_smtp.socket.getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 25))],
    )
    transport = SMTPTransport(
        "acct", {"host": "smtp.example.com", "port": 587},
        secret_path=tmp_path / "secret.json", allow_local=True,
    )
    transport._password = "pa" + "ss"
    monkeypatch.setattr(transport, "_connect", lambda *args: server)
    result = transport.send(make_draft())
    assert result.ok is False
    assert result.certain is True
    assert server.data_called is False
    assert server.reset is True


def test_starttls_is_completed_before_authentication(monkeypatch, tmp_path: Path) -> None:
    from faraday_ops import outbox_smtp

    events = []

    class FakeSMTP:
        def __init__(self, host, port, address, **kwargs):
            events.append(("connect", host, port, address, kwargs["local_hostname"]))

        def ehlo(self):
            events.append("ehlo")

        def starttls(self, context):
            assert context.check_hostname
            events.append("starttls")

    monkeypatch.setattr(outbox_smtp, "_PinnedSMTP", FakeSMTP)
    transport = SMTPTransport(
        "acct", {"host": "smtp.example.com", "port": 587},
        secret_path=tmp_path / "secret.json",
    )
    transport._connect("smtp.example.com", 587, "127.0.0.1", ssl.create_default_context())
    assert events == [
        ("connect", "smtp.example.com", 587, "127.0.0.1", outbox_smtp.LOCAL_HOSTNAME),
        "ehlo",
        "starttls",
        "ehlo",
    ]


def test_password_secret_file_is_private(tmp_path: Path) -> None:
    transport = SMTPTransport(
        "acct", {"host": "smtp.example.com", "port": 465},
        secret_path=tmp_path / "secret.json",
    )
    transport.set_password("pa" + "ss")
    assert (tmp_path / "secret.json").stat().st_mode & 0o777 == 0o600
