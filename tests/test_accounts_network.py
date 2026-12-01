from __future__ import annotations

import ipaddress
import shutil
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from faraday_ops.accounts import oauth


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.4",
        "169.254.1.1",
        "224.0.0.1",
        "0.0.0.0",
        "::1",
        "fc00::1",
        "fe80::1",
        "::ffff:192.168.1.2",
    ],
)
def test_owner_hosts_reject_nonpublic_addresses(address, monkeypatch):
    resolved = (ipaddress.ip_address(address),)
    monkeypatch.setattr(oauth, "_resolve", lambda _host, _port: resolved)
    with pytest.raises(oauth.NetworkError):
        oauth.resolve_public_host("calendar.invalid", 443)


def test_owner_hosts_may_use_local_only_when_explicit(monkeypatch):
    address = ipaddress.ip_address("127.0.0.1")
    monkeypatch.setattr(oauth, "_resolve", lambda _host, _port: (address,))
    assert oauth.resolve_public_host("localhost", 443, allow_local=True) == (address,)


def test_local_https_uses_verified_name_and_ignores_proxy_environment(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("openssl is unavailable")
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
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost,IP:127.0.0.1",
            "-days",
            "1",
        ],
        check=True,
        capture_output=True,
    )
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            calls.append((self.command, self.path))
            payload = b"BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n"
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    class QuietServer(ThreadingHTTPServer):
        def handle_error(self, request, client_address) -> None:
            return

    server = QuietServer(("127.0.0.1", 0), Handler)
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(cert, key)
    server.socket = server_context.wrap_socket(server.socket, server_side=True)
    client_context = ssl.create_default_context(cafile=str(cert))
    monkeypatch.setattr(oauth.ssl, "create_default_context", lambda: client_context)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    path = "/private-" + "feed"
    try:
        status, _, body = oauth.request(
            f"https://localhost:{server.server_port}{path}",
            allow_local=True,
        )
        monkeypatch.setattr(
            oauth,
            "_resolve",
            lambda _host, _port: (ipaddress.ip_address("127.0.0.1"),),
        )
        with pytest.raises(oauth.NetworkError):
            oauth.request(
                f"https://wrong.invalid:{server.server_port}{path}",
                allow_local=True,
            )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    assert status == 200
    assert body.startswith(b"BEGIN:VCALENDAR")
    assert calls == [("GET", path)]


def test_owner_service_methods_do_not_allow_post():
    with pytest.raises(oauth.NetworkError, match="method"):
        oauth.request("https://calendar.example.com/", method="POST")


@pytest.mark.parametrize("value", ["host\r\nx", "user\nx", "pass\rx", "user\x85x"])
def test_imap_credentials_reject_control_characters(value):
    from faraday_ops.accounts.imap import validate_credential

    with pytest.raises(ValueError):
        validate_credential(value)
