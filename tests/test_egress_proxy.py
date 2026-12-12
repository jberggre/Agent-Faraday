"""Tests for faraday_ops.workbench.egress_proxy."""

from __future__ import annotations

import atexit
from collections.abc import Callable
from dataclasses import FrozenInstanceError
import errno
import os
from pathlib import Path
import socket
import struct
import threading
import time
from typing import Any

import pytest

from faraday_ops import sockpath
from faraday_ops.workbench import egress_proxy
from faraday_ops.workbench.egress_proxy import EgressProxy, Limits, _default_connect
from faraday_ops.workbench.egress_rules import EgressError, policy


def _close_quietly(sock: socket.socket | None) -> None:
    if sock is None:
        return
    try:
        sock.close()
    except OSError:
        return


def _fake_resolve(
    addrs: list[str] | None = None,
    *,
    error: OSError | None = None,
    scope_id: int = 0,
) -> tuple[Callable[..., list[tuple[int, int, int, str, tuple[object, ...]]]], list[tuple[str, int]]]:
    calls: list[tuple[str, int]] = []

    def _resolve(host: str, port: int) -> list[tuple[int, int, int, str, tuple[object, ...]]]:
        calls.append((host, port))
        if error is not None:
            raise error
        out: list[tuple[int, int, int, str, tuple[object, ...]]] = []
        for addr in addrs or ["93.184.216.34"]:
            if ":" in addr:
                out.append((socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (addr, port, 0, scope_id)))
            else:
                out.append((socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (addr, port)))
        return out

    return _resolve, calls


def _build_client_hello(
    sni: str | None,
    *,
    include_grease: bool = True,
    include_extensions: bool = True,
    include_ech: bool = False,
) -> bytes:
    extensions = b""
    if include_grease:
        extensions += struct.pack("!HHB", 0x0A0A, 1, 0x00)
    if sni is not None:
        raw_name = sni.encode("ascii")
        entry = struct.pack("!BH", 0, len(raw_name)) + raw_name
        sni_list = struct.pack("!H", len(entry)) + entry
        extensions += struct.pack("!HH", 0x0000, len(sni_list)) + sni_list
    if include_ech:
        ech_payload = b"\x00\x01\x00\x20" + b"\xab" * 16
        extensions += struct.pack("!HH", 0xFE0D, len(ech_payload)) + ech_payload

    ext_block = struct.pack("!H", len(extensions)) + extensions if include_extensions else b""
    body = (
        struct.pack("!H", 0x0303)
        + bytes(range(32))
        + struct.pack("!B", 32)
        + bytes(32)
        + struct.pack("!HHH", 4, 0x1301, 0xC02F)
        + struct.pack("!BB", 1, 0)
        + ext_block
    )
    hs = struct.pack("!B", 1) + struct.pack("!I", len(body))[1:] + body
    return struct.pack("!BHH", 22, 0x0301, len(hs)) + hs


class _LocalTCPServer:
    """In-process TCP listener on 127.0.0.1:0 for test upstream endpoints."""

    def __init__(self, handler: Callable[[socket.socket], None]) -> None:
        self._handler = handler
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(64)
        self._sock.settimeout(0.05)
        self.port = int(self._sock.getsockname()[1])
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._conns: list[socket.socket] = []
        self._lock = threading.Lock()
        self._accept_thread = threading.Thread(target=self._run, daemon=True)
        self.accepted_count = 0

    def __enter__(self) -> _LocalTCPServer:
        self._accept_thread.start()
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self._stop.set()
        _close_quietly(self._sock)
        with self._lock:
            conns = list(self._conns)
            threads = list(self._threads)
        for conn in conns:
            _close_quietly(conn)
        self._accept_thread.join(timeout=1.0)
        for t in threads:
            t.join(timeout=1.0)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            conn.settimeout(2.0)
            with self._lock:
                self.accepted_count += 1
                self._conns.append(conn)
            t = threading.Thread(target=self._run_conn, args=(conn,), daemon=True)
            with self._lock:
                self._threads.append(t)
            t.start()

    def _run_conn(self, conn: socket.socket) -> None:
        try:
            self._handler(conn)
        finally:
            _close_quietly(conn)


def _local_connect_factory(local_port: int) -> tuple[Callable[[str, int, float], socket.socket], list[tuple[str, int, float]]]:
    calls: list[tuple[str, int, float]] = []

    def _connect(address: str, port: int, timeout: float) -> socket.socket:
        calls.append((address, port, timeout))
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect(("127.0.0.1", local_port))
        except BaseException:
            _close_quietly(sock)
            raise
        return sock

    return _connect, calls


class _LogRecorder:
    def __init__(self) -> None:
        self.entries: list[dict[str, Any]] = []
        self._cond = threading.Condition()

    def __call__(self, entry: dict[str, Any]) -> None:
        with self._cond:
            self.entries.append(entry)
            self._cond.notify_all()

    def wait_for(self, count: int, timeout: float = 1.5) -> list[dict[str, Any]]:
        deadline = time.monotonic() + timeout
        with self._cond:
            while len(self.entries) < count:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(timeout=remaining)
            return list(self.entries)


def _connect_unix(sock_path: Path, timeout: float = 2.0) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    sock.connect(os.fsencode(sock_path))
    return sock


def _read_http_head_and_rest(sock: socket.socket) -> tuple[bytes, bytes]:
    buf = bytearray()
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf.extend(chunk)
    sep = buf.find(b"\r\n\r\n")
    if sep == -1:
        return bytes(buf), b""
    return bytes(buf[:sep]), bytes(buf[sep + 4 :])


def _read_http_error(sock: socket.socket) -> tuple[int, bytes, bytes]:
    head, rest = _read_http_head_and_rest(sock)
    status_line = head.split(b"\r\n", 1)[0]
    status = int(status_line.split(b" ")[1])
    buf = bytearray(rest)
    while True:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf.extend(chunk)
    return status, head, bytes(buf)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


def _recv_all(sock: socket.socket) -> bytes:
    buf = bytearray()
    while True:
        try:
            chunk = sock.recv(65536)
        except OSError:
            break
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


@pytest.fixture
def short_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("eg")


def test_limits_defaults_and_frozen() -> None:
    lim = Limits()
    assert lim.connect_s == 10.0
    assert lim.idle_s == 30.0
    assert lim.total_s == 600.0
    assert lim.bytes_each == 50 * 1024 * 1024
    assert lim.bytes_all == 200 * 1024 * 1024
    assert lim.tunnels == 16
    assert lim.head_bytes == 8192
    assert lim.head_s == 5.0
    with pytest.raises(FrozenInstanceError):
        lim.tunnels = 4  # type: ignore[misc]


def test_start_modes_and_filesystem_checks(
    short_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pol = policy(["a.com"])

    # Existing folder refused.
    existing = short_dir / "exists"
    existing.mkdir()
    with pytest.raises(EgressError):
        EgressProxy("r1", pol, existing).start()

    # Linked parent refused.
    real_parent = short_dir / "real"
    real_parent.mkdir()
    linked_parent = short_dir / "link"
    linked_parent.symlink_to(real_parent)
    with pytest.raises(EgressError):
        EgressProxy("r2", pol, linked_parent / "proxy").start()

    # Missing parent refused.
    with pytest.raises(EgressError):
        EgressProxy("r3", pol, short_dir / "missing" / "proxy").start()

    # Long socket path (> 100 bytes) is relocated to the short socket dir.
    monkeypatch.setenv("FARADAY_SOCKET_DIR", str(tmp_path / "sockets"))
    long_parent = tmp_path / ("x" * 95)
    long_parent.mkdir(parents=True, exist_ok=True)
    long_folder = long_parent / "proxy"
    long_proxy = EgressProxy("r4", pol, long_folder)
    long_sock = long_proxy.start()
    try:
        # Use platform-specific limit from sockpath module
        assert len(os.fsencode(str(long_sock))) <= sockpath._max_bytes()
        assert long_sock.exists()
        assert not long_folder.exists()
    finally:
        long_proxy.stop()

    # Valid start creates 0700 folder and 0600 socket, and registers no atexit.
    before_atexit = atexit._ncallbacks()
    folder = short_dir / "ok"
    proxy = EgressProxy("r5", pol, folder)
    sock_path = proxy.start()
    try:
        assert sock_path == folder / "proxy.sock"
        assert os.stat(folder).st_mode & 0o777 == 0o700
        assert os.stat(sock_path).st_mode & 0o777 == 0o600
        assert atexit._ncallbacks() == before_atexit
        with pytest.raises(EgressError):
            proxy.start()
    finally:
        proxy.stop()

    assert not sock_path.exists()
    assert not folder.exists()
    # Idempotent stop.
    proxy.stop()


def test_context_manager_and_stop_from_any_thread(short_dir: Path) -> None:
    pol = policy(["a.com:8443"])
    folder = short_dir / "ctx"
    with EgressProxy("r-ctx", pol, folder) as proxy:
        sock_path = folder / "proxy.sock"
        assert sock_path.exists()
        assert proxy.stats() == {"tunnels": 0, "refused": 0, "bytes_in": 0, "bytes_out": 0}
        t1 = threading.Thread(target=proxy.stop)
        t2 = threading.Thread(target=proxy.stop)
        t1.start()
        t2.start()
        t1.join(timeout=1.5)
        t2.join(timeout=1.5)
    assert not folder.exists()

    # Stopping an unstarted proxy is safe and idempotent.
    unstarted = EgressProxy("r-never", pol, short_dir / "never")
    unstarted.stop()
    unstarted.stop()


def test_allowed_tunnel_1mb_round_trip_both_ways(short_dir: Path) -> None:
    size = 1024 * 1024
    c2u_data = (bytes(range(256)) * (size // 256))
    u2c_data = (bytes(range(255, -1, -1)) * (size // 256))
    upstream_seen = bytearray()
    upstream_ok = threading.Event()

    def _handler(conn: socket.socket) -> None:
        writer = threading.Thread(target=lambda: (conn.sendall(u2c_data), conn.shutdown(socket.SHUT_WR)), daemon=True)
        writer.start()
        upstream_seen.extend(_recv_all(conn))
        writer.join(timeout=1.5)
        if bytes(upstream_seen) == c2u_data:
            upstream_ok.set()

    logs = _LogRecorder()
    resolve_fn, resolve_calls = _fake_resolve(["93.184.216.34"])
    with _LocalTCPServer(_handler) as srv:
        connect_fn, connect_calls = _local_connect_factory(srv.port)
        with EgressProxy(
            "r-1mb",
            policy(["a.com:8443"]),
            short_dir / "p",
            log=logs,
            resolve=resolve_fn,
            connect=connect_fn,
        ) as proxy:
            sock = _connect_unix(short_dir / "p" / "proxy.sock")
            try:
                sock.sendall(b"CONNECT a.com:8443 HTTP/1.1\r\nHost: a.com:8443\r\n\r\n")
                head, extra = _read_http_head_and_rest(sock)
                assert head.startswith(b"HTTP/1.1 200 ")

                writer = threading.Thread(
                    target=lambda: (sock.sendall(c2u_data), sock.shutdown(socket.SHUT_WR)),
                    daemon=True,
                )
                writer.start()
                got = extra + _recv_all(sock)
                writer.join(timeout=1.5)
                assert got == u2c_data
            finally:
                _close_quietly(sock)

            assert upstream_ok.wait(timeout=1.5)
            entries = logs.wait_for(1)
            assert len(entries) == 1
            assert entries[0]["decision"] == "allow"
            assert entries[0]["bytes_out"] == size
            assert entries[0]["bytes_in"] == size
            assert proxy.stats()["bytes_out"] == size
            assert proxy.stats()["bytes_in"] == size

    assert resolve_calls == [("a.com", 8443)]
    assert len(connect_calls) == 1
    assert connect_calls[0][0] == "93.184.216.34"


def test_half_close_honoured(short_dir: Path) -> None:
    def _handler(conn: socket.socket) -> None:
        req = _recv_all(conn)
        conn.sendall(b"reply:" + req)

    resolve_fn, _ = _fake_resolve(["93.184.216.34"])
    with _LocalTCPServer(_handler) as srv:
        connect_fn, _ = _local_connect_factory(srv.port)
        with EgressProxy(
            "r-hc",
            policy(["a.com:8443"]),
            short_dir / "p",
            resolve=resolve_fn,
            connect=connect_fn,
        ):
            sock = _connect_unix(short_dir / "p" / "proxy.sock")
            try:
                sock.sendall(b"CONNECT a.com:8443 HTTP/1.1\r\n\r\n")
                head, extra = _read_http_head_and_rest(sock)
                assert head.startswith(b"HTTP/1.1 200 ")
                sock.sendall(b"hello-half-close")
                sock.shutdown(socket.SHUT_WR)
                got = extra + _recv_all(sock)
                assert got == b"reply:hello-half-close"
            finally:
                _close_quietly(sock)


@pytest.mark.parametrize(
    ("rules", "target"),
    [
        (["a.com"], "b.com:443"),
        (["a.com"], "a.com:80"),
        (["a.com"], "127.0.0.1:443"),
        (["a.com"], "[::1]:443"),
        (["a.com"], "localhost:443"),
    ],
)
def test_denied_host_port_and_address_literal(short_dir: Path, rules: list[str], target: str) -> None:
    logs = _LogRecorder()
    resolve_fn, resolve_calls = _fake_resolve(["93.184.216.34"])
    connect_calls: list[tuple[str, int, float]] = []

    def _connect(addr: str, port: int, timeout: float) -> socket.socket:
        connect_calls.append((addr, port, timeout))
        raise AssertionError("connect must not be called for policy-refused targets")

    with EgressProxy(
        "r-deny",
        policy(rules),
        short_dir / "p",
        log=logs,
        resolve=resolve_fn,
        connect=_connect,
    ) as proxy:
        sock = _connect_unix(short_dir / "p" / "proxy.sock")
        try:
            sock.sendall(f"CONNECT {target} HTTP/1.1\r\n\r\n".encode("ascii"))
            status, _, body = _read_http_error(sock)
        finally:
            _close_quietly(sock)
        assert status == 403
        assert b"\n" not in body.rstrip(b"\n")
        assert proxy.stats()["refused"] == 1

    assert resolve_calls == []
    assert connect_calls == []
    entries = logs.wait_for(1)
    assert entries[0]["decision"] == "deny"


def test_403_body_caps_echo_at_100_chars_and_strips_controls(short_dir: Path) -> None:
    long_host = ".".join(["a" * 60] * 3) + ".com"  # a real name: one label may have 63 letters
    with EgressProxy("r-echo", policy(["example.com"]), short_dir / "p") as proxy:
        sock = _connect_unix(short_dir / "p" / "proxy.sock")
        try:
            sock.sendall(f"CONNECT {long_host}:443 HTTP/1.1\r\n\r\n".encode("ascii"))
            status, _, body = _read_http_error(sock)
        finally:
            _close_quietly(sock)
        assert status == 403
        text = body.decode("utf-8").rstrip("\n")
        assert "\n" not in text
        assert "\r" not in text
        assert len(text) <= 100
        assert "not on the list" in text
        assert proxy.stats()["refused"] == 1


@pytest.mark.parametrize(
    "resolved_addrs",
    [
        ["127.0.0.1"],
        ["10.0.0.1"],
        ["93.184.216.34", "169.254.169.254"],
    ],
)
def test_private_answer_and_one_private_among_public_refused(short_dir: Path, resolved_addrs: list[str]) -> None:
    resolve_fn, _ = _fake_resolve(resolved_addrs)
    connect_called = False

    def _connect(addr: str, port: int, timeout: float) -> socket.socket:
        nonlocal connect_called
        connect_called = True
        raise AssertionError("connect must not be called")

    with EgressProxy(
        "r-priv",
        policy(["a.com"]),
        short_dir / "p",
        resolve=resolve_fn,
        connect=_connect,
    ) as proxy:
        sock = _connect_unix(short_dir / "p" / "proxy.sock")
        try:
            sock.sendall(b"CONNECT a.com:443 HTTP/1.1\r\n\r\n")
            status, _, _ = _read_http_error(sock)
        finally:
            _close_quietly(sock)
        assert status == 403
        assert proxy.stats()["refused"] == 1
        assert proxy.stats()["tunnels"] == 0
    assert not connect_called


def test_tries_resolved_addresses_in_order_and_502_when_unreachable(short_dir: Path) -> None:
    seen_upstream = bytearray()
    with _LocalTCPServer(lambda c: seen_upstream.extend(_recv_all(c))) as srv:
        resolve_fn, _ = _fake_resolve(["93.184.216.1", "93.184.216.2"])
        attempts: list[str] = []

        def _connect(addr: str, port: int, timeout: float) -> socket.socket:
            attempts.append(addr)
            if addr == "93.184.216.1":
                raise OSError("first unreachable")
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(timeout)
            s.connect(("127.0.0.1", srv.port))
            return s

        with EgressProxy(
            "r-order",
            policy(["a.com:8443"]),
            short_dir / "p1",
            resolve=resolve_fn,
            connect=_connect,
        ):
            sock = _connect_unix(short_dir / "p1" / "proxy.sock")
            try:
                sock.sendall(b"CONNECT a.com:8443 HTTP/1.1\r\n\r\n")
                head, _ = _read_http_head_and_rest(sock)
                assert head.startswith(b"HTTP/1.1 200 ")
                sock.sendall(b"ok")
            finally:
                _close_quietly(sock)
        assert attempts == ["93.184.216.1", "93.184.216.2"]

    # All unreachable -> 502; DNS failure -> 502.
    def _fail_connect(addr: str, port: int, timeout: float) -> socket.socket:
        raise OSError("connection refused")

    with EgressProxy(
        "r-502",
        policy(["a.com:8443", "nodns.com:8443"]),
        short_dir / "p2",
        resolve=_fake_resolve(["93.184.216.1"])[0],
        connect=_fail_connect,
    ) as proxy:
        sock = _connect_unix(short_dir / "p2" / "proxy.sock")
        try:
            sock.sendall(b"CONNECT a.com:8443 HTTP/1.1\r\n\r\n")
            status, _, _ = _read_http_error(sock)
        finally:
            _close_quietly(sock)
        assert status == 502
        assert proxy.stats()["refused"] == 1

    dns_err_resolve, _ = _fake_resolve(error=socket.gaierror("fail"))
    with EgressProxy(
        "r-dns",
        policy(["a.com:8443"]),
        short_dir / "p3",
        resolve=dns_err_resolve,
    ) as proxy:
        sock = _connect_unix(short_dir / "p3" / "proxy.sock")
        try:
            sock.sendall(b"CONNECT a.com:8443 HTTP/1.1\r\n\r\n")
            status, _, _ = _read_http_error(sock)
        finally:
            _close_quietly(sock)
        assert status == 502
        assert proxy.stats()["refused"] == 1


def test_default_connect_rechecks_getpeername(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeSock:
        def __init__(self, peer_ip: str, peer_port: int) -> None:
            self._peer = (peer_ip, peer_port)
            self.closed = False
            self.timeout: float | None = None
            self.connected_to: object = None

        def settimeout(self, t: float) -> None:
            self.timeout = t

        def connect(self, addr: object) -> None:
            self.connected_to = addr

        def getpeername(self) -> tuple[str, int]:
            return self._peer

        def close(self) -> None:
            self.closed = True

    mismatch_sock = _FakeSock("127.0.0.1", 443)
    monkeypatch.setattr(egress_proxy.socket, "socket", lambda *_a, **_k: mismatch_sock)
    with pytest.raises(OSError):
        _default_connect("93.184.216.34", 443, 1.0)
    assert mismatch_sock.closed

    ok_sock = _FakeSock("93.184.216.34", 443)
    monkeypatch.setattr(egress_proxy.socket, "socket", lambda *_a, **_k: ok_sock)
    res = _default_connect("93.184.216.34", 443, 1.0)
    assert res is ok_sock
    assert not ok_sock.closed


def test_sni_another_site_matching_none_ech_and_non_tls_on_443(short_dir: Path) -> None:
    upstream_received: list[bytes] = []
    rec_lock = threading.Lock()

    def _handler(conn: socket.socket) -> None:
        data = _recv_all(conn)
        with rec_lock:
            upstream_received.append(data)

    logs = _LogRecorder()
    resolve_fn, _ = _fake_resolve(["93.184.216.34"])
    with _LocalTCPServer(_handler) as srv:
        connect_fn, _ = _local_connect_factory(srv.port)
        with EgressProxy(
            "r-sni",
            policy(["a.com"]),
            short_dir / "p",
            log=logs,
            resolve=resolve_fn,
            connect=connect_fn,
        ) as proxy:
            # 1. Another server name -> closed without sending anything upstream, refused.
            s1 = _connect_unix(short_dir / "p" / "proxy.sock")
            try:
                s1.sendall(b"CONNECT a.com:443 HTTP/1.1\r\n\r\n")
                head, _ = _read_http_head_and_rest(s1)
                assert head.startswith(b"HTTP/1.1 200 ")
                bad_hello = _build_client_hello("evil.com")
                s1.sendall(bad_hello[:15])
                time.sleep(0.02)
                s1.sendall(bad_hello[15:])
                assert _recv_all(s1) == b""
            finally:
                _close_quietly(s1)

            # 2. Not TLS at all on 443 -> closed without sending anything upstream, refused.
            s2 = _connect_unix(short_dir / "p" / "proxy.sock")
            try:
                s2.sendall(b"CONNECT a.com:443 HTTP/1.1\r\n\r\n")
                head, _ = _read_http_head_and_rest(s2)
                assert head.startswith(b"HTTP/1.1 200 ")
                s2.sendall(b"GET / HTTP/1.1\r\nHost: a.com\r\n\r\n")
                assert _recv_all(s2) == b""
            finally:
                _close_quietly(s2)

            # 3. Matching SNI -> allowed and forwarded.
            good_hello = _build_client_hello("A.COM.")
            s3 = _connect_unix(short_dir / "p" / "proxy.sock")
            try:
                s3.sendall(b"CONNECT a.com:443 HTTP/1.1\r\n\r\n")
                head, _ = _read_http_head_and_rest(s3)
                assert head.startswith(b"HTTP/1.1 200 ")
                s3.sendall(good_hello)
                s3.shutdown(socket.SHUT_WR)
                _recv_all(s3)
            finally:
                _close_quietly(s3)

            # 4. ClientHello without SNI -> refused: there is nothing to check.
            no_sni_hello = _build_client_hello(None, include_extensions=False)
            s4 = _connect_unix(short_dir / "p" / "proxy.sock")
            try:
                s4.sendall(b"CONNECT a.com:443 HTTP/1.1\r\n\r\n")
                head, _ = _read_http_head_and_rest(s4)
                assert head.startswith(b"HTTP/1.1 200 ")
                s4.sendall(no_sni_hello)
                s4.shutdown(socket.SHUT_WR)
                _recv_all(s4)
            finally:
                _close_quietly(s4)

            # 5. Encrypted names and no plain one -> refused (real ECH still carries a plain outer name).
            ech_hello = _build_client_hello(None, include_ech=True)
            s5 = _connect_unix(short_dir / "p" / "proxy.sock")
            try:
                s5.sendall(b"CONNECT a.com:443 HTTP/1.1\r\n\r\n")
                head, _ = _read_http_head_and_rest(s5)
                assert head.startswith(b"HTTP/1.1 200 ")
                s5.sendall(ech_hello)
                s5.shutdown(socket.SHUT_WR)
                _recv_all(s5)
            finally:
                _close_quietly(s5)

            entries = logs.wait_for(5)
            assert len(entries) == 5
            assert entries[0]["decision"] == "deny"
            assert entries[0]["reason"] == "the connection named another site"
            assert entries[1]["decision"] == "deny"
            assert entries[1]["reason"] == "not a secure connection"
            assert entries[2]["decision"] == "allow"
            for entry in entries[3:]:
                assert entry["decision"] == "deny"
                assert entry["reason"] == "the connection did not name its site"
            assert proxy.stats()["refused"] == 4

    assert upstream_received.count(b"") == 4
    assert good_hello in upstream_received
    assert no_sni_hello not in upstream_received
    assert ech_hello not in upstream_received


def test_plain_bytes_allowed_on_8443_and_pipelined_first_bytes(short_dir: Path) -> None:
    received: list[bytes] = []
    done = threading.Event()

    def _handler(conn: socket.socket) -> None:
        data = _recv_all(conn)
        received.append(data)
        conn.sendall(b"ack:" + data)
        if len(received) == 2:
            done.set()

    resolve_fn, _ = _fake_resolve(["93.184.216.34"])
    with _LocalTCPServer(_handler) as srv:
        connect_fn, _ = _local_connect_factory(srv.port)
        with EgressProxy(
            "r-pipe",
            policy(["a.com", "a.com:8443"]),
            short_dir / "p",
            limits=Limits(head_bytes=64),
            resolve=resolve_fn,
            connect=connect_fn,
        ):
            # Pipelined plain bytes on a.com:8443 beyond head_bytes limit.
            s1 = _connect_unix(short_dir / "p" / "proxy.sock")
            try:
                payload = b"PLAIN-" + (b"Z" * 150)
                s1.sendall(b"CONNECT a.com:8443 HTTP/1.1\r\n\r\n" + payload)
                head, rest = _read_http_head_and_rest(s1)
                assert head.startswith(b"HTTP/1.1 200 ")
                s1.shutdown(socket.SHUT_WR)
                got = rest + _recv_all(s1)
                assert got == b"ack:" + payload
            finally:
                _close_quietly(s1)

            # Pipelined TLS ClientHello on a.com:443.
            hello = _build_client_hello("a.com")
            s2 = _connect_unix(short_dir / "p" / "proxy.sock")
            try:
                s2.sendall(b"CONNECT a.com:443 HTTP/1.1\r\n\r\n" + hello)
                head, rest = _read_http_head_and_rest(s2)
                assert head.startswith(b"HTTP/1.1 200 ")
                s2.shutdown(socket.SHUT_WR)
                got2 = rest + _recv_all(s2)
                assert got2 == b"ack:" + hello
            finally:
                _close_quietly(s2)

        assert done.wait(timeout=1.5)
    assert received[0] == payload
    assert received[1] == hello


def test_a_client_that_keeps_sending_after_a_refusal_is_let_go(short_dir: Path) -> None:
    with EgressProxy("r-flood", policy(["a.com"]), short_dir / "p") as proxy:
        sock = _connect_unix(short_dir / "p" / "proxy.sock")
        started = time.monotonic()
        try:
            sock.sendall(b"GET http://a.com/ HTTP/1.1\r\n\r\n")
            sock.settimeout(2.0)
            with pytest.raises(OSError):
                while time.monotonic() - started < 5:
                    sock.sendall(b"x" * 4096)
                    time.sleep(0.01)
        finally:
            _close_quietly(sock)
        assert time.monotonic() - started < 3
        assert proxy.stats()["refused"] == 1


def test_slow_head_huge_head_405_and_400(short_dir: Path) -> None:
    logs = _LogRecorder()
    with EgressProxy(
        "r-http",
        policy(["a.com"]),
        short_dir / "p",
        limits=Limits(head_bytes=64, head_s=0.12),
        log=logs,
    ) as proxy:
        # 405 Method Not Allowed for GET/POST.
        s405 = _connect_unix(short_dir / "p" / "proxy.sock")
        try:
            s405.sendall(b"GET http://a.com/ HTTP/1.1\r\nHost: a.com\r\n\r\n")
            st, _, _ = _read_http_error(s405)
            assert st == 405
        finally:
            _close_quietly(s405)

        # 400 Malformed requests.
        for bad_req in (
            b"CONNECT a.com HTTP/1.1\r\n\r\n",
            b"CONNECT a.com:443 HTTP/2.0\r\n\r\n",
            b"GARBAGE\r\n\r\n",
            b"CONNECT a.com:99999 HTTP/1.1\r\n\r\n",
        ):
            s400 = _connect_unix(short_dir / "p" / "proxy.sock")
            try:
                s400.sendall(bad_req)
                st, _, _ = _read_http_error(s400)
                assert st == 400
            finally:
                _close_quietly(s400)

        # Huge head > head_bytes (64).
        s_huge = _connect_unix(short_dir / "p" / "proxy.sock")
        try:
            s_huge.sendall(b"CONNECT a.com:443 HTTP/1.1\r\nX-Big: " + (b"x" * 100) + b"\r\n\r\n")
            st, _, _ = _read_http_error(s_huge)
            assert st == 400
        finally:
            _close_quietly(s_huge)

        # Slow head exceeding head_s (total, not per read).
        s_slow = _connect_unix(short_dir / "p" / "proxy.sock")
        try:
            t0 = time.monotonic()
            s_slow.sendall(b"CONNECT ")
            time.sleep(0.05)
            try:
                s_slow.sendall(b"a.com:443 ")
            except OSError:
                pass  # peer may already be closing
            st, _, _ = _read_http_error(s_slow)
            assert st == 408
            assert time.monotonic() - t0 < 1.0
        finally:
            _close_quietly(s_slow)

        entries = logs.wait_for(7)
        assert len(entries) == 7
        assert all(e["decision"] == "deny" for e in entries)
        assert proxy.stats()["refused"] == 7


def test_limits_connect_idle_total_bytes_each_and_bytes_all(short_dir: Path) -> None:
    resolve_fn, _ = _fake_resolve(["93.184.216.34"])

    # 1. connect_s passed to connect hook and enforces timeout -> 502.
    seen_timeouts: list[float] = []

    def _timeout_connect(addr: str, port: int, timeout: float) -> socket.socket:
        seen_timeouts.append(timeout)
        raise TimeoutError("connect timed out")

    with EgressProxy(
        "r-conn",
        policy(["a.com:8443"]),
        short_dir / "p_conn",
        limits=Limits(connect_s=0.15),
        resolve=resolve_fn,
        connect=_timeout_connect,
    ):
        s = _connect_unix(short_dir / "p_conn" / "proxy.sock")
        try:
            s.sendall(b"CONNECT a.com:8443 HTTP/1.1\r\n\r\n")
            st, _, _ = _read_http_error(s)
            assert st == 502
        finally:
            _close_quietly(s)
    assert seen_timeouts == [0.15]

    # 2. idle_s stays open while active, closes when idle.
    with _LocalTCPServer(lambda c: _recv_all(c)) as srv:
        connect_fn, _ = _local_connect_factory(srv.port)
        with EgressProxy(
            "r-idle",
            policy(["a.com:8443"]),
            short_dir / "p_idle",
            limits=Limits(idle_s=0.12, total_s=5.0),
            resolve=resolve_fn,
            connect=connect_fn,
        ):
            s = _connect_unix(short_dir / "p_idle" / "proxy.sock")
            try:
                s.sendall(b"CONNECT a.com:8443 HTTP/1.1\r\n\r\n")
                head, _ = _read_http_head_and_rest(s)
                assert head.startswith(b"HTTP/1.1 200 ")
                for _ in range(3):
                    time.sleep(0.05)
                    s.sendall(b"x")
                t_idle = time.monotonic()
                assert _recv_all(s) == b""
                elapsed = time.monotonic() - t_idle
                assert 0.08 <= elapsed < 1.0
            finally:
                _close_quietly(s)

    # 3. total_s closes active tunnel even while bytes keep flowing.
    with _LocalTCPServer(lambda c: _recv_all(c)) as srv:
        connect_fn, _ = _local_connect_factory(srv.port)
        with EgressProxy(
            "r-total",
            policy(["a.com:8443"]),
            short_dir / "p_total",
            limits=Limits(idle_s=5.0, total_s=0.15),
            resolve=resolve_fn,
            connect=connect_fn,
        ):
            s = _connect_unix(short_dir / "p_total" / "proxy.sock")
            try:
                s.sendall(b"CONNECT a.com:8443 HTTP/1.1\r\n\r\n")
                head, _ = _read_http_head_and_rest(s)
                assert head.startswith(b"HTTP/1.1 200 ")
                t0 = time.monotonic()
                while time.monotonic() - t0 < 1.5:
                    try:
                        s.sendall(b"ping")
                    except OSError:
                        break
                    time.sleep(0.03)
                assert time.monotonic() - t0 < 1.0
            finally:
                _close_quietly(s)

    # 4. bytes_each ends a single tunnel without overshooting by > 64 kB.
    with _LocalTCPServer(lambda c: _recv_all(c)) as srv:
        connect_fn, _ = _local_connect_factory(srv.port)
        with EgressProxy(
            "r-each",
            policy(["a.com:8443"]),
            short_dir / "p_each",
            limits=Limits(bytes_each=1024, bytes_all=10_000_000),
            resolve=resolve_fn,
            connect=connect_fn,
        ) as proxy:
            s = _connect_unix(short_dir / "p_each" / "proxy.sock")
            try:
                s.sendall(b"CONNECT a.com:8443 HTTP/1.1\r\n\r\n")
                head, _ = _read_http_head_and_rest(s)
                assert head.startswith(b"HTTP/1.1 200 ")
                for _ in range(30):
                    try:
                        s.sendall(b"A" * 4096)
                    except OSError:
                        break
                    time.sleep(0.005)
                _recv_all(s)
            finally:
                _close_quietly(s)
            st = proxy.stats()
            assert st["bytes_out"] + st["bytes_in"] <= 1024 + 65536
            assert st["bytes_out"] >= 1024

    # 5. bytes_all ends proxy traffic across multiple tunnels without overshooting by > 64 kB.
    with _LocalTCPServer(lambda c: _recv_all(c)) as srv:
        connect_fn, _ = _local_connect_factory(srv.port)
        with EgressProxy(
            "r-all",
            policy(["a.com:8443"]),
            short_dir / "p_all",
            limits=Limits(bytes_each=1_000_000, bytes_all=2048),
            resolve=resolve_fn,
            connect=connect_fn,
        ) as proxy:
            for _ in range(2):
                s = _connect_unix(short_dir / "p_all" / "proxy.sock")
                try:
                    s.sendall(b"CONNECT a.com:8443 HTTP/1.1\r\n\r\n")
                    head, _ = _read_http_head_and_rest(s)
                    assert head.startswith(b"HTTP/1.1 200 ")
                    for _ in range(20):
                        try:
                            s.sendall(b"B" * 4096)
                        except OSError:
                            break
                        time.sleep(0.005)
                    _recv_all(s)
                finally:
                    _close_quietly(s)
            st = proxy.stats()
            assert st["bytes_out"] + st["bytes_in"] <= 2048 + 65536
            assert st["bytes_out"] >= 2048


def test_17th_tunnel_gets_503(short_dir: Path) -> None:
    hold = threading.Event()
    resolve_fn, _ = _fake_resolve(["93.184.216.34"])
    open_clients: list[socket.socket] = []

    with _LocalTCPServer(lambda c: hold.wait(timeout=2.0)) as srv:
        connect_fn, _ = _local_connect_factory(srv.port)
        with EgressProxy(
            "r-17",
            policy(["a.com:8443"]),
            short_dir / "p",
            limits=Limits(tunnels=16),
            resolve=resolve_fn,
            connect=connect_fn,
        ) as proxy:
            try:
                for _ in range(16):
                    c = _connect_unix(short_dir / "p" / "proxy.sock")
                    open_clients.append(c)
                    c.sendall(b"CONNECT a.com:8443 HTTP/1.1\r\n\r\n")
                    head, _ = _read_http_head_and_rest(c)
                    assert head.startswith(b"HTTP/1.1 200 ")
                assert proxy.stats()["tunnels"] == 16

                c17 = _connect_unix(short_dir / "p" / "proxy.sock")
                try:
                    c17.sendall(b"CONNECT a.com:8443 HTTP/1.1\r\n\r\n")
                    st, _, _ = _read_http_error(c17)
                finally:
                    _close_quietly(c17)
                assert st == 503
                assert proxy.stats()["refused"] == 1
                assert proxy.stats()["tunnels"] == 16
            finally:
                hold.set()
                for c in open_clients:
                    _close_quietly(c)


def test_stop_during_10_open_tunnels_leaves_no_leftovers(short_dir: Path) -> None:
    hold = threading.Event()
    resolve_fn, _ = _fake_resolve(["93.184.216.34"])
    folder = short_dir / "stop10"
    open_clients: list[socket.socket] = []

    with _LocalTCPServer(lambda c: hold.wait(timeout=2.0)) as srv:
        connect_fn, _ = _local_connect_factory(srv.port)
        proxy = EgressProxy(
            "r-stop10",
            policy(["a.com:8443"]),
            folder,
            limits=Limits(tunnels=16, idle_s=30.0, total_s=30.0),
            resolve=resolve_fn,
            connect=connect_fn,
        )
        sock_path = proxy.start()
        try:
            for _ in range(10):
                c = _connect_unix(sock_path)
                open_clients.append(c)
                c.sendall(b"CONNECT a.com:8443 HTTP/1.1\r\n\r\n")
                head, _ = _read_http_head_and_rest(c)
                assert head.startswith(b"HTTP/1.1 200 ")
            assert proxy.stats()["tunnels"] == 10

            t0 = time.monotonic()
            proxy.stop()
            elapsed = time.monotonic() - t0
            assert elapsed < 3.0

            assert not sock_path.exists()
            assert not folder.exists()
            assert proxy.stats()["tunnels"] == 0
            leftover = [t.name for t in threading.enumerate() if t.name.startswith("egress-proxy-r-stop10-")]
            assert leftover == []
        finally:
            hold.set()
            proxy.stop()
            for c in open_clients:
                _close_quietly(c)


def test_bad_clients_do_not_harm_other_connections(short_dir: Path) -> None:
    resolve_fn, _ = _fake_resolve(["93.184.216.34"])
    with _LocalTCPServer(lambda c: c.sendall(b"ok:" + _recv_all(c))) as srv:
        connect_fn, _ = _local_connect_factory(srv.port)
        with EgressProxy(
            "r-bad",
            policy(["a.com:8443"]),
            short_dir / "p",
            limits=Limits(head_s=0.4),
            resolve=resolve_fn,
            connect=connect_fn,
        ):
            sock_path = short_dir / "p" / "proxy.sock"
            silent = _connect_unix(sock_path)
            slow = _connect_unix(sock_path)
            resetter = _connect_unix(sock_path)
            resetter.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            _close_quietly(resetter)

            stop_slow = threading.Event()

            def _drip() -> None:
                for b in b"CONNECT a.com:8443":
                    if stop_slow.is_set():
                        break
                    try:
                        slow.sendall(bytes([b]))
                    except OSError:
                        break
                    time.sleep(0.05)

            drip_thread = threading.Thread(target=_drip, daemon=True)
            drip_thread.start()

            try:
                good = _connect_unix(sock_path)
                try:
                    t0 = time.monotonic()
                    good.sendall(b"CONNECT a.com:8443 HTTP/1.1\r\n\r\n")
                    head, rest = _read_http_head_and_rest(good)
                    assert head.startswith(b"HTTP/1.1 200 ")
                    good.sendall(b"ping")
                    good.shutdown(socket.SHUT_WR)
                    assert rest + _recv_all(good) == b"ok:ping"
                    assert time.monotonic() - t0 < 0.5
                finally:
                    _close_quietly(good)
            finally:
                stop_slow.set()
                _close_quietly(silent)
                _close_quietly(slow)
                drip_thread.join(timeout=1.0)


def test_accept_recovers_after_emfile(short_dir: Path) -> None:
    resolve_fn, _ = _fake_resolve(["93.184.216.34"])
    with _LocalTCPServer(lambda c: c.sendall(b"hi:" + _recv_all(c))) as srv:
        connect_fn, _ = _local_connect_factory(srv.port)
        proxy = EgressProxy(
            "r-emfile",
            policy(["a.com:8443"]),
            short_dir / "p",
            resolve=resolve_fn,
            connect=connect_fn,
        )
        sock_path = proxy.start()
        try:
            real_listener = proxy._listener
            assert real_listener is not None
            state = {"tripped": False}

            class _EmfileListener:
                def fileno(self) -> int:
                    return real_listener.fileno()

                def accept(self) -> tuple[socket.socket, Any]:
                    if not state["tripped"]:
                        state["tripped"] = True
                        raise OSError(errno.EMFILE, "Too many open files")
                    return real_listener.accept()

            proxy._accept_one(_EmfileListener())  # type: ignore[arg-type]
            assert state["tripped"]

            s = _connect_unix(sock_path)
            try:
                s.sendall(b"CONNECT a.com:8443 HTTP/1.1\r\n\r\n")
                head, rest = _read_http_head_and_rest(s)
                assert head.startswith(b"HTTP/1.1 200 ")
                s.sendall(b"yo")
                s.shutdown(socket.SHUT_WR)
                assert rest + _recv_all(s) == b"hi:yo"
            finally:
                _close_quietly(s)
        finally:
            proxy.stop()


def test_log_contents_exact_free_of_headers_and_log_raising_swallowed(short_dir: Path) -> None:
    logs = _LogRecorder()
    resolve_fn, _ = _fake_resolve(["93.184.216.34"])

    def _handler(conn: socket.socket) -> None:
        _recv_all(conn)
        conn.sendall(b"pong-body")

    with _LocalTCPServer(_handler) as srv:
        connect_fn, _ = _local_connect_factory(srv.port)
        with EgressProxy(
            "run-log-1",
            policy(["example.com:8443"]),
            short_dir / "p1",
            log=logs,
            resolve=resolve_fn,
            connect=connect_fn,
        ):
            s = _connect_unix(short_dir / "p1" / "proxy.sock")
            try:
                s.sendall(
                    b"CONNECT Example.COM.:8443 HTTP/1.1\r\n"
                    b"Authorization: Bearer super-secret-token\r\n"
                    b"X-Api-Key: secret-key-val\r\n\r\n"
                )
                head, rest = _read_http_head_and_rest(s)
                assert head.startswith(b"HTTP/1.1 200 ")
                s.sendall(b"secret-request-body")
                s.shutdown(socket.SHUT_WR)
                assert rest + _recv_all(s) == b"pong-body"
            finally:
                _close_quietly(s)

            # Denied request with headers must also exclude headers from log and 403 body.
            s_deny = _connect_unix(short_dir / "p1" / "proxy.sock")
            try:
                s_deny.sendall(
                    b"CONNECT Evil.COM.:443 HTTP/1.1\r\n"
                    b"Cookie: session=topsecret\r\n\r\n"
                )
                st, _, deny_body = _read_http_error(s_deny)
                assert st == 403
                assert b"topsecret" not in deny_body
                assert b"Cookie" not in deny_body
            finally:
                _close_quietly(s_deny)

            entries = logs.wait_for(2)
            assert len(entries) == 2

            allow_entry = entries[0]
            assert set(allow_entry.keys()) == {
                "run_id",
                "host",
                "port",
                "decision",
                "reason",
                "bytes_in",
                "bytes_out",
                "ms",
            }
            assert allow_entry["run_id"] == "run-log-1"
            assert allow_entry["host"] == "example.com"
            assert allow_entry["port"] == 8443
            assert allow_entry["decision"] == "allow"
            assert allow_entry["reason"] == ""
            assert allow_entry["bytes_out"] == len(b"secret-request-body")
            assert allow_entry["bytes_in"] == len(b"pong-body")
            assert isinstance(allow_entry["ms"], (int, float)) and allow_entry["ms"] >= 0
            serialized = repr(allow_entry)
            for secret in ("super-secret-token", "secret-key-val", "Authorization", "secret-request-body", "pong-body"):
                assert secret not in serialized

            deny_entry = entries[1]
            assert deny_entry["host"] == "evil.com"
            assert deny_entry["port"] == 443
            assert deny_entry["decision"] == "deny"
            assert "topsecret" not in repr(deny_entry)
            assert "Cookie" not in repr(deny_entry)

    # Raising log callback is swallowed and proxy keeps working.
    log_calls = 0

    def _boom_log(entry: dict[str, Any]) -> None:
        nonlocal log_calls
        log_calls += 1
        raise RuntimeError("log sink failed")

    with _LocalTCPServer(_handler) as srv:
        connect_fn, _ = _local_connect_factory(srv.port)
        with EgressProxy(
            "run-boom",
            policy(["example.com:8443"]),
            short_dir / "p2",
            log=_boom_log,
            resolve=resolve_fn,
            connect=connect_fn,
        ):
            for _ in range(2):
                s = _connect_unix(short_dir / "p2" / "proxy.sock")
                try:
                    s.sendall(b"CONNECT example.com:8443 HTTP/1.1\r\n\r\n")
                    head, rest = _read_http_head_and_rest(s)
                    assert head.startswith(b"HTTP/1.1 200 ")
                    s.sendall(b"hi")
                    s.shutdown(socket.SHUT_WR)
                    assert rest + _recv_all(s) == b"pong-body"
                finally:
                    _close_quietly(s)
    assert log_calls == 2


def _upstream_got(short_dir: Path, hello: bytes) -> tuple[list[bytes], dict[str, Any]]:
    received: list[bytes] = []
    resolve_fn, _ = _fake_resolve(["93.184.216.34"])
    logs = _LogRecorder()
    with _LocalTCPServer(lambda c: received.append(_recv_all(c))) as srv:
        connect_fn, _ = _local_connect_factory(srv.port)
        with EgressProxy(
            "r-hello", policy(["a.com"]), short_dir / "p", resolve=resolve_fn, connect=connect_fn, log=logs,
            limits=Limits(head_s=0.4),
        ):
            sock = _connect_unix(short_dir / "p" / "proxy.sock")
            try:
                sock.sendall(b"CONNECT a.com:443 HTTP/1.1\r\n\r\n")
                _read_http_head_and_rest(sock)
                sock.sendall(hello)
                sock.shutdown(socket.SHUT_WR)
                _recv_all(sock)
            except OSError:
                pass
            finally:
                _close_quietly(sock)
            entry = logs.wait_for(1)[0]
    return received, entry


def test_a_name_split_over_two_records_or_too_long_to_read_is_refused(short_dir: Path) -> None:
    hello = _build_client_hello("evil.com")
    body = hello[5:]
    split = hello[:3] + struct.pack("!H", 60) + body[:60] + hello[:3] + struct.pack("!H", len(body) - 60) + body[60:]
    filler = b"\x00" * 16384
    long = hello[:3] + struct.pack("!H", 16384) + (body + filler)[:16384]
    for number, attack in enumerate((split, long)):
        folder = short_dir / f"s{number}"
        folder.mkdir()
        received, entry = _upstream_got(folder, attack)
        assert entry["decision"] == "deny"
        assert b"".join(received) == b""


def test_more_clients_than_allowed_are_closed_at_once_and_places_come_back(short_dir: Path) -> None:
    with EgressProxy("r-many", policy(["a.com"]), short_dir / "p", limits=Limits(clients=4, head_s=1.5)) as proxy:
        path = short_dir / "p" / "proxy.sock"
        held = [_connect_unix(path) for _ in range(4)]
        try:
            for sock in held:
                sock.sendall(b"CONNECT ")
            time.sleep(0.2)
            extra = _connect_unix(path)
            try:
                assert extra.recv(1) == b""
            except ConnectionResetError:
                pass
            finally:
                _close_quietly(extra)
            assert threading.active_count() < 60
        finally:
            for sock in held:
                _close_quietly(sock)
        deadline = time.monotonic() + 3
        status = 0
        while status != 403 and time.monotonic() < deadline:
            again = _connect_unix(path)
            try:
                again.sendall(b"CONNECT b.com:443 HTTP/1.1\r\n\r\n")
                status, _, _ = _read_http_error(again)
            except (OSError, ValueError, AssertionError, IndexError):
                time.sleep(0.05)
            finally:
                _close_quietly(again)
        assert status == 403
        assert proxy.stats()["tunnels"] == 0


@pytest.mark.parametrize("error", [OSError("no threads"), MemoryError()])
def test_a_thread_that_cannot_start_does_not_end_the_proxy(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    with EgressProxy("r-thread", policy(["a.com"]), short_dir / "p"):
        path = short_dir / "p" / "proxy.sock"
        real = threading.Thread.start
        failed = []

        def start(self: threading.Thread) -> None:
            if "-conn-" in self.name and not failed:
                failed.append(True)
                raise error
            real(self)

        monkeypatch.setattr(threading.Thread, "start", start)
        first = _connect_unix(path)
        try:
            first.recv(1)
        except OSError:
            pass
        finally:
            _close_quietly(first)
        second = _connect_unix(path)
        try:
            second.sendall(b"CONNECT b.com:443 HTTP/1.1\r\n\r\n")
            assert _read_http_error(second)[0] == 403
        finally:
            _close_quietly(second)
        assert failed


def test_keyed_compressed_or_oversized_response_logs_deny_decision(short_dir: Path) -> None:
    from faraday_ops.workbench.egress_keys import Key

    class _PassthroughTLS:
        def wrap_socket(self, sock: socket.socket, server_hostname: str = "") -> socket.socket:
            return sock

    cases = [
        ("compressed", b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\n\r\npacked-secret"),
        ("oversized", b"HTTP/1.1 200 OK\r\nA: " + b"x" * 200_000),
    ]
    resolve_fn, _ = _fake_resolve(["93.184.216.34"])
    key = Key("a.com", "EXAMPLE_KEY", value="super-secret-value-123456")
    for idx, (label, raw_answer) in enumerate(cases):
        logs = _LogRecorder()

        def _handler(conn: socket.socket, payload: bytes = raw_answer) -> None:
            conn.settimeout(0.5)
            try:
                conn.recv(4096)
            except OSError:
                pass
            conn.sendall(payload)

        proxy_dir = short_dir / f"kd-{idx}"
        with _LocalTCPServer(_handler) as srv:
            connect_fn, _ = _local_connect_factory(srv.port)
            with EgressProxy(
                f"r-{label}",
                policy(["a.com"]),
                proxy_dir,
                keys={"a.com": key},
                tls=_PassthroughTLS(),
                log=logs,
                resolve=resolve_fn,
                connect=connect_fn,
            ):
                sock = _connect_unix(proxy_dir / "proxy.sock")
                try:
                    sock.sendall(b"GET http://a.com/v1/x HTTP/1.1\r\n\r\n")
                    st, _, _ = _read_http_error(sock)
                    assert st == 502
                finally:
                    _close_quietly(sock)
                entry = logs.wait_for(1)[0]
                assert entry["decision"] == "deny"
