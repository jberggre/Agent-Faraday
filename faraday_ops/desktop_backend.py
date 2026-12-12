"""The seam between desktop control's policy and the operating system.

`desktop.py` decides whether an action may happen: grants, scopes, the window
allowlist, the lock and password guards, the rate limit, the journal. A backend
only does it. One policy layer over three backends (X11, macOS, Windows) means
every platform gets the same rules by construction.

A backend never creates or extends a grant, never uploads anything, and works in
screenshot pixels: it converts to the OS's own units itself.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any, Protocol, TypedDict


class WindowInfo(TypedDict):
    id: int
    title: str
    app: str
    pid: int | None
    x: int
    y: int
    w: int
    h: int
    focused: bool


class Backend(Protocol):
    name: str  # "x11", "macos" or "windows"

    def idle_ms(self) -> tuple[int | None, str]: ...

    def lock_state(self) -> bool | None: ...

    def windows(self, limit: int) -> list[WindowInfo]: ...

    def focused(self) -> WindowInfo | None: ...

    def above(self, window_id: int) -> list[tuple[int, int, int, int]] | None: ...

    def capture(self, path: Path, region: tuple[int, int, int, int] | None) -> None: ...

    def type_text(self, text: str, should_stop: Any = None) -> dict[str, Any] | None:
        """Type `text`. May return {"typed": n, "skipped": str, "stopped": bool}.

        `should_stop` is an optional callable polled between characters.
        """

    def key(self, combo: str) -> None: ...

    def move(self, x: int, y: int) -> None: ...

    def click(self, x: int, y: int, button: str, count: int) -> None: ...

    def scroll(self, x: int, y: int, dx: int, dy: int) -> None:
        """Wheel clicks; positive `dy` is up, positive `dx` is right."""

    def drag(
        self, x1: int, y1: int, x2: int, y2: int, button: str, steps: int = 12
    ) -> None: ...

    def focus(self, window_id: int) -> None: ...

    def secure_input(self) -> bool | None:
        """True when the OS says a secure (password) field has focus; None if unknown."""

    def permissions(self) -> dict[str, bool | None]: ...

    def release_all(self) -> None:
        """Release any held mouse button and modifier key. Never raises."""

    def window_at(self, x: int, y: int) -> int | None:
        """Return the id of the frontmost window under (x, y), or None."""


def refuse_if_real_desktop_is_off() -> None:
    """Raise when FARADAY_NO_REAL_DESKTOP=1 forbids real screen/pointer/keyboard access.

    The environment variable reaches child processes too, so a test that starts a
    subprocess inherits the switch. Call this first thing in every real seam, before
    any library is loaded or program run.
    """
    import os

    if os.environ.get("FARADAY_NO_REAL_DESKTOP") == "1":
        from .desktop import DesktopUnavailable

        raise DesktopUnavailable(
            "real desktop control is switched off in this process (FARADAY_NO_REAL_DESKTOP=1)"
        )


def current() -> Backend:
    """The backend for this platform; the platform modules load lazily."""
    if sys.platform.startswith("linux"):
        from .desktop_x11 import X11Backend

        return X11Backend()
    if sys.platform == "darwin":
        from .desktop_macos import MacBackend

        return MacBackend()
    if sys.platform == "win32":
        from .desktop_windows import WindowsBackend

        return WindowsBackend()
    from .desktop import DesktopUnavailable

    raise DesktopUnavailable(f"desktop control has no backend for {sys.platform!r}")


_MODIFIERS = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "shift": "shift",
    "alt": "alt",
    "option": "alt",
    "meta": "alt",
    "cmd": "cmd",
    "command": "cmd",
    "win": "cmd",
    "super": "cmd",
}
_NAMED_KEYS = frozenset(
    "enter return tab esc escape space backspace delete del insert home end "
    "pageup pagedown up down left right menu print".split()
)
_FUNCTION_KEY = re.compile(r"f([1-9]|1\d|2[0-4])")


def normalize_combo(combo: str, platform: str) -> list[str]:
    """`"primary+c"` becomes `["cmd", "c"]` on darwin and `["ctrl", "c"]` elsewhere.

    Names are lower-cased; `win`, `super` and `cmd` are one modifier. A key this
    vocabulary does not know raises `ValueError`.
    """
    parts = [part for part in str(combo or "").replace(" ", "").lower().split("+") if part]
    if not parts:
        raise ValueError("a key chord is required, e.g. ctrl+l")
    out: list[str] = []
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        if part == "primary":
            name = "cmd" if platform == "darwin" else "ctrl"
        elif part in _MODIFIERS:
            name = _MODIFIERS[part]
        elif last and (part in _NAMED_KEYS or _FUNCTION_KEY.fullmatch(part) or len(part) == 1):
            name = part
        else:
            raise ValueError(f"unknown {'key' if last else 'modifier'} {part!r} in {combo!r}")
        if name not in out or last:
            out.append(name)
    return out


def setup_hint(platform: str, permissions: dict[str, bool | None]) -> str | None:
    """Return a human-readable hint about missing permissions, or None if all are granted.

    This is a pure function: it does not check the current state, it only formats
    a message based on what the caller already knows from `permissions()`.
    """
    missing: list[str] = []

    if platform == "darwin":
        if permissions.get("accessibility") is False:
            missing.append(
                "Accessibility permission is not granted. "
                "Go to System Preferences > Security & Privacy > Privacy > Accessibility "
                "(Monterey) or System Settings > Privacy & Security > Accessibility (Ventura and later), "
                "and enable Faraday."
            )
        if permissions.get("screen_recording") is False:
            missing.append(
                "Screen Recording permission is not granted. "
                "Go to System Preferences > Security & Privacy > Privacy > Screen Recording "
                "(Monterey) or System Settings > Privacy & Security > Screen Recording (Ventura and later), "
                "and enable Faraday."
            )
        if permissions.get("gui_session") is False:
            missing.append(
                "No GUI session detected. Faraday must run in the logged-in user's session, "
                "not over SSH or in a background service."
            )

    elif platform == "win32":
        if permissions.get("interactive_desktop") is False:
            missing.append(
                "No interactive desktop session. Faraday must run in a user session, "
                "not as a Windows service."
            )
        if permissions.get("foreground_elevated") is True:
            missing.append(
                "The focused window is elevated (running as administrator). "
                "Input cannot reach an administrator window from a non-elevated process. "
                "Run Faraday as administrator, or close the elevated window."
            )

    if not missing:
        return None

    return "\n\n".join(missing)
