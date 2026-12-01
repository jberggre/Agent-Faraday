from __future__ import annotations

import hashlib
import shutil
import socket
import ssl
import subprocess
import threading

import pytest

from faraday_ops.accounts import oauth
from faraday_ops.accounts.imap import read_mail


def _server(cert, key):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    listener.listen(1)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    commands: list[bytes] = []
    ready = threading.Event()

    def serve():
        conn, _ = listener.accept()
        with conn:
            conn.sendall(b"* OK local test server\r\n")
            command = conn.recv(1024)
            commands.append(command)
            conn.sendall(b"A0001 OK begin TLS\r\n")
            try:
                with context.wrap_socket(conn, server_side=True) as secure:
                    ready.set()
                    while True:
                        command = secure.recv(4096)
                        if not command:
                            break
                        commands.append(command)
                        if b" LOGIN " in command:
                            secure.sendall(b"A0002 OK logged in\r\n")
                        elif b" EXAMINE " in command:
                            secure.sendall(b"* 1 EXISTS\r\nA0003 OK examined\r\n")
                        elif b"UID SEARCH" in command:
                            secure.sendall(b"* SEARCH 1\r\nA0004 OK searched\r\n")
                        elif b"UID FETCH" in command:
                            header = (
                                b"From: =?utf-8?q?Bank_=3Cboss=40example=2Ecom=3E?= <owner@example.com>\r\n"
                                b"Subject: A subject\r\n"
                                b"Date: Mon, 30 Nov 2026 12:00:00 +0000\r\n\r\n"
                            )
                            secure.sendall(
                                b"* 1 FETCH (BODY[HEADER.FIELDS (FROM SUBJECT DATE)] {"
                                + str(len(header)).encode()
                                + b"}\r\n"
                                + header
                                + b")\r\nA0005 OK fetched\r\n"
                            )
                            break
            except (OSError, ssl.SSLError):
                pass
        listener.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return thread, commands, ready, port


def test_bridge_uses_starttls_and_peek_only(tmp_path, monkeypatch):
    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("openssl is unavailable")
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    subprocess.run(
        [
            openssl,
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-subj",
            "/CN=127.0.0.1",
            "-days",
            "1",
        ],
        check=True,
        capture_output=True,
    )
    fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
    thread, commands, ready, port = _server(cert, key)
    items = read_mail(
        "127.0.0.1",
        port,
        "owner@example.com",
        "sec" + "ret",
        allow_local=True,
        fingerprint=fingerprint,
    )
    thread.join(timeout=3)
    assert ready.is_set()
    assert items == [{
        "from_name": "Bank <boss@example.com>",
        "from_address": "owner@example.com",
        "subject": "A subject",
        "date": "Mon, 30 Nov 2026 12:00:00 +0000",
    }]
    sent = b"".join(commands).upper()
    assert b"STARTTLS" in sent
    assert b"EXAMINE INBOX" in sent
    assert b"SELECT INBOX" not in sent
    assert b"BODY.PEEK" in sent
    assert b"STORE " not in sent

    untrusted_thread, untrusted_commands, _ready, untrusted_port = _server(cert, key)
    with pytest.raises(oauth.NetworkError, match="TLS"):
        read_mail(
            "127.0.0.1",
            untrusted_port,
            "owner@example.com",
            "sec" + "ret",
            allow_local=True,
        )
    untrusted_thread.join(timeout=3)
    assert b"LOGIN" not in b"".join(untrusted_commands).upper()

    pinned_thread, pinned_commands, _ready, pinned_port = _server(cert, key)
    with pytest.raises(oauth.NetworkError, match="fingerprint"):
        read_mail(
            "127.0.0.1",
            pinned_port,
            "owner@example.com",
            "sec" + "ret",
            allow_local=True,
            fingerprint="0" * 64,
        )
    pinned_thread.join(timeout=3)
    assert b"LOGIN" not in b"".join(pinned_commands).upper()
