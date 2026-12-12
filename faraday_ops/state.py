"""The agent's pulse: the one thing the HUD is allowed to hear.

`ui/cli_hud/nebula_hud.py` is a pure renderer - a frame is a function of the
clock, the mood and the seed - so nothing in it may block on the agent. This
module is the writing half: one JSON line over a Unix socket, sent by whatever
drives Faraday and read by the HUD.

The HUD binds the socket and the agent connects to it. That direction is what
makes a stopped HUD free: the connect fails inside 100 ms and `publish()`
returns False. There is no queue, because a mood that arrives late is worse than
no mood at all.

The mood is decoration, never state. Nothing here is recorded, nothing is
authoritative, and a publish that fails is not an error worth logging - a HUD
that is not running is the normal case on a headless tick.
"""
from __future__ import annotations

import json
import os
import socket
from typing import Union
from dataclasses import asdict, dataclass
from pathlib import Path

from faraday_ops import sockpath

SOCKET_ENV = "FARADAY_HUD_SOCKET"
SOCKET_NAME = "nebula.sock"
DEFAULT_TIMEOUT_S = 0.1
TRANSPORT_ENV = "FARADAY_EYE_TRANSPORT"
EYE_FILE = "eye.json"
TCP_HOST = "127.0.0.1"

# ("unix", path) on POSIX; ("tcp", host, port, token) on Windows.
Endpoint = Union[tuple[str, str], tuple[str, str, int, str]]


@dataclass
class NebulaState:
    """What one pulse carries. Every field is optional to the renderer."""

    mood: str = "idle"
    source: str = "console"
    reasoning_step: str = ""
    system_temp: float = 0.0
    vram_usage: float = 0.0
    is_verifying: bool = False
    # Which face the eye draws (nebula, sparky, vesper). A pulse that sets it carries no mood.
    persona: str = ""


def default_socket() -> str:
    """A per-user socket in a private directory, never a shared `/tmp` name.

    A predictable world-writable path can be pre-created or replaced by another
    local user. `$XDG_RUNTIME_DIR` is already private to the user; the fallback
    under the home directory is created with mode 700.
    """
    runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if runtime:
        parent = Path(runtime) / "faraday"
    else:
        # cron and ssh often lack XDG_RUNTIME_DIR; the login's runtime dir is
        # still there, so the publisher and the desktop HUD agree on one path.
        login = _login_runtime_dir()
        parent = login / "faraday" if login else Path.home() / ".faraday" / "run"
    try:
        if not parent.is_dir():
            parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if parent.stat().st_mode & 0o077:
            os.chmod(parent, 0o700)
    except OSError:
        # Publishing is decoration: an unwritable home only means no HUD.
        pass
    return str(parent / SOCKET_NAME)


def _login_runtime_dir() -> Path | None:
    """/run/user/<uid> when it exists and belongs to this user."""
    if not hasattr(os, "getuid"):
        return None
    candidate = Path("/run/user") / str(os.getuid())
    try:
        if candidate.is_dir() and candidate.stat().st_uid == os.getuid():
            return candidate
    except OSError:
        return None
    return None


def socket_path(path: str | os.PathLike[str] | None = None) -> str:
    """Where the HUD listens: an explicit path, then the env, then the default."""
    chosen = path or os.environ.get(SOCKET_ENV) or default_socket()
    return str(sockpath.fit(chosen))


def use_tcp() -> bool:
    """TCP on Windows (no AF_UNIX there in practice), or when forced by env."""
    return os.name == "nt" or os.environ.get(TRANSPORT_ENV, "").lower() == "tcp"


def eye_file() -> Path:
    """Where the listener advertises its TCP port and token (per user)."""
    return Path.home() / ".faraday" / "run" / EYE_FILE


def endpoint(path: str | os.PathLike[str] | None = None) -> Endpoint | None:
    """Where publishers connect. None when a TCP listener has not advertised."""
    if not use_tcp():
        return ("unix", socket_path(path))
    try:
        info = json.loads(eye_file().read_text(encoding="utf-8"))
        return ("tcp", TCP_HOST, int(info["port"]), str(info["token"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def publish(
    mood: str | None = None,
    *,
    source: str = "console",
     
    path: str | os.PathLike[str] | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    state: NebulaState | None = None,
    **fields: object,
) -> bool:
    """Send one pulse. False means no HUD was listening, which is not an error.

    A field that is not part of `NebulaState` is ignored rather than invented
    into the payload, so a caller cannot make the socket carry something the
    renderer will not understand.
    """
    try:
        pulse = asdict(state or NebulaState())
        if mood:
            pulse["mood"] = mood
        if source != "console" or not state:
            pulse["source"] = source
        for key, value in fields.items():
            if key in pulse and key != "source":
                pulse[key] = value
        if fields.get("persona"):
            pulse.pop("mood", None)  # choosing a face must not report a mood
        target = endpoint(path)
        if target is None:
            return False
        if target[0] == "tcp":
            pulse["token"] = target[3]
            client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            address: object = (target[1], target[2])
        else:
            if not hasattr(socket, "AF_UNIX"):  # pragma: no cover
                return False
            client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            address = target[1]
        line = json.dumps(pulse, separators=(",", ":")) + "\n"
        with client:
            client.settimeout(timeout_s)
            client.connect(address)
            client.sendall(line.encode("utf-8"))
    except (OSError, ValueError, TypeError):
        # Missing socket, refused connection, a full buffer, or a stale path:
        # all of them mean "nobody is watching", and none of them is fatal.
        return False
    return True
