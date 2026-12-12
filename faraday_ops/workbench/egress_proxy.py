"""Host-side AF_UNIX CONNECT egress proxy with byte, time, and SNI enforcement.

`egress_run` starts one per networked command when site limits are on.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import errno
import hashlib
import ipaddress
import os
from pathlib import Path
import re
import selectors
import socket
import ssl
import stat
import threading
import time
from typing import Any
import unicodedata

from faraday_ops import sockpath
from faraday_ops.workbench import egress_keys
from faraday_ops.workbench.egress_rules import (
    EgressError,
    Policy,
    _normalize_host,
    addresses,
    same_site,
    server_name,
)

_MAX_UNIX_PATH_BYTES = 100
_MAX_CLIENT_HELLO_BYTES = 16384
_COPY_CHUNK_BYTES = 65536
_STOP_JOIN_TIMEOUT_S = 2.0
_MAX_LOG_HOST_CHARS = 253
_MAX_ECHO_CHARS = 100
_MIN_CLIENT_HELLO_RECORD_LEN = 42
_THREAD_PREFIX = "egress-proxy-"

_HTTP_1X_RE = re.compile(r"^HTTP/1\.[01]$")
_HTTP_TOKEN_RE = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_BRACKET_TARGET_RE = re.compile(r"^\[([^\[\]]+)\]:([0-9]+)$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")

_DNS_UNREACHABLE_REASONS = frozenset(
    {
        "Could not resolve host name.",
        "Host name did not resolve to any addresses.",
    }
)

ResolveFn = Callable[..., list[tuple[int, int, int, str, tuple[object, ...]]]]
ConnectFn = Callable[[str, int, float], socket.socket]
LogFn = Callable[[dict[str, Any]], None]


@dataclass(frozen=True)
class Limits:
    """Resource, byte, and timeout limits for EgressProxy."""

    connect_s: float = 10.0
    idle_s: float = 30.0
    total_s: float = 600.0
    bytes_each: int = 50 * 1024 * 1024
    bytes_all: int = 200 * 1024 * 1024
    tunnels: int = 16
    clients: int = 64  # connections being served at once, refused ones included
    head_bytes: int = 8192
    head_s: float = 5.0


def _validate_limits(limits: Limits) -> None:
    if (
        limits.connect_s <= 0
        or limits.idle_s <= 0
        or limits.total_s <= 0
        or limits.head_s <= 0
        or limits.bytes_each < 0
        or limits.bytes_all < 0
        or limits.tunnels < 0
        or limits.clients < 1
        or limits.head_bytes < 1
    ):
        raise EgressError("Proxy limits must be non-negative and timeouts positive.")


def _default_connect(address: str, port: int, timeout: float) -> socket.socket:
    """Open a TCP socket to address:port and verify getpeername() matches address."""
    ip_obj = ipaddress.ip_address(address)
    family = socket.AF_INET6 if ip_obj.version == 6 else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        if family == socket.AF_INET6:
            sock.connect((address, port, 0, 0))
        else:
            sock.connect((address, port))
        peer_info = sock.getpeername()
        peer_raw = peer_info[0]
        if not isinstance(peer_raw, str) or "%" in peer_raw:
            raise OSError("Scoped peer address is not allowed.")
        peer_ip = ipaddress.ip_address(peer_raw)
        if peer_ip != ip_obj or int(peer_info[1]) != port:
            raise OSError("Connected peer address did not match requested address.")
    except BaseException:
        _close_sock(sock)
        raise
    return sock


def _close_sock(sock: socket.socket | None) -> None:
    if sock is None:
        return
    try:
        sock.close()
    except OSError:
        return


def _shutdown_and_close(sock: socket.socket | None) -> None:
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        _close_sock(sock)
        return
    _close_sock(sock)


def _shutdown_wr(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_WR)
    except OSError:
        return


def _close_fd(fd: int | None) -> None:
    if fd is None:
        return
    try:
        os.close(fd)
    except OSError:
        return


def _signal_and_close_pipe(pipe_w: int | None) -> None:
    if pipe_w is None:
        return
    try:
        os.write(pipe_w, b"\x00")
    except OSError:
        _close_fd(pipe_w)
        return
    _close_fd(pipe_w)


def _unlink_quietly(path: Path) -> None:
    try:
        os.unlink(path)
    except OSError:
        return


def _strip_controls(text: str) -> str:
    cleaned = _CONTROL_RE.sub("", text)
    return "".join(ch for ch in cleaned if not unicodedata.category(ch).startswith("C"))


def _safe_reason_body(reason: str) -> str:
    cleaned = _strip_controls(reason).strip()
    if not cleaned:
        return "request refused"
    parts: list[str] = []
    for token in cleaned.split(" "):
        if len(token) > _MAX_ECHO_CHARS - 20:
            parts.append(token[: _MAX_ECHO_CHARS - 23] + "...")
        else:
            parts.append(token)
    return " ".join(parts)


def _normalize_log_host(raw_host: str | None) -> str:
    if not raw_host:
        return ""
    try:
        return _normalize_host(raw_host)
    except EgressError:
        cleaned = _strip_controls(raw_host).replace(" ", "").lower().rstrip(".")
        return cleaned[:_MAX_LOG_HOST_CHARS]


def _send_http_error(sock: socket.socket, status_line: str, reason: str) -> None:
    body = (_safe_reason_body(reason) + "\n").encode("utf-8", errors="replace")
    header = (
        f"HTTP/1.1 {status_line}\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n"
        "\r\n"
    ).encode("ascii")
    try:
        sock.settimeout(1.0)
        sock.sendall(header + body)
    except OSError:
        return
    _drain(sock)


DRAIN_BYTES = 65_536
DRAIN_S = 0.5


def _drain(sock: socket.socket) -> None:
    """Read what the client had already sent, a bounded amount for a bounded time.

    Closing a socket with unread data resets it, and the client may lose the answer it was just sent.
    """
    left = DRAIN_BYTES
    deadline = time.monotonic() + DRAIN_S
    try:
        sock.shutdown(socket.SHUT_WR)
        while left > 0 and (wait := deadline - time.monotonic()) > 0:
            sock.settimeout(wait)
            got = sock.recv(min(left, 4096))
            if not got:
                return
            left -= len(got)
    except OSError:
        return


def _parse_port(port_str: str) -> int | None:
    if not port_str or len(port_str) > 5 or port_str[0] == "0":
        return None
    if not (port_str.isascii() and port_str.isdigit()):
        return None
    port = int(port_str)
    if port < 1 or port > 65535:
        return None
    return port


def _parse_connect_head(head: bytes) -> tuple[int, str, str, int]:
    """Parse an HTTP request head; return (status_code, reason, raw_host, port)."""
    if b"\x00" in head:
        return 400, "malformed request", "", 0
    lines = head.split(b"\r\n")
    for line in lines:
        if b"\r" in line or b"\n" in line:
            return 400, "malformed request", "", 0

    try:
        first_line = lines[0].decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return 400, "malformed request", "", 0

    parts = first_line.split(" ")
    if len(parts) != 3:
        return 400, "malformed request", "", 0

    method, target, version = parts
    if not _HTTP_1X_RE.fullmatch(version):
        return 400, "unsupported HTTP version", "", 0

    for hline in lines[1:]:
        if not hline or b":" not in hline:
            return 400, "malformed header", "", 0

    if method != "CONNECT":
        if _HTTP_TOKEN_RE.fullmatch(method):
            return 405, "method not allowed", "", 0
        return 400, "malformed request", "", 0

    if not target or _strip_controls(target) != target or " " in target:
        return 400, "malformed target", "", 0

    if target.startswith("["):
        match = _BRACKET_TARGET_RE.fullmatch(target)
        if match is None:
            return 400, "malformed target", "", 0
        raw_host = f"[{match.group(1)}]"
        port_str = match.group(2)
    else:
        if ":" not in target:
            return 400, "missing port", "", 0
        raw_host, port_str = target.rsplit(":", 1)
        if not raw_host or any(ch in raw_host for ch in "/\\?#@"):
            return 400, "malformed target", "", 0

    port = _parse_port(port_str)
    if port is None:
        return 400, "invalid port", "", 0

    return 200, "", raw_host, port


def _read_head(sock: socket.socket, head_bytes: int, head_s: float) -> tuple[bytes | None, bytes, int, str]:
    """Read request head up to head_bytes within head_s, returning (head, remainder, status, reason)."""
    deadline = time.monotonic() + head_s
    buf = bytearray()
    while True:
        sep = buf.find(b"\r\n\r\n")
        if sep != -1:
            if sep + 4 > head_bytes:
                return None, b"", 400, "request head too large"
            return bytes(buf[:sep]), bytes(buf[sep + 4 :]), 200, ""
        if len(buf) >= head_bytes:
            return None, b"", 400, "request head too large"
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None, b"", 408, "request head timeout"
        sock.settimeout(remaining)
        try:
            chunk = sock.recv(min(4096, head_bytes + 4 - len(buf)))
        except TimeoutError:
            return None, b"", 408, "request head timeout"
        except OSError:
            return None, b"", 400, "client disconnected"
        if not chunk:
            if not buf:
                return None, b"", 400, "empty request"
            return None, b"", 400, "incomplete request"
        buf.extend(chunk)


def _read_tls_first_bytes(sock: socket.socket, remainder: bytes, head_s: float) -> tuple[bytes | None, str]:
    """Read the initial TLS ClientHello record on port 443 within head_s."""
    deadline = time.monotonic() + head_s
    buf = bytearray(remainder)
    while True:
        if len(buf) >= 1 and buf[0] != 22:
            return None, "not a secure connection"
        if len(buf) >= 5:
            record_len = int.from_bytes(buf[3:5], "big")
            record_end = 5 + record_len
            if record_len < _MIN_CLIENT_HELLO_RECORD_LEN:
                return None, "not a secure connection"
            if len(buf) >= 6 and buf[5] != 1:
                return None, "not a secure connection"
            if len(buf) >= 9:
                hs_len = int.from_bytes(buf[6:9], "big")
                if 4 + hs_len > record_len:
                    return None, "not a secure connection"
            if record_end <= _MAX_CLIENT_HELLO_BYTES and len(buf) >= record_end:
                return bytes(buf), ""
            if len(buf) >= _MAX_CLIENT_HELLO_BYTES:
                return bytes(buf), ""
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None, "not a secure connection"
        sock.settimeout(remaining)
        try:
            chunk = sock.recv(max(1, min(4096, _MAX_CLIENT_HELLO_BYTES - len(buf))))
        except (TimeoutError, OSError):
            return None, "not a secure connection"
        if not chunk:
            return None, "not a secure connection"
        buf.extend(chunk)


def _private_folder(folder: Path) -> Path:
    """The proxy's own folder inside the shared socket folder, named for its usual folder."""
    digest = hashlib.sha256(str(folder.resolve()).encode("utf-8")).hexdigest()[:12]
    return sockpath.socket_dir() / digest


def _make_private_folder(folder: Path) -> None:
    """Create `folder` as 0700, or reuse one this user left; refuse a link or anyone else's."""
    try:
        os.mkdir(folder, 0o700)
    except FileExistsError:
        pass
    except OSError as exc:
        raise EgressError("Could not create private proxy folder.") from exc
    try:
        info = os.lstat(folder)
    except OSError as exc:
        raise EgressError("Could not inspect private proxy folder.") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise EgressError("Private proxy folder is not a plain directory.")
    if info.st_uid != sockpath._current_uid():
        raise EgressError("Private proxy folder belongs to another user.")
    os.chmod(folder, 0o700)


class EgressProxy:
    """Host-side AF_UNIX CONNECT proxy enforcing policy, DNS public-IP checks, SNI, and limits."""

    def __init__(
        self,
        run_id: str,
        policy: Policy,
        folder: Path,
        *,
        limits: Limits = Limits(),
        log: LogFn | None = None,
        resolve: ResolveFn = socket.getaddrinfo,
        connect: ConnectFn | None = None,
        keys: Mapping[str, egress_keys.Key] | None = None,
        tls: ssl.SSLContext | None = None,
    ) -> None:
        _validate_limits(limits)
        self._run_id = run_id
        self._policy = policy
        self._folder = Path(folder)
        self._limits = limits
        self._log = log
        self._resolve = resolve
        self._connect: ConnectFn = connect if connect is not None else _default_connect

        self._keys = dict(keys or {})
        self._tls = tls

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._stop_done = threading.Event()
        self._started = False
        self._stopped = False
        self._stopping = False
        self._folder_created = False

        self._sock_path = self._folder / "proxy.sock"
        self._listener: socket.socket | None = None
        self._stop_pipe_r: int | None = None
        self._stop_pipe_w: int | None = None

        self._threads: set[threading.Thread] = set()
        self._active_sockets: set[socket.socket] = set()
        self._conn_seq = 0
        self._active_tunnels = 0
        self._refused = 0
        self._bytes_in = 0
        self._bytes_out = 0

    def __enter__(self) -> EgressProxy:
        with self._lock:
            should_start = not self._started and not self._stopped
        if should_start:
            self.start()
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self.stop()

    def stats(self) -> dict[str, int]:
        """Return live counters for tunnels, refused connections, bytes_in, and bytes_out."""
        with self._lock:
            return {
                "tunnels": self._active_tunnels,
                "refused": self._refused,
                "bytes_in": self._bytes_in,
                "bytes_out": self._bytes_out,
            }

    def start(self) -> Path:
        """Create the 0700 folder, bind 0600 proxy.sock, and start serving in daemon threads."""
        with self._lock:
            if self._started or self._stopped:
                raise EgressError("Proxy cannot be started more than once.")

            original_sock_path = self._folder / "proxy.sock"
            self._sock_path = sockpath.fit(original_sock_path)
            relocated = self._sock_path != original_sock_path
            if relocated:
                self._folder = _private_folder(self._folder)
                self._sock_path = self._folder / "proxy.sock"
                if len(os.fsencode(str(self._sock_path))) > sockpath._max_bytes():
                    raise EgressError("Proxy socket path is too long even in the socket folder.")
                _make_private_folder(self._folder)
                self._folder_created = True
            else:
                self._folder = self._sock_path.parent

            parent = self._folder.parent
            try:
                parent_st = os.lstat(parent)
            except OSError as exc:
                raise EgressError("Proxy parent directory does not exist.") from exc
            if stat.S_ISLNK(parent_st.st_mode):
                raise EgressError("Proxy parent directory cannot be a symlink.")
            if not stat.S_ISDIR(parent_st.st_mode):
                raise EgressError("Proxy parent path is not a directory.")

            try:
                if relocated:
                    os.chmod(self._folder, 0o700)
                else:
                    os.mkdir(self._folder, 0o700)
                    os.chmod(self._folder, 0o700)
                    self._folder_created = True
            except OSError as exc:
                raise EgressError("Could not create proxy folder.") from exc

            listener: socket.socket | None = None
            pipe_r: int | None = None
            pipe_w: int | None = None
            try:
                pipe_r, pipe_w = os.pipe()
                os.set_blocking(pipe_r, False)
                listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                listener.bind(os.fsencode(self._sock_path))
                os.chmod(self._sock_path, 0o600)
                listener.listen(128)
                listener.setblocking(False)
            except OSError as exc:
                _close_sock(listener)
                _close_fd(pipe_r)
                _close_fd(pipe_w)
                self._cleanup_fs()
                raise EgressError("Could not bind proxy socket.") from exc

            self._listener = listener
            self._stop_pipe_r = pipe_r
            self._stop_pipe_w = pipe_w
            self._started = True

            accept_thread = threading.Thread(
                target=self._accept_loop,
                name=f"{_THREAD_PREFIX}{self._run_id}-accept",
                daemon=True,
            )
            self._threads.add(accept_thread)
            accept_thread.start()
            return self._sock_path

    def stop(self) -> None:
        """Stop the proxy, close all sockets, join threads (<= 2 s), and remove socket and folder."""
        current = threading.current_thread()
        listener: socket.socket | None = None
        pipe_w: int | None = None
        sockets: list[socket.socket] = []
        threads: list[threading.Thread] = []

        with self._lock:
            if not self._started:
                self._stopped = True
                self._stop_done.set()
                return
            if self._stopping:
                wait_done = self._stop_done
                do_wait = current not in self._threads
            else:
                self._stopping = True
                self._stopped = True
                self._stop_event.set()
                listener = self._listener
                self._listener = None
                pipe_w = self._stop_pipe_w
                self._stop_pipe_w = None
                sockets = list(self._active_sockets)
                threads = list(self._threads)
                do_wait = False
                wait_done = self._stop_done

        if do_wait:
            wait_done.wait(timeout=_STOP_JOIN_TIMEOUT_S)
            return
        if listener is None and pipe_w is None and not threads:
            return

        _signal_and_close_pipe(pipe_w)
        _shutdown_and_close(listener)
        for sock in sockets:
            _shutdown_and_close(sock)

        deadline = time.monotonic() + _STOP_JOIN_TIMEOUT_S
        for thread in threads:
            if thread is current:
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            thread.join(timeout=remaining)

        with self._lock:
            pipe_r = self._stop_pipe_r
            self._stop_pipe_r = None
        _close_fd(pipe_r)

        self._cleanup_fs()
        self._stop_done.set()

    def _cleanup_fs(self) -> None:
        _unlink_quietly(self._sock_path)
        with self._lock:
            created = self._folder_created
            self._folder_created = False
        if created:
            try:
                os.rmdir(self._folder)
            except OSError:
                return

    def _register_socket(self, sock: socket.socket) -> bool:
        with self._lock:
            if self._stopped:
                return False
            self._active_sockets.add(sock)
            return True

    def _unregister_socket(self, sock: socket.socket) -> None:
        with self._lock:
            self._active_sockets.discard(sock)

    def _emit_log(
        self,
        *,
        host: str,
        port: int,
        decision: str,
        reason: str,
        bytes_in: int,
        bytes_out: int,
        start_t: float,
        key: str = "",
    ) -> None:
        if self._log is None:
            return
        entry = {
            "run_id": self._run_id,
            "host": host,
            "port": port,
            "decision": decision,
            "reason": _safe_reason_body(reason) if reason else "",
            "bytes_in": bytes_in,
            "bytes_out": bytes_out,
            "ms": round((time.monotonic() - start_t) * 1000.0, 3),
            **({"key": key} if key else {}),  # the secret's name, never its value
        }
        try:
            self._log(entry)
        except Exception:  # noqa: BLE001 - caller log errors must never break proxy
            return

    def _accept_loop(self) -> None:
        current = threading.current_thread()
        try:
            with selectors.DefaultSelector() as sel:
                with self._lock:
                    listener = self._listener
                    pipe_r = self._stop_pipe_r
                    if self._stopped or listener is None or pipe_r is None:
                        return
                    sel.register(listener, selectors.EVENT_READ)
                    sel.register(pipe_r, selectors.EVENT_READ)

                while not self._stopped:
                    try:
                        events = sel.select()
                    except OSError:
                        break
                    for key, _ in events:
                        if key.fileobj == pipe_r:
                            return
                        self._accept_one(listener)
        finally:
            with self._lock:
                self._threads.discard(current)

    def _accept_one(self, listener: socket.socket) -> None:
        try:
            client_sock, _ = listener.accept()
        except OSError as exc:
            if self._stopped:
                return
            if exc.errno in (errno.EMFILE, errno.ENFILE, errno.ENOBUFS, errno.ENOMEM):
                self._stop_event.wait(timeout=0.02)
            return

        client_sock.setblocking(True)
        with self._lock:
            if self._stopped or len(self._threads) > self._limits.clients:  # the accept thread is one of them
                _close_sock(client_sock)
                return
            self._conn_seq += 1
            seq = self._conn_seq
            self._active_sockets.add(client_sock)
            thread = threading.Thread(
                target=self._serve_client,
                args=(client_sock,),
                name=f"{_THREAD_PREFIX}{self._run_id}-conn-{seq}",
                daemon=True,
            )
            self._threads.add(thread)
            try:
                thread.start()
            except (RuntimeError, OSError, MemoryError):  # one connection lost must not end the proxy
                self._threads.discard(thread)
                self._active_sockets.discard(client_sock)
                _close_sock(client_sock)

    def _record_refusal(self) -> None:
        with self._lock:
            self._refused += 1

    def _try_acquire_tunnel(self) -> bool:
        with self._lock:
            if self._stopped or self._active_tunnels >= self._limits.tunnels:
                return False
            self._active_tunnels += 1
            return True

    def _release_tunnel(self) -> None:
        with self._lock:
            if self._active_tunnels > 0:
                self._active_tunnels -= 1

    def _serve_client(self, client_sock: socket.socket) -> None:
        start_t = time.monotonic()
        current = threading.current_thread()
        log_host = ""
        log_port = 0
        decision = "deny"
        reason = ""
        bytes_in = 0
        bytes_out = 0
        upstream_sock: socket.socket | None = None
        tunnel_acquired = False
        counted = False
        key_name = ""

        def refuse(status_line: str, why: str) -> None:
            nonlocal counted, tunnel_acquired
            counted = True
            self._record_refusal()  # before the answer, so whoever reads it finds it counted
            if tunnel_acquired:  # a refused client being read out must not hold a place
                tunnel_acquired = False
                self._release_tunnel()
            _send_http_error(client_sock, status_line, why)

        try:
            head, remainder, status, read_reason = _read_head(
                client_sock, self._limits.head_bytes, self._limits.head_s
            )
            if head is None:
                reason = read_reason
                refuse(
                    "408 Request Timeout" if status == 408 else "400 Bad Request",
                    reason,
                )
                return

            if self._keys and not head.startswith(b"CONNECT "):
                decision, reason, log_host, bytes_in, bytes_out = self._serve_keyed(
                    client_sock, head, remainder, refuse
                )
                log_port = 443 if log_host else 0
                if decision == "allow":
                    key_name = self._keys[log_host].secret
                return

            status, parse_reason, raw_host, port = _parse_connect_head(head)
            if status != 200:
                reason = parse_reason
                status_line = "405 Method Not Allowed" if status == 405 else "400 Bad Request"
                refuse(status_line, reason)
                return

            log_host = _normalize_log_host(raw_host)
            log_port = port

            allowed, deny_reason = self._policy.allows(raw_host, port)
            if not allowed:
                reason = deny_reason
                refuse("403 Forbidden", reason)
                return

            norm_host = _normalize_host(raw_host)
            if not self._try_acquire_tunnel():
                reason = "too many open tunnels"
                refuse("503 Service Unavailable", reason)
                return
            tunnel_acquired = True

            try:
                addrs = addresses(norm_host, port, resolve=self._resolve)
            except EgressError as exc:
                reason = str(exc)
                if reason in _DNS_UNREACHABLE_REASONS:
                    refuse("502 Bad Gateway", reason)
                else:
                    refuse("403 Forbidden", reason)
                return

            upstream_sock, conn_reason = self._connect_upstream(addrs, port)
            if upstream_sock is None:
                reason = conn_reason
                refuse("502 Bad Gateway", reason)
                return

            try:
                client_sock.settimeout(self._limits.head_s)
                client_sock.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            except OSError:
                reason = "client disconnected"
                return

            tunnel_start = time.monotonic()
            if port == 443:
                first_bytes, tls_reason = _read_tls_first_bytes(
                    client_sock, remainder, self._limits.head_s
                )
                if first_bytes is None:
                    reason = tls_reason
                    return
                named = server_name(first_bytes)
                if named is None:  # left out, split over records, or too long to read: not something to guess about
                    reason = "the connection did not name its site"
                    return
                if not same_site(norm_host, named):
                    reason = "the connection named another site"
                    return
                initial_c2u = first_bytes
            else:
                initial_c2u = remainder

            decision = "allow"
            bytes_in, bytes_out, reason = self._relay(
                client_sock, upstream_sock, initial_c2u, tunnel_start
            )
        finally:
            if decision == "deny" and not counted:
                self._record_refusal()
            if tunnel_acquired:
                self._release_tunnel()
            self._unregister_socket(client_sock)
            _shutdown_and_close(client_sock)
            if upstream_sock is not None:
                self._unregister_socket(upstream_sock)
                _shutdown_and_close(upstream_sock)
            self._emit_log(
                host=log_host,
                port=log_port,
                decision=decision,
                reason=reason,
                bytes_in=bytes_in,
                bytes_out=bytes_out,
                start_t=start_t,
                key=key_name,
            )
            with self._lock:
                self._threads.discard(current)

    def _serve_keyed(
        self, client_sock: socket.socket, head: bytes, remainder: bytes, refuse: Callable[[str, str], None]
    ) -> tuple[str, str, str, int, int]:
        """One plain request for a site with a key: sent on over https with the key added."""

        def no(status_line: str, why: str, host: str = "") -> tuple[str, str, str, int, int]:
            refuse(status_line, why)
            return "deny", why, host, 0, 0

        try:
            asked = egress_keys.request(head, self._keys)
        except egress_keys.BadRequest as exc:
            return no(exc.status, exc.reason)
        host = asked.key.host
        allowed, why = self._policy.allows(host, 443)
        if not allowed:
            return no("403 Forbidden", why, host)
        if asked.body_bytes > self._limits.bytes_each or len(remainder) > asked.body_bytes:
            return no("413 Content Too Large", "the request's body does not fit its length or the limit", host)
        if not self._try_acquire_tunnel():
            return no("503 Service Unavailable", "too many open tunnels", host)
        upstream: socket.socket | None = None
        sent = got = 0
        deadline = time.monotonic() + self._limits.total_s

        def wait(sock: socket.socket) -> None:
            left = min(self._limits.idle_s, deadline - time.monotonic())
            if left <= 0 or self._stopped:
                raise TimeoutError
            sock.settimeout(left)

        try:
            try:
                addrs = addresses(host, 443, resolve=self._resolve)
            except EgressError as exc:
                return no("502 Bad Gateway" if str(exc) in _DNS_UNREACHABLE_REASONS else "403 Forbidden", str(exc), host)
            plain, why = self._connect_upstream(addrs, 443)
            if plain is None:
                return no("502 Bad Gateway", why, host)
            upstream = plain
            try:
                wait(plain)
                context = self._tls if self._tls is not None else ssl.create_default_context()
                upstream = context.wrap_socket(plain, server_hostname=host)
            except (OSError, ValueError):  # an SSLError is an OSError; its text may quote the certificate
                return no("502 Bad Gateway", "the site could not be reached securely", host)
            self._unregister_socket(plain)
            if not self._register_socket(upstream):
                return no("502 Bad Gateway", "proxy stopped", host)
            body_left = asked.body_bytes
            try:
                wait(upstream)
                upstream.sendall(asked.head)
                chunk = remainder
                while body_left > 0:
                    if not chunk:
                        wait(client_sock)
                        chunk = client_sock.recv(min(body_left, _COPY_CHUNK_BYTES))
                        if not chunk:
                            return "deny", "client disconnected", host, got, sent
                    wait(upstream)
                    upstream.sendall(chunk)
                    body_left -= len(chunk)
                    sent += len(chunk)
                    if not self._count(0, len(chunk)):
                        return "deny", "bytes_all limit", host, got, sent
                    chunk = b""
                scrub = egress_keys.Scrub(asked.key)
                ending = "allow", "", host
                top: bytes | None = b""
                while True:
                    wait(upstream)
                    chunk = upstream.recv(_COPY_CHUNK_BYTES)
                    if top is not None:  # the answer's head is read whole before any of it is passed on
                        top += chunk
                        if chunk and b"\r\n\r\n" not in top:
                            if len(top) > _COPY_CHUNK_BYTES:
                                refuse("502 Bad Gateway", "the site's answer could not be read")
                                return "deny", "answer head too large", host, len(top), sent
                            continue
                        if egress_keys.packed(top.split(b"\r\n\r\n", 1)[0]):
                            refuse("502 Bad Gateway", "the site answered compressed, so it could not be checked for the key")
                            return "deny", "compressed answer", host, len(top), sent
                        chunk, top, ended = top, None, not chunk
                        if ended:
                            client_sock.sendall(scrub.feed(chunk, end=True))
                            return *ending, len(chunk), sent
                    out = scrub.feed(chunk, end=not chunk)
                    got += len(chunk)
                    if not self._count(len(chunk), 0) or got > self._limits.bytes_each:
                        ending = "allow", "bytes limit", host
                        break
                    if out:
                        wait(client_sock)
                        client_sock.sendall(out)
                    if not chunk:
                        break
                return *ending, got, sent
            except TimeoutError:
                return "allow", "timed out", host, got, sent
            except OSError:
                return "allow", "connection ended", host, got, sent
        finally:
            self._release_tunnel()
            if upstream is not None:
                self._unregister_socket(upstream)
                _shutdown_and_close(upstream)

    def _count(self, bytes_in: int, bytes_out: int) -> bool:
        """Add to the run's totals; False once they are used up."""
        with self._lock:
            self._bytes_in += bytes_in
            self._bytes_out += bytes_out
            return self._bytes_in + self._bytes_out <= self._limits.bytes_all

    def _connect_upstream(self, addrs: list[str], port: int) -> tuple[socket.socket | None, str]:
        last_err: OSError | None = None
        for addr in addrs:
            if self._stopped:
                return None, "proxy stopped"
            try:
                sock = self._connect(addr, port, self._limits.connect_s)
            except OSError as exc:
                last_err = exc
                continue
            if not self._register_socket(sock):
                _close_sock(sock)
                return None, "proxy stopped"
            return sock, ""
        detail = str(last_err) if last_err is not None else "no reachable address"
        return None, f"upstream unreachable: {detail}"

    def _relay(
        self,
        client_sock: socket.socket,
        upstream_sock: socket.socket,
        initial_c2u: bytes,
        tunnel_start: float,
    ) -> tuple[int, int, str]:
        with self._lock:
            total_bytes = self._bytes_in + self._bytes_out
        if self._limits.bytes_each <= 0:
            return 0, 0, "bytes_each limit"
        if total_bytes >= self._limits.bytes_all:
            return 0, 0, "bytes_all limit"

        client_sock.setblocking(False)
        upstream_sock.setblocking(False)

        c2u_buf = bytearray(initial_c2u)
        u2c_buf = bytearray()
        c2u_eof = False
        u2c_eof = False
        u_shutdown_wr = False
        c_shutdown_wr = False
        bytes_in = 0
        bytes_out = 0
        conn_bytes = 0
        tunnel_deadline = tunnel_start + self._limits.total_s
        last_activity = time.monotonic()
        end_reason = ""

        with selectors.DefaultSelector() as sel:
            with self._lock:
                pipe_r = self._stop_pipe_r
                if self._stopped or pipe_r is None:
                    return 0, 0, "proxy stopped"
                sel.register(pipe_r, selectors.EVENT_READ)

            client_registered = 0
            upstream_registered = 0

            while True:
                if self._stopped:
                    end_reason = "proxy stopped"
                    break

                if c2u_eof and not c2u_buf and not u_shutdown_wr:
                    _shutdown_wr(upstream_sock)
                    u_shutdown_wr = True
                if u2c_eof and not u2c_buf and not c_shutdown_wr:
                    _shutdown_wr(client_sock)
                    c_shutdown_wr = True
                if c2u_eof and not c2u_buf and u2c_eof and not u2c_buf:
                    break

                buffered = len(c2u_buf) + len(u2c_buf)
                with self._lock:
                    total_bytes = self._bytes_in + self._bytes_out
                over_each = conn_bytes >= self._limits.bytes_each
                over_all = total_bytes >= self._limits.bytes_all
                if (over_each or over_all) and not c2u_buf and not u2c_buf:
                    end_reason = "bytes_each limit" if over_each else "bytes_all limit"
                    break

                can_read = (
                    not over_each
                    and not over_all
                    and (conn_bytes + buffered) < self._limits.bytes_each
                    and (total_bytes + buffered) < self._limits.bytes_all
                )

                want_client = 0
                if can_read and not c2u_eof and len(c2u_buf) < _COPY_CHUNK_BYTES:
                    want_client |= selectors.EVENT_READ
                if u2c_buf:
                    want_client |= selectors.EVENT_WRITE

                want_upstream = 0
                if can_read and not u2c_eof and len(u2c_buf) < _COPY_CHUNK_BYTES:
                    want_upstream |= selectors.EVENT_READ
                if c2u_buf:
                    want_upstream |= selectors.EVENT_WRITE

                if want_client != client_registered:
                    if client_registered == 0 and want_client != 0:
                        sel.register(client_sock, want_client)
                    elif want_client == 0 and client_registered != 0:
                        sel.unregister(client_sock)
                    else:
                        sel.modify(client_sock, want_client)
                    client_registered = want_client

                if want_upstream != upstream_registered:
                    if upstream_registered == 0 and want_upstream != 0:
                        sel.register(upstream_sock, want_upstream)
                    elif want_upstream == 0 and upstream_registered != 0:
                        sel.unregister(upstream_sock)
                    else:
                        sel.modify(upstream_sock, want_upstream)
                    upstream_registered = want_upstream

                now = time.monotonic()
                idle_left = (last_activity + self._limits.idle_s) - now
                total_left = tunnel_deadline - now
                wait_s = min(idle_left, total_left)
                if wait_s <= 0:
                    end_reason = "total_s limit" if total_left <= 0 else "idle_s limit"
                    break

                try:
                    events = sel.select(timeout=wait_s)
                except OSError:
                    break
                if not events:
                    continue

                aborted = False
                for key, mask in events:
                    if key.fileobj == pipe_r:
                        end_reason = "proxy stopped"
                        aborted = True
                        break

                    if key.fileobj is client_sock:
                        if mask & selectors.EVENT_READ:
                            chunk, hit_eof, err = self._read_chunk(
                                client_sock, conn_bytes, len(c2u_buf) + len(u2c_buf)
                            )
                            if err:
                                aborted = True
                                break
                            if hit_eof:
                                c2u_eof = True
                            elif chunk:
                                c2u_buf.extend(chunk)
                                last_activity = time.monotonic()
                        if (mask & selectors.EVENT_WRITE) and u2c_buf:
                            sent, err = self._write_chunk(client_sock, u2c_buf)
                            if err:
                                aborted = True
                                break
                            if sent > 0:
                                bytes_in += sent
                                conn_bytes += sent
                                self._add_bytes(bytes_in=sent, bytes_out=0)
                                last_activity = time.monotonic()
                    elif key.fileobj is upstream_sock:
                        if mask & selectors.EVENT_READ:
                            chunk, hit_eof, err = self._read_chunk(
                                upstream_sock, conn_bytes, len(c2u_buf) + len(u2c_buf)
                            )
                            if err:
                                aborted = True
                                break
                            if hit_eof:
                                u2c_eof = True
                            elif chunk:
                                u2c_buf.extend(chunk)
                                last_activity = time.monotonic()
                        if (mask & selectors.EVENT_WRITE) and c2u_buf:
                            sent, err = self._write_chunk(upstream_sock, c2u_buf)
                            if err:
                                aborted = True
                                break
                            if sent > 0:
                                bytes_out += sent
                                conn_bytes += sent
                                self._add_bytes(bytes_in=0, bytes_out=sent)
                                last_activity = time.monotonic()

                if aborted:
                    break

        return bytes_in, bytes_out, end_reason

    def _read_chunk(
        self, sock: socket.socket, conn_bytes: int, buffered: int
    ) -> tuple[bytes, bool, bool]:
        with self._lock:
            total_bytes = self._bytes_in + self._bytes_out
        rem_each = self._limits.bytes_each - conn_bytes - buffered
        rem_all = self._limits.bytes_all - total_bytes - buffered
        if rem_each <= 0 or rem_all <= 0:
            return b"", False, False
        cap = min(_COPY_CHUNK_BYTES, rem_each, rem_all)
        try:
            data = sock.recv(cap)
        except BlockingIOError:
            return b"", False, False
        except OSError:
            return b"", False, True
        if not data:
            return b"", True, False
        return data, False, False

    def _write_chunk(self, sock: socket.socket, buf: bytearray) -> tuple[int, bool]:
        try:
            sent = sock.send(buf)
        except BlockingIOError:
            return 0, False
        except OSError:
            return 0, True
        if sent > 0:
            del buf[:sent]
        return sent, False

    def _add_bytes(self, *, bytes_in: int, bytes_out: int) -> None:
        with self._lock:
            self._bytes_in += bytes_in
            self._bytes_out += bytes_out
