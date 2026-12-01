"""A real TLS conversation with a small mail server on this computer."""
from __future__ import annotations

import shutil
import socket
import ssl
import subprocess
import threading
from email import message_from_bytes, policy
from pathlib import Path

import pytest

from faraday_ops.outbox import Outbox
from faraday_ops.outbox_smtp import SMTPTransport

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl is not installed")


@pytest.fixture(scope="module")
def certificate(tmp_path_factory):
    folder = tmp_path_factory.mktemp("cert")
    cert, key = folder / "c.pem", folder / "k.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert, "-days", "2",
         "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
        check=True, capture_output=True,
    )
    return cert, key


class Server:
    def __init__(self, certificate, *, refuse="", drop=False):
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(*certificate)
        self.refuse, self.drop = refuse, drop
        self.said: list[str] = []
        self.data = b""
        self.socket = socket.create_server(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        try:
            raw, _ = self.socket.accept()
            self.talk(self.context.wrap_socket(raw, server_side=True))
        except OSError:
            pass

    def talk(self, peer):
        stream = peer.makefile("rwb")

        def reply(text):
            stream.write(text.encode() + b"\r\n")
            stream.flush()

        reply("220 hello")
        while line := stream.readline():
            text = line.decode().strip()
            self.said.append(text)
            verb = text.split(" ")[0].upper()
            if verb == "EHLO":
                stream.write(b"250-hello\r\n")
                reply("250 AUTH PLAIN")
            elif verb == "AUTH":
                reply("235 ok")
            elif verb == "RCPT" and self.refuse and self.refuse in text:
                reply("550 no such person")
            elif verb == "DATA":
                reply("354 go")
                while (row := stream.readline()) not in (b".\r\n", b""):
                    self.data += row
                if self.drop:
                    peer.shutdown(socket.SHUT_RDWR)
                    peer.close()
                    return
                reply("250 taken")
            elif verb == "QUIT":
                reply("221 bye")
                return
            else:
                reply("250 ok")


def send(tmp_path, monkeypatch, certificate, trusted=True, **kwargs):
    server = Server(certificate, **kwargs)
    real = ssl.create_default_context
    if trusted:
        monkeypatch.setattr(ssl, "create_default_context", lambda: real(cafile=certificate[0]))
    config = {"host": "localhost", "port": 465, "from_address": "me@example.com", "username": "me"}
    transport = SMTPTransport("a", config, secret_path=tmp_path / "s.json", allow_local=True, timeout=5)
    transport.set_password("pass" + "word")
    monkeypatch.setattr(transport, "_resolve", lambda _h, _p: "127.0.0.1")
    connect = transport._connect
    monkeypatch.setattr(
        "faraday_ops.outbox_smtp.socket.create_connection",
        lambda where, timeout=None: _real_connect((where[0], server.port), timeout),
    )
    assert connect
    outbox = Outbox(tmp_path / "o.db")
    draft = outbox.create(
        account="a", from_address="me@example.com", to=("pat@ex\u00e4mple.com",), cc=(), bcc=("boss@example.com",),
        subject="Th\u00fcrsday", body="Works for me.\n.\nSee you",
    )
    return server, outbox.send(draft.id, outbox.digest(draft), transport)


_real_connect = socket.create_connection


def test_a_message_arrives_whole_and_bcc_is_hidden(tmp_path: Path, monkeypatch, certificate) -> None:
    server, sent = send(tmp_path, monkeypatch, certificate)
    assert sent.state == "sent", sent.detail
    assert [s[8:] for s in server.said if s.upper().startswith("RCPT TO:")] == [
        "<pat@" + "xn--exmple-cua.com>", "<boss@example.com>"
    ]
    message = message_from_bytes(server.data.replace(b"\r\n..", b"\r\n."), policy=policy.default)
    assert message["Subject"] == "Th\u00fcrsday" and message["To"] == "pat@" + "xn--exmple-cua.com"
    assert message.get_content().replace("\r\n", "\n").strip() == "Works for me.\n.\nSee you"
    assert b"boss@example.com" not in server.data and b"X-Mailer" not in server.data
    assert server.said[0] == "ehlo faraday.invalid"


def test_one_refused_person_means_nobody_gets_it(tmp_path: Path, monkeypatch, certificate) -> None:
    server, sent = send(tmp_path, monkeypatch, certificate, refuse="boss")
    assert sent.state == "failed" and server.data == b""


def test_a_line_lost_after_the_message_is_unknown(tmp_path: Path, monkeypatch, certificate) -> None:
    server, sent = send(tmp_path, monkeypatch, certificate, drop=True)
    assert server.data and sent.state == "unknown"


def test_a_server_nobody_vouches_for_gets_no_password(tmp_path: Path, monkeypatch, certificate) -> None:
    server, sent = send(tmp_path, monkeypatch, certificate, trusted=False)
    assert sent.state == "failed" and server.said == []
