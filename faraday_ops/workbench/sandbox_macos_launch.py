"""Localhost forwarder that gives a Seatbelt-sandboxed macOS command a single
egress path: a TCP listener on 127.0.0.1 that authenticates with a random token
and relays bytes to the real egress proxy's Unix socket.

Runs as a small launcher (stdlib only, no -S-hostile deps) so the sandboxed
child sees HTTP(S)_PROXY pointing at 127.0.0.1:<port> with the token. The
Seatbelt profile only allows network-outbound to that localhost port.
"""

from __future__ import annotations

import argparse
import base64
import os
import secrets
import socket
import subprocess
import sys
import threading


def _recv_until(sock: socket.socket, marker: bytes, limit: int = 65536) -> bytes:
    data = b""
    while marker not in data:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
        if len(data) > limit:
            break
    return data


def _parse_head(head: bytes) -> tuple[str, dict[str, str], bytes]:
    """Return (request_line, headers_lower_map, raw_head)."""
    text = head.decode("iso-8859-1", errors="replace")
    lines = text.split("\r\n")
    request_line = lines[0] if lines else ""
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if not line or ":" not in line:
            continue
        name, value = line.split(":", 1)
        headers[name.strip().lower()] = value.strip()
    return request_line, headers, head


def _strip_proxy_auth(head: bytes) -> bytes:
    lines = head.split(b"\r\n")
    kept = [lines[0]]
    for line in lines[1:]:
        if line.lower().startswith(b"proxy-authorization:"):
            continue
        if line == b"":
            continue
        kept.append(line)
    return b"\r\n".join(kept) + b"\r\n\r\n"


def _expected_auth(token: str) -> str:
    raw = f"faraday:{token}".encode("utf-8")
    return "Basic " + base64.b64encode(raw).decode("ascii")


def _relay(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def _handle_connection(client: socket.socket, proxy_sock: str, token: str) -> None:
    with client:
        head = _recv_until(client, b"\r\n\r\n")
        if b"\r\n\r\n" not in head:
            return
        header_part, rest = head.split(b"\r\n\r\n", 1)
        _, headers, _ = _parse_head(header_part + b"\r\n\r\n")
        auth = headers.get("proxy-authorization", "")
        if auth != _expected_auth(token):
            resp = (
                b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                b"Content-Length: 0\r\n"
                b"Proxy-Authenticate: Basic realm=\"faraday\"\r\n"
                b"Connection: close\r\n\r\n"
            )
            try:
                client.sendall(resp)
            except OSError:
                pass
            return
        # connect to real egress proxy
        try:
            upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            upstream.connect(proxy_sock)
        except OSError:
            try:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
            return
        with upstream:
            cleaned = _strip_proxy_auth(header_part + b"\r\n\r\n")
            # preserve any bytes read past the head (body start)
            upstream.sendall(cleaned + rest)
            t = threading.Thread(target=_relay, args=(upstream, client), daemon=True)
            t.start()
            _relay(client, upstream)
            t.join(timeout=5)


def start_forwarder(
    proxy_sock: str, *, token: str | None = None, host: str = "127.0.0.1"
) -> tuple[socket.socket, int, str]:
    """Start the TCP forwarder. Returns (listener, port, token).

    Callable without sandbox-exec (used by tests on Linux).
    """
    real_token = token or secrets.token_urlsafe(24)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind((host, 0))
    listener.listen(128)
    port = listener.getsockname()[1]

    def accept_loop() -> None:
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                break
            t = threading.Thread(
                target=_handle_connection, args=(conn, proxy_sock, real_token), daemon=True
            )
            t.start()

    t = threading.Thread(target=accept_loop, daemon=True)
    t.start()
    return listener, port, real_token


def _substitute_port(argv: list[str], port: int) -> list[str]:
    out: list[str] = []
    for arg in argv:
        out.append(arg.replace("__FARADAY_PROXY_PORT__", str(port)))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sandbox_macos_launch")
    parser.add_argument("--proxy", required=True, help="Path to egress proxy unix socket")
    parser.add_argument("--tmpdir", default=None, help="TMPDIR for the child")
    parser.add_argument("--chdir", default=None, help="Folder the child starts in")
    parser.add_argument("cmd", nargs=argparse.REMAINDER, help="Command to run after --")
    ns = parser.parse_args(argv)

    cmd = list(ns.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print("sandbox_macos_launch: no command given", file=sys.stderr)
        return 2

    token = secrets.token_urlsafe(24)
    listener, port, real_token = start_forwarder(ns.proxy, token=token)
    try:
        cmd = _substitute_port(cmd, port)
        env = os.environ.copy()
        proxy_url = f"http://faraday:{real_token}@127.0.0.1:{port}"
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
            env[name] = proxy_url
        env["NODE_USE_ENV_PROXY"] = "1"
        env["NO_PROXY"] = env["no_proxy"] = "localhost,127.0.0.1"
        if ns.tmpdir:
            env["TMPDIR"] = ns.tmpdir
            if env.get("HOME") == "/tmp":  # no private /tmp on macOS
                env["HOME"] = ns.tmpdir
        proc = subprocess.Popen(cmd, env=env, cwd=ns.chdir)
        try:
            return proc.wait()
        except KeyboardInterrupt:
            proc.terminate()
            return proc.wait()
    finally:
        try:
            listener.close()
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
