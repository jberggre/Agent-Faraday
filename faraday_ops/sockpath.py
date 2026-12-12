"""Keep local AF_UNIX socket paths inside the macOS length limit."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

MAX_BYTES = 100
SOCKET_DIR_ENV = "FARADAY_SOCKET_DIR"


class SocketPathError(ValueError):
    """A socket path cannot be made short enough or its folder is unsafe."""


def _current_uid() -> int:
    getuid = getattr(os, "getuid", None)
    return int(getuid()) if getuid is not None else 0


def socket_dir() -> Path:
    """The private fallback folder for sockets that do not fit where they live."""
    raw = os.environ.get(SOCKET_DIR_ENV, "").strip()
    folder = Path(raw) if raw else Path(f"/tmp/faraday-{_current_uid()}")
    if not folder.exists():
        try:
            folder.mkdir(parents=True, mode=0o700)
            folder.chmod(0o700)
        except OSError as exc:
            raise SocketPathError(f"cannot create {folder}: {exc}") from exc
    try:
        info = folder.stat()
    except OSError as exc:
        raise SocketPathError(f"cannot inspect {folder}: {exc}") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise SocketPathError(f"{folder} is not a directory")
    if info.st_uid != _current_uid():
        raise SocketPathError(f"{folder} is not owned by this user")
    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise SocketPathError(f"{folder} is group or world writable")
    return folder.resolve()  # /tmp is a link on macOS


def fit(path: str | os.PathLike[str]) -> Path:
    """Return `path` unchanged, or a short stable name in `socket_dir()`."""
    candidate = Path(path)
    if len(os.fsencode(str(candidate))) <= MAX_BYTES:
        return candidate
    parent = candidate.parent.resolve()
    digest = hashlib.sha256(str(parent).encode("utf-8")).hexdigest()[:12]
    fitted = socket_dir() / f"{digest}-{candidate.name}"
    if len(os.fsencode(str(fitted))) > MAX_BYTES:
        raise SocketPathError(
            f"fitted socket path {fitted} is still over {MAX_BYTES} bytes"
        )
    return fitted
