"""Which backend draws the eye on this machine.

Pure: the environment, the platform name and the probes are all arguments, so
every branch is tested without a display. The real probes live in `run.py`.

underlay: a window drawn beneath the terminal (X11, Windows Terminal, macOS).
image:    the kitty graphics protocol, inside the terminal.
cells:    coloured characters in the terminal; works everywhere.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

REQUESTABLE = ("auto", "underlay", "image", "cells", "off")


class Probes(Protocol):
    def x11_terminal_window(self) -> int | None: ...
    def kitty_graphics(self) -> bool: ...
    def macos_ok(self) -> bool: ...
    def windows_terminal_hwnd(self) -> int | None: ...


@dataclass(frozen=True)
class Choice:
    backend: str
    reason: str


def _remote(env: Mapping[str, str]) -> bool:
    return bool(env.get("SSH_CONNECTION") or env.get("SSH_CLIENT") or env.get("SSH_TTY"))


def underlay_check(env: Mapping[str, str], platform: str, probes: Probes) -> tuple[bool, str]:
    if _remote(env):
        return False, "SSH session: the window is on another machine"
    if platform.startswith("win"):
        hwnd = probes.windows_terminal_hwnd()
        if hwnd:
            return True, f"Windows terminal window {hwnd:#x}"
        why = getattr(probes, "windows_why", None)
        detail = why() if callable(why) else ""
        return False, f"Windows: {detail}" if detail else "no Windows terminal window found"
    if platform == "darwin":
        if probes.macos_ok():
            return True, "macOS window layer available"
        why = getattr(probes, "macos_why", None)
        detail = why() if callable(why) else ""
        return False, f"macOS: {detail}" if detail else "macOS window layer unavailable"
    if env.get("DISPLAY"):
        window = probes.x11_terminal_window()
        if window:
            return True, f"X11 terminal window {window:#x}"
        why = getattr(probes, "x11_why", None)
        detail = why() if callable(why) else ""
        return False, f"X11: {detail}" if detail else "no X11 window found for this terminal"
    if env.get("WAYLAND_DISPLAY"):
        return False, "Wayland exposes no terminal window to draw under"
    return False, "no display"


def image_check(env: Mapping[str, str], platform: str, probes: Probes) -> tuple[bool, str]:
    if _remote(env):
        return False, "SSH session"
    if probes.kitty_graphics():
        return True, "terminal speaks the kitty graphics protocol"
    return False, "terminal does not speak the kitty graphics protocol"


def choose(
    env: Mapping[str, str],
    platform: str,
    probes: Probes,
    requested: str = "auto",
    available: Callable[[str], bool] | None = None,
) -> Choice:
    """The backend for `requested` ("auto" picks; a name is honoured as asked).

    `available(name)` says whether that backend's module exists; one that does
    not is skipped, so nothing spawns a process that cannot draw.
    """
    built = available or (lambda _name: True)
    if requested == "off":
        return Choice("off", "turned off")
    if requested in ("underlay", "image", "cells"):
        if not built(requested):
            return Choice("cells", f"{requested} not built yet")
        return Choice(requested, "requested")
    if _remote(env):
        return Choice("cells", "SSH session: drawing in the terminal")
    ok, why_underlay = underlay_check(env, platform, probes)
    if ok and not built("underlay"):
        ok, why_underlay = False, "underlay not built yet"
    if ok:
        return Choice("underlay", why_underlay)
    ok, why_image = image_check(env, platform, probes)
    if ok and not built("image"):
        ok, why_image = False, "image not built yet"
    if ok:
        prefix = "Wayland session" if env.get("WAYLAND_DISPLAY") and not env.get("DISPLAY") else why_underlay
        return Choice("image", f"{prefix}; {why_image}")
    return Choice("cells", f"{why_underlay}; {why_image}")
