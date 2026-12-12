"""The dashboard's local IPC: length-framed JSON on a private unix socket.

The prototype this replaces read one unbounded `recv(1 MiB)` from
`/tmp/faraday_harness.sock`, parsed whatever arrived, and trusted whoever
connected. Three things are fixed here:

* the socket lives under `~/.faraday/state/` with mode 0600, not in `/tmp`;
* frames are length-prefixed, so a partial write is a retry rather than a
  truncated JSON document or a desynchronised stream;
* the server checks `SO_PEERCRED` and refuses a client that is not this user.

A missing listener is not an error: the REPL publishes best-effort, and a closed
dashboard must never stop the work it was watching.
"""
from __future__ import annotations

import json
import os
import socket
import struct
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .. import paths
from faraday_ops import sockpath

HEADER = struct.Struct("!I")
MAX_FRAME = 4 * 1024 * 1024
CONNECT_TIMEOUT_S = 0.25


class IpcError(RuntimeError):
    """A frame is oversized, malformed, or from a client we do not trust."""


def encode(payload: dict[str, Any]) -> bytes:
    body = json.dumps(payload, default=str).encode("utf-8")
    if len(body) > MAX_FRAME:
        raise IpcError(f"frame is {len(body)} bytes; the limit is {MAX_FRAME}")
    return HEADER.pack(len(body)) + body


def _recv_exact(conn: socket.socket, size: int) -> bytes | None:
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = conn.recv(remaining)
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_frame(conn: socket.socket) -> dict[str, Any] | None:
    """One frame, or None at a clean end of stream."""
    header = _recv_exact(conn, HEADER.size)
    if header is None:
        return None
    (size,) = HEADER.unpack(header)
    if size == 0 or size > MAX_FRAME:
        raise IpcError(f"refusing a {size}-byte frame")
    body = _recv_exact(conn, size)
    if body is None:
        return None
    try:
        parsed = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IpcError(f"malformed frame: {exc}") from exc
    if not isinstance(parsed, dict):
        raise IpcError("a frame must be a JSON object")
    return parsed


def peer_uid(conn: socket.socket) -> int | None:
    """The uid of the process on the other end, where the platform exposes it."""
    if not hasattr(socket, "SO_PEERCRED"):  # pragma: no cover - non-Linux
        return None
    try:
        credentials = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    except OSError:
        return None
    _pid, uid, _gid = struct.unpack("3i", credentials)
    return uid


def _prepare(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    return path


def _accepts(path: Path) -> bool:
    """True when something is listening on the Unix socket at `path`."""
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(CONNECT_TIMEOUT_S)
    try:
        probe.connect(str(path))
    except OSError:
        return False
    finally:
        probe.close()
    return True


def _inode(path: Path) -> tuple[int, int, int] | None:
    """Identity of the file at `path`. ctime is included because tmpfs reuses
    an inode number as soon as the old file is unlinked."""
    try:
        info = os.stat(path, follow_symlinks=False)
    except OSError:
        return None
    return (info.st_dev, info.st_ino, info.st_ctime_ns)


class Publisher:
    """Best-effort push of one snapshot. Never raises for a closed dashboard."""

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        self.path = sockpath.fit(Path(path) if path else paths.socket_path())

    def publish(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.path.exists():
            return {"published": False, "reason": "no dashboard is listening"}
        frame = encode(payload)
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(CONNECT_TIMEOUT_S)
        try:
            client.connect(str(self.path))
            client.sendall(frame)
            return {"published": True, "bytes": len(frame), "path": str(self.path)}
        except OSError as exc:
            return {"published": False, "reason": f"{type(exc).__name__}: {exc}"}
        finally:
            client.close()


class Listener:
    """Serve snapshots until stopped.

    `on_state` runs on the serving thread; the dashboard hands it to Textual with
    `call_from_thread`, and the tests hand it a list's `append`.
    """

    def __init__(
        self,
        on_state: Callable[[dict[str, Any]], None],
        *,
        path: str | os.PathLike[str] | None = None,
        expected_uid: int | None = None,
    ) -> None:
        self.path = _prepare(
            sockpath.fit(Path(path) if path else paths.socket_path())
        )
        self.on_state = on_state
        self.expected_uid = os.getuid() if expected_uid is None else expected_uid
        self._server: socket.socket | None = None
        self._stop = threading.Event()
        self._inode: tuple[int, int, int] | None = None
        self.refusals = 0

    def bind(self) -> Path:
        """Bind the socket. A live socket belongs to another dashboard: refuse it."""
        if self.path.is_socket():
            if _accepts(self.path):
                raise IpcError(f"another dashboard is listening on {self.path}")
            self.path.unlink(missing_ok=True)  # stale: left by a crash
        elif self.path.exists():
            raise IpcError(f"refusing to replace non-socket {self.path}")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(self.path))
        try:
            self.path.chmod(0o600)
        except OSError:
            pass
        self._inode = _inode(self.path)
        server.listen(4)
        server.settimeout(0.5)
        self._server = server
        return self.path

    def serve_forever(self) -> None:
        if self._server is None:
            self.bind()
        assert self._server is not None
        while not self._stop.is_set():
            try:
                conn, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with conn:
                uid = peer_uid(conn)
                if uid is not None and uid != self.expected_uid:
                    self.refusals += 1
                    continue
                conn.settimeout(5.0)
                while not self._stop.is_set():
                    try:
                        frame = read_frame(conn)
                    except (IpcError, OSError):
                        break
                    if frame is None:
                        break
                    self.on_state(frame)
        self.close()

    def stop(self) -> None:
        self._stop.set()
        if self._server is not None:
            try:
                self._server.close()
            except OSError:
                pass
            self._server = None

    def close(self) -> None:
        self.stop()
        # Unlink only the socket this listener created: if another instance has
        # since replaced it, the path is theirs.
        # stop() has closed our listener, so anything that still accepts on the
        # path is another dashboard.
        if (
            self._inode is not None
            and _inode(self.path) == self._inode
            and not _accepts(self.path)
        ):
            try:
                self.path.unlink()
            except OSError:
                pass
        self._inode = None
