"""Where Faraday keeps machine-local state, in one place.

`~/.faraday` is the harness home the owner's specification names. Before this
module every path was assembled ad hoc, so a missing directory surfaced as
whichever `open()` failed first and tests could drift into the real home. One
resolver with an environment override makes the layout checkable, keeps the
suite in `tmp_path`, and lets `daemon doctor` report a directory it cannot
create instead of pretending it exists.

`FARADAY_HOME` wins over the default so a test or a second profile never shares
a lease, a socket or a stop marker with the live system.
"""

from __future__ import annotations

import os
from pathlib import Path

from faraday_ops import sockpath

HOME_ENV = "FARADAY_HOME"
CONTROL_SOCKET_ENV = "FARADAY_CONTROL_SOCKET"
CONTROL_TOKEN_ENV = "FARADAY_CONTROL_TOKEN"
DEFAULT_HOME = "~/.faraday"
SUBDIRS = (
    "state",
    "units",
    "logs",
    "memories",
    "skills",
    "venvs",
    "sessions",
    "plugins",
    "trash",
    "bench",
)
PRIVATE_MODE = 0o700


class PathError(RuntimeError):
    """The harness home cannot be created or is not a directory."""


def home(override: str | os.PathLike[str] | None = None) -> Path:
    if override:
        return Path(override).expanduser()
    raw = os.environ.get(HOME_ENV) or DEFAULT_HOME
    return Path(raw).expanduser()


def _make_private(path: Path) -> bool:
    """Create a directory, or leave an existing one exactly as it is.

    `mkdir(mode=...)` is filtered by umask, so a freshly created directory is
    chmodded once. An existing directory is never touched: re-chmodding the
    owner's 0755 `FARADAY_HOME` on every path lookup is a side effect, not a
    safety check.
    """
    if path.is_dir():
        return False
    path.mkdir(parents=True, exist_ok=True, mode=PRIVATE_MODE)
    try:
        path.chmod(PRIVATE_MODE)
    except OSError:
        return True
    return True


def ensure(override: str | os.PathLike[str] | None = None) -> dict[str, Path]:
    """Create the tree if it is absent and return every named directory."""
    root = home(override)
    try:
        _make_private(root)
    except OSError as exc:
        raise PathError(f"cannot create {root}: {exc}") from exc
    if not root.is_dir():
        raise PathError(f"{root} exists and is not a directory")
    out: dict[str, Path] = {"home": root}
    for name in SUBDIRS:
        target = root / name
        try:
            _make_private(target)
        except OSError as exc:
            raise PathError(f"cannot create {target}: {exc}") from exc
        out[name] = target
    return out


def subdir(name: str, override: str | os.PathLike[str] | None = None) -> Path:
    if name not in SUBDIRS:
        raise PathError(f"unknown harness subdirectory {name!r}")
    return ensure(override)[name]


def state_file(name: str, override: str | os.PathLike[str] | None = None) -> Path:
    return subdir("state", override) / name


def log_file(name: str, override: str | os.PathLike[str] | None = None) -> Path:
    return subdir("logs", override) / name


def socket_path(override: str | os.PathLike[str] | None = None) -> Path:
    """The dashboard socket, inside the private tree rather than `/tmp`.

    A world-writable `/tmp` name can be pre-created by another user, which is how
    a "dashboard" ends up connected to someone else's socket.
    """
    return sockpath.fit(state_file("harness.sock", override))


def _control_override(
    value: str | os.PathLike[str] | None, environment: str
) -> Path | None:
    raw = (
        str(value).strip()
        if value is not None
        else os.environ.get(environment, "").strip()
    )
    return Path(raw).expanduser() if raw else None


def control_socket_path(override: str | os.PathLike[str] | None = None) -> Path:
    """The local HTTP-over-UDS endpoint the Node admin proxies to.

    The service unit and the Node proxy share this environment override. An
    explicit argument still wins for tests and one-off runs.
    """
    return sockpath.fit(
        _control_override(override, CONTROL_SOCKET_ENV)
        or state_file("control.sock", override)
    )


def control_token_path(override: str | os.PathLike[str] | None = None) -> Path:
    """A per-user bearer token for that socket, never exposed to the browser."""
    return _control_override(override, CONTROL_TOKEN_ENV) or state_file(
        "control.token", override
    )


def control_audit_path(override: str | os.PathLike[str] | None = None) -> Path:
    return log_file("control-audit.jsonl", override)


def units_dir(override: str | os.PathLike[str] | None = None) -> Path:
    return subdir("units", override)


def workbench_db(override: str | os.PathLike[str] | None = None) -> Path:
    """The workbench index and run store; never a session transcript."""
    return state_file("workbench.db", override)


def workbench_plugins_dir(override: str | os.PathLike[str] | None = None) -> Path:
    return subdir("plugins", override)


def workbench_trash_dir(override: str | os.PathLike[str] | None = None) -> Path:
    return subdir("trash", override)


def sessions_dir(override: str | os.PathLike[str] | None = None) -> Path:
    return subdir("sessions", override)


def memories_dir(override: str | os.PathLike[str] | None = None) -> Path:
    return subdir("memories", override)


def skills_dir(override: str | os.PathLike[str] | None = None) -> Path:
    return subdir("skills", override)


def venv_dir(
    name: str = "trackd", override: str | os.PathLike[str] | None = None
) -> Path:
    return subdir("venvs", override) / name


def daemons_file(override: str | os.PathLike[str] | None = None) -> Path:
    return home(override) / "daemons.json"


def routing_file(override: str | os.PathLike[str] | None = None) -> Path:
    return home(override) / "routing.json"


def describe(override: str | os.PathLike[str] | None = None) -> dict[str, object]:
    """A reportable layout: what exists, what would be created, and where."""
    root = home(override)
    return {
        "home": str(root),
        "exists": root.is_dir(),
        "dirs": {
            name: {
                "path": str(root / name),
                "exists": (root / name).is_dir(),
            }
            for name in SUBDIRS
        },
    }
