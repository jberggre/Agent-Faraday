"""Sign in to a helper from the App, and check that it answers.

Each helper (Gemini, Copilot, OpenCode, ...) signs in through its own program, in a
terminal, with the owner at the keyboard: Faraday never sees a password or token. The
App's "Open sign-in" button opens that terminal on the owner's desktop running the
configured program, and nothing else. "Check" then asks the helper one tiny question
in an empty folder; a reply clears the helper's "needs sign-in" mark.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Mapping
from typing import Any

from .. import offload

# Terminal programs, most specific first, and how each is told what to run.
TERMINALS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("gnome-terminal", ("--",)),
    ("ptyxis", ("--",)),
    ("kgx", ("--",)),
    ("konsole", ("-e",)),
    ("xfce4-terminal", ("-x",)),
    ("kitty", ()),
    ("x-terminal-emulator", ("-e",)),
)
# Only what a terminal needs to open on the owner's desktop.
_DESKTOP_ENV = ("DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "HOME", "PATH", "LANG", "USER")
CHECK_PROMPT = "Reply with the single word OK and nothing else."
CHECK_TIMEOUT_S = 90.0


class SigninError(ValueError):
    pass


def _helper(cfg: dict[str, Any], name: str, which: Callable[[str], str | None]) -> tuple[Any, str]:
    provider = offload.providers(cfg).get(str(name or ""))
    if provider is None:
        raise SigninError(f"{name!r} is not a helper Faraday knows")
    if getattr(provider, "blocked_reason", ""):
        raise SigninError(f"{name} is blocked: {provider.blocked_reason}")
    binary = which(provider.binary)
    if not binary:
        raise SigninError(f"{name} is not installed: {provider.binary} is not on this computer")
    return provider, binary


def open_signin(
    cfg: dict[str, Any],
    name: str,
    *,
    which: Callable[[str], str | None] = shutil.which,
    popen: Callable[..., Any] = subprocess.Popen,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Open a terminal running the helper's own program, or say what to run."""
    provider, binary = _helper(cfg, name, which)
    environ = dict(os.environ if env is None else env)
    answer = {"name": provider.name, "command": provider.binary, "hint": getattr(provider, "login_hint", "") or ""}
    if not (environ.get("DISPLAY") or environ.get("WAYLAND_DISPLAY")):
        return {**answer, "opened": False, "why": "Faraday cannot open a window here, so run the command yourself."}
    for program, separator in TERMINALS:
        terminal = which(program)
        if not terminal:
            continue
        popen(
            [terminal, *separator, binary],
            env={key: environ[key] for key in _DESKTOP_ENV if key in environ},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return {**answer, "opened": True, "terminal": program}
    return {**answer, "opened": False, "why": "No terminal program was found, so run the command yourself."}


def check(cfg: dict[str, Any], name: str, *, which: Callable[[str], str | None] = shutil.which) -> dict[str, Any]:
    """Ask the helper one tiny question in an empty folder and report its state afterwards."""
    provider, _binary = _helper(cfg, name, which)
    folder = tempfile.mkdtemp(prefix="faraday-signin-check-")
    try:
        run_cfg = {**cfg, "offload": {**(cfg.get("offload") or {}), "cwd_roots": [folder]}}
        report = offload.run(run_cfg, provider.name, CHECK_PROMPT, cwd=folder, timeout_s=CHECK_TIMEOUT_S)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    rows = {row["name"]: row for row in offload.helper_states(cfg)}
    row = rows.get(provider.name, {})
    ok = bool(report.get("ok"))
    return {
        "ok": ok,
        "name": provider.name,
        "state": str(row.get("state") or ("ready" if ok else "unknown")),
        "reason": str(row.get("reason") or "") if ok else str(report.get("reason") or row.get("reason") or "no answer"),
    }
