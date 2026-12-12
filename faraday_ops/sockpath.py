"""Keep local AF_UNIX socket paths inside the macOS length limit."""

from __future__ import annotations

import hashlib
import os
import stat
import sys
from pathlib import Path

MAX_BYTES_LINUX = 107
MAX_BYTES_DARWIN = 103
SOCKET_DIR_ENV = "FARADAY_SOCKET_DIR"


def _max_bytes() -> int:
    """Return the platform-specific socket path limit."""
    if sys.platform == "darwin":
        return MAX_BYTES_DARWIN
    return MAX_BYTES_LINUX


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
        info = os.lstat(folder)
    except OSError as exc:
        raise SocketPathError(f"cannot inspect {folder}: {exc}") from exc
    if stat.S_ISLNK(info.st_mode):
        raise SocketPathError(f"{folder} is a symlink")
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
    limit = _max_bytes()
    if len(os.fsencode(str(candidate))) <= limit:
        return candidate
    parent = candidate.parent.resolve()
    digest = hashlib.sha256(str(parent).encode("utf-8")).hexdigest()[:12]
    # Build a short name: digest prefix + truncated original name
    base_name = candidate.name
    # Reserve space for: socket_dir path + "/" + digest + "-" + name + null terminator
    # We'll truncate the name to fit
    socket_dir_path = socket_dir()
    prefix = f"{digest}-"
    # Calculate how much space we have for the name
    # Format: <socket_dir>/<prefix><name>
    # We need: len(socket_dir) + 1 + len(prefix) + len(name) <= limit
    available_for_name = limit - len(os.fsencode(str(socket_dir_path))) - 1 - len(prefix)
    if available_for_name < 1:
        raise SocketPathError(
            f"socket_dir {socket_dir_path} is too long to fit any socket path"
        )
    # Truncate the name to fit
    name_bytes = os.fsencode(base_name)
    if len(name_bytes) > available_for_name:
        # Truncate and add extension if present
        truncated = name_bytes[:available_for_name]
        # Try to preserve extension if it fits
        if b"." in name_bytes:
            ext = name_bytes[name_bytes.rfind(b").") :]
            if len(ext) < available_for_name:
                truncated = name_bytes[: available_for_name - len(ext)] + ext
        base_name = os.fsdecode(truncated)
    fitted = socket_dir_path / f"{prefix}{base_name}"
    return fitted
