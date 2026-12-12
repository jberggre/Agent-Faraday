"""The X11 backend: a thin wrapper over `desktop`'s private X helpers.

The helpers (`_display`, `_xtest`, `_keysym`, `_tap`, `_capture_xlib` ...) are
looked up on the `desktop` module at call time, never bound at import, so a test
that replaces one of them still takes effect here.
"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import Any

from . import desktop as _d
from .desktop_backend import WindowInfo, normalize_combo

_BUTTONS = {"left": 1, "middle": 2, "right": 3}
_MODIFIER_KEYSYMS = {"ctrl": "Control_L", "shift": "Shift_L", "alt": "Alt_L", "cmd": "Super_L"}


def _as_window(item: dict[str, Any]) -> WindowInfo:
    return {
        "id": int(item["id"]),
        "title": str(item.get("title") or ""),
        "app": str(item.get("class") or ""),
        "pid": None,
        "x": int(item.get("x", 0)),
        "y": int(item.get("y", 0)),
        "w": int(item.get("w", 0)),
        "h": int(item.get("h", 0)),
        "focused": bool(item.get("focused")),
    }


class X11Backend:
    name = "x11"

    def __init__(self) -> None:
        # What this backend pressed and has not yet released, as (kind, detail).
        self._held: set[tuple[str, int]] = set()

    # -- seeing ----------------------------------------------------------
    def idle_ms(self) -> tuple[int | None, str]:
        return _d.idle_ms()

    def lock_state(self) -> bool | None:
        return _d._loginctl_lock_state()

    def windows(self, limit: int) -> list[WindowInfo]:
        listing = _d.windows({}, limit=limit)
        return [_as_window(item) for item in listing.get("windows") or []]

    def focused(self) -> WindowInfo | None:
        found = _d.focused_window({})
        return _as_window(found) if found else None

    def above(self, window_id: int) -> list[tuple[int, int, int, int]] | None:
        return _d.windows_above({}, window_id)

    def capture(self, path: Path, region: tuple[int, int, int, int] | None) -> None:
        from .desktop_backend import refuse_if_real_desktop_is_off

        refuse_if_real_desktop_is_off()
        binary = _d.shutil.which("scrot")
        if not binary:
            _d._capture_xlib(path, region)
            return
        command = [binary, "-o"]
        if region:
            command += ["-a", ",".join(str(int(value)) for value in region)]
        command.append(str(path))
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=20, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise _d.DesktopUnavailable(f"scrot failed: {exc}") from exc
        if result.returncode != 0:
            raise _d.DesktopUnavailable(f"scrot failed: {(result.stderr or '').strip()[:200]}")

    # -- acting ----------------------------------------------------------
    def _fire(self, xtest: Any, display: Any, kind: int, detail: int) -> None:
        from Xlib import X

        xtest.fake_input(display, kind, detail)
        if kind in (X.KeyPress, X.ButtonPress):
            self._held.add((str(kind), detail))
        elif kind in (X.KeyRelease, X.ButtonRelease):
            pair = X.KeyPress if kind == X.KeyRelease else X.ButtonPress
            self._held.discard((str(pair), detail))

    def type_text(self, text: str, should_stop: Any = None) -> dict[str, Any]:
        typed = 0
        skipped: list[str] = []
        stopped = False
        with _d._display() as display:
            for character in text:
                # The kill switch is per character: a long run must not be
                # uninterruptible just because it is one API call.
                if should_stop is not None and should_stop():
                    stopped = True
                    break
                keysym = _d._keysym(display, _d.CHARS.get(character, character))
                if not keysym or not _d._tap(display, keysym, shift=character.isupper()):
                    skipped.append(character)
                    continue
                typed += 1
                time.sleep(_d.SETTLE_S)
        return {"typed": typed, "skipped": "".join(skipped), "stopped": stopped}

    def key(self, combo: str) -> None:
        from Xlib import X

        parts = normalize_combo(combo, "linux")
        last = parts[-1]
        if last in _MODIFIER_KEYSYMS:
            target_name = _MODIFIER_KEYSYMS[last]
        elif (last[0] == "f" and last[1:].isdigit()):
            target_name = last.upper()
        else:
            target_name = _d.KEYS.get(last, _d.CHARS.get(last, last))
        with _d._display() as display:
            xtest = _d._xtest(display)
            codes = [
                int(display.keysym_to_keycode(_d._keysym(display, _MODIFIER_KEYSYMS[name])) or 0)
                for name in parts[:-1]
            ]
            target = int(display.keysym_to_keycode(_d._keysym(display, target_name)) or 0)
            if not target or any(code == 0 for code in codes):
                raise ValueError(f"cannot map {combo!r} on this keyboard")
            for code in codes:
                self._fire(xtest, display, X.KeyPress, code)
            self._fire(xtest, display, X.KeyPress, target)
            self._fire(xtest, display, X.KeyRelease, target)
            for code in reversed(codes):
                self._fire(xtest, display, X.KeyRelease, code)
            display.sync()

    def move(self, x: int, y: int) -> None:
        from Xlib import X

        with _d._display() as display:
            _d._xtest(display).fake_input(display, X.MotionNotify, x=int(x), y=int(y))
            display.sync()

    def click(self, x: int, y: int, button: str, count: int) -> None:
        from Xlib import X

        number = _BUTTONS[button]
        with _d._display() as display:
            xtest = _d._xtest(display)
            xtest.fake_input(display, X.MotionNotify, x=int(x), y=int(y))
            display.sync()
            time.sleep(_d.SETTLE_S)
            for _ in range(count):
                self._fire(xtest, display, X.ButtonPress, number)
                self._fire(xtest, display, X.ButtonRelease, number)
                display.sync()
                time.sleep(_d.SETTLE_S)

    def scroll(self, x: int, y: int, dx: int, dy: int) -> None:
        from Xlib import X

        with _d._display() as display:
            xtest = _d._xtest(display)
            xtest.fake_input(display, X.MotionNotify, x=int(x), y=int(y))
            # X wheel buttons: 4 up, 5 down, 6 left, 7 right.
            for amount, plus, minus in ((dy, 4, 5), (dx, 7, 6)):
                for _ in range(abs(int(amount))):
                    number = plus if amount > 0 else minus
                    self._fire(xtest, display, X.ButtonPress, number)
                    self._fire(xtest, display, X.ButtonRelease, number)
            display.sync()

    def drag(
        self, x1: int, y1: int, x2: int, y2: int, button: str, steps: int = 12
    ) -> None:
        from Xlib import X

        number = _BUTTONS[button]
        with _d._display() as display:
            xtest = _d._xtest(display)
            xtest.fake_input(display, X.MotionNotify, x=x1, y=y1)
            display.sync()
            self._fire(xtest, display, X.ButtonPress, number)
            display.sync()
            for index in range(1, steps + 1):
                xtest.fake_input(
                    display,
                    X.MotionNotify,
                    x=x1 + (x2 - x1) * index // steps,
                    y=y1 + (y2 - y1) * index // steps,
                )
                display.sync()
                time.sleep(_d.SETTLE_S / 2)
            self._fire(xtest, display, X.ButtonRelease, number)
            display.sync()

    def focus(self, window_id: int) -> None:
        from Xlib import X

        with _d._display() as display:
            window = display.create_resource_object("window", int(window_id))
            try:
                window.configure(stack_mode=X.Above)
            except Exception:  # noqa: BLE001, S110 - some windows refuse restacking
                pass
            window.set_input_focus(X.RevertToParent, X.CurrentTime)
            display.sync()

    # -- guards ----------------------------------------------------------
    def secure_input(self) -> bool | None:
        return None  # X11 has no secure-input signal; the title check stands in

    def permissions(self) -> dict[str, bool | None]:
        return {"display": bool(os.environ.get("DISPLAY"))}

    def release_all(self) -> None:
        """Release only what this backend itself pressed and left down."""
        if not self._held:
            return
        from Xlib import X

        try:
            with _d._display() as display:
                xtest = _d._xtest(display)
                for kind, detail in sorted(self._held):
                    release = X.KeyRelease if kind == str(X.KeyPress) else X.ButtonRelease
                    xtest.fake_input(display, release, detail)
                display.sync()
        except Exception:  # noqa: BLE001, S110 - best effort: the connection may be gone
            pass
        finally:
            self._held.clear()

    def window_at(self, x: int, y: int) -> int | None:
        """Return the id of the frontmost window under (x, y), or None."""
        return None
