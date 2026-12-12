"""The eye's end of the pulse bus: a non-blocking listener feeding the mood board.

Publishers (`state.publish`) connect, send one JSON object and hang up. The eye
calls `poll()` once per frame; it accepts every pending connection, reads each
one and never waits on a slow peer for more than a few milliseconds.

POSIX: a unix socket in a private (700) directory, peer uid checked with
`SO_PEERCRED` where the platform has it. Windows (or `FARADAY_EYE_TRANSPORT=tcp`):
`127.0.0.1` on an OS-chosen port, advertised with a random token in
`~/.faraday/run/eye.json` (mode 600); a pulse without the token is ignored.

Anything malformed, oversized (> 4096 bytes) or from the wrong peer is dropped
silently: the mood is decoration, and a bad pulse is not worth an error.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import socket
import stat
import struct
import time
from pathlib import Path

from faraday_ops import state
from faraday_ops import sockpath
from faraday_ops.eye_mood import MoodBoard

MAX_PULSE_BYTES = 4096
MAX_PENDING = 16
PENDING_TTL_S = 1.0
MAX_SOURCE_LEN = 64


def _accepts(path: str) -> bool:
    """True when something is listening on the Unix socket at `path`."""
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(0.5)
    try:
        probe.connect(path)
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


class PulseListener:
    def __init__(self, board: MoodBoard, endpoint: state.Endpoint | None = None) -> None:
        self.board = board
        self._endpoint = endpoint
        self._server: socket.socket | None = None
        self._token = ""
        self._cleanup: list[tuple[Path, tuple[int, int, int] | None]] = []
        self._pending: list[list] = []

    @property
    def endpoint(self) -> state.Endpoint | None:
        return self._endpoint

    def start(self) -> bool:
        """Bind and listen. False (never an exception) when that is impossible."""
        if self._server is not None:
            return True
        try:
            if self._endpoint is None:
                self._endpoint = (
                    ("tcp", state.TCP_HOST, 0, "") if state.use_tcp()
                    else ("unix", str(sockpath.fit(state.socket_path())))
                )
            if self._endpoint[0] == "tcp":
                self._start_tcp()
            else:
                self._start_unix(str(self._endpoint[1]))
            assert self._server is not None
            self._server.setblocking(False)
        except (OSError, AssertionError):
            self.close()
            return False
        return True

    def _start_unix(self, path: str) -> None:
        parent = Path(path).parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            if stat.S_ISSOCK(os.stat(path, follow_symlinks=False).st_mode):
                if _accepts(path):
                    # A live eye owns it; unlinking would leave that one deaf.
                    raise OSError(f"another eye is listening on {path}")
                os.unlink(path)  # stale: left by a crash
            else:
                raise OSError(f"{path} exists and is not a socket")
        except FileNotFoundError:
            pass
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            server.bind(path)
            os.chmod(path, 0o600)
            server.listen(16)
        except OSError:
            server.close()
            raise
        self._server = server
        self._cleanup.append((Path(path), _inode(Path(path))))

    def _start_tcp(self) -> None:
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            server.bind((state.TCP_HOST, 0))
            server.listen(16)
            port = server.getsockname()[1]
            self._token = secrets.token_hex(16)
            info = state.eye_file()
            info.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Written to a fresh inode and renamed into place, so close() can
            # tell this file from a successor's.
            staging = info.with_name(f".{info.name}.{os.getpid()}.tmp")
            fd = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"port": port, "token": self._token}, handle)
            os.chmod(staging, 0o600)
            os.replace(staging, info)
        except OSError:
            server.close()
            raise
        self._server = server
        self._endpoint = ("tcp", state.TCP_HOST, port, self._token)
        self._cleanup.append((info, _inode(info)))

    def poll(self) -> None:
        """Accept and record pending pulses; never waits on any peer.

        At most MAX_PENDING connections are held. Each is read with
        non-blocking recvs and kept across polls until its line completes, so a
        pulse split across packets still lands, while a silent peer costs
        nothing and is dropped after PENDING_TTL_S.
        """
        server = self._server
        if server is None:
            return
        for _ in range(MAX_PENDING):
            try:
                conn, _addr = server.accept()
            except OSError:  # BlockingIOError: nothing pending
                break
            if not self._peer_ok(conn):
                conn.close()
                continue
            if len(self._pending) >= MAX_PENDING:
                # Evict the oldest so silent peers cannot starve real ones.
                self._pending.pop(0)[0].close()
            conn.setblocking(False)
            self._pending.append([conn, b"", time.monotonic()])
        now = time.monotonic()
        keep: list[list] = []
        for entry in self._pending:
            conn, buf, born = entry
            done = False
            try:
                while True:
                    chunk = conn.recv(MAX_PULSE_BYTES + 1 - len(buf))
                    if not chunk:  # EOF: the publisher hung up
                        done = True
                        break
                    buf += chunk
                    if b"\n" in buf:
                        buf = buf.split(b"\n", 1)[0]
                        done = True
                        break
                    if len(buf) > MAX_PULSE_BYTES:
                        buf = b""
                        done = True
                        break
            except (BlockingIOError, InterruptedError):
                pass
            except OSError:
                done, buf = True, b""
            if done:
                conn.close()
                if 0 < len(buf) <= MAX_PULSE_BYTES:
                    try:
                        self._record(buf)
                    except (OSError, ValueError, TypeError):
                        pass  # a malformed pulse is dropped; the eye keeps listening
            elif now - born > PENDING_TTL_S:
                conn.close()
            else:
                entry[1] = buf
                keep.append(entry)
        self._pending = keep

    def _record(self, data: bytes) -> None:
        obj = json.loads(data.decode("utf-8"))
        if not isinstance(obj, dict):
            return
        token = obj.get("token")
        # Compare bytes: compare_digest refuses a str with non-ASCII characters.
        if self._token and not (
            isinstance(token, str)
            and hmac.compare_digest(
                token.encode("utf-8", "surrogatepass"), self._token.encode("utf-8")
            )
        ):
            return
        self.board.set_persona(obj.get("persona"))
        mood = obj.get("mood")
        source = obj.get("source", "console")
        if not isinstance(mood, str) or not isinstance(source, str):
            return
        self.board.report(source[:MAX_SOURCE_LEN] or "console", mood)

    @staticmethod
    def _peer_ok(conn: socket.socket) -> bool:
        opt = getattr(socket, "SO_PEERCRED", None)
        if opt is None or conn.family != getattr(socket, "AF_UNIX", None):
            return True
        try:
            creds = conn.getsockopt(socket.SOL_SOCKET, opt, struct.calcsize("3i"))
            _pid, uid, _gid = struct.unpack("3i", creds)
        except (OSError, struct.error):
            return False
        return uid == os.getuid()

    def close(self) -> None:
        for entry in self._pending:
            entry[0].close()
        self._pending = []
        if self._server is not None:
            self._server.close()
            self._server = None
        for path, ours in self._cleanup:
            # Only what this listener created: a successor may own the path now.
            if ours is None or _inode(path) != ours:
                continue
            # Our server is closed above, so a socket that still accepts is a
            # successor's.
            if path.is_socket() and _accepts(str(path)):
                continue
            try:
                path.unlink()
            except OSError:
                pass
        self._cleanup.clear()
