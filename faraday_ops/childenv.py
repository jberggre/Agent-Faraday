"""The environment a helper child gets when it is not a provider.

`entry.hydrate` copies every key in the secrets file into this process's
environment, so the console holds every provider's credential. A provider run
gets `offload.child_env` (its own allowlist, a recorded decision). Other children, the eye
and owner hooks, need a desktop session and a PATH, not those keys, so they get
this: a fixed allowlist plus non-secret `FARADAY_*` settings, with every name
the secrets file supplied removed.
"""
from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping

# Names `entry.hydrate` added from the secrets file in this process.
HYDRATED: set[str] = set()

ALLOW = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "LANG",
        "LANGUAGE",
        "LC_ALL",
        "LC_CTYPE",
        "TZ",
        "TMPDIR",
        "TEMP",
        "TMP",
        "TERM",
        "COLORTERM",
        "TERM_PROGRAM",
        "TERM_PROGRAM_VERSION",
        "NO_COLOR",
        "FORCE_COLOR",
        "SYSTEMROOT",
        "APPDATA",
        "LOCALAPPDATA",
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "XAUTHORITY",
        "WINDOWID",
        "DBUS_SESSION_BUS_ADDRESS",
        "GDK_BACKEND",
        "GDK_SCALE",
        "QT_QPA_PLATFORM",
        "SSH_CONNECTION",
        "SSH_CLIENT",
        "SSH_TTY",
        "PYTHONPATH",
        "VIRTUAL_ENV",
        "PWD",
    }
)
ALLOW_PREFIXES = ("XDG_", "KITTY_", "FARADAY_")
# A name that looks like a credential is dropped even under an allowed prefix
# (`FARADAY_TELEGRAM_TOKEN`).
SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSW|API_?KEY|_KEY$|CHAT_ID|CREDENTIAL|AUTH", re.I)


def scrubbed(
    source: Mapping[str, str] | None = None, *, extra: Iterable[str] = ()
) -> dict[str, str]:
    """An allowlisted copy of `source` (default `os.environ`) without secrets."""
    env = os.environ if source is None else source
    wanted = ALLOW | set(extra)
    out: dict[str, str] = {}
    for key, value in env.items():
        if key in HYDRATED:
            continue
        if key in wanted:
            out[key] = value
        elif key.startswith(ALLOW_PREFIXES) and not SECRET_NAME.search(key):
            out[key] = value
    return out
