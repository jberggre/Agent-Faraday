"""The click-through activity overlay: proof that the machine is driving.

An agent moving a real cursor with nobody watching is indistinguishable from a
haunted desktop. This puts the God's Eye edge glow on screen while a lease is
live, plus a pill whose fill shows the step that is running, so the person at the
keyboard can see what is happening and where it is in the sequence.

Three properties are not negotiable:

* **It never takes focus or a click.** The window is `override_redirect`, the
  X Shape input region is empty, and nothing here ever calls `set_input_focus`.
* **It is hidden during a capture.** A screenshot that includes the overlay puts
  Faraday's own indicator in the evidence.
* **Its failure is reported.** No DISPLAY, no Shape extension, no ARGB visual:
  `open()` returns `ok: false` with the reason and driving continues without an
  overlay rather than pretending there is one.

Drawing is rectangles only — four edge bars and a pill — because core-X text in a
32-bit ARGB window is a font-path problem that buys nothing a log line does not.
"""
from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
from typing import Any

ORANGE = 0xFF6B1A
BLUE = 0x1E90FF
EDGE_PX = 4
PILL_HEIGHT = 28
PILL_WIDTH = 320
PROGRESS_INSET = 3


@dataclass(frozen=True)
class Bar:
    x: int
    y: int
    width: int
    height: int


def edge_bars(screen_w: int, screen_h: int, *, thickness: int = EDGE_PX) -> tuple[Bar, ...]:
    """The four bars, in screen coordinates."""
    return (
        Bar(0, 0, screen_w, thickness),
        Bar(0, screen_h - thickness, screen_w, thickness),
        Bar(0, 0, thickness, screen_h),
        Bar(screen_w - thickness, 0, thickness, screen_h),
    )


def pill_rect(screen_w: int, screen_h: int) -> Bar:
    return Bar(max(0, (screen_w - PILL_WIDTH) // 2), max(0, screen_h - PILL_HEIGHT - 24), PILL_WIDTH, PILL_HEIGHT)


def progress_rect(screen_w: int, screen_h: int, index: int, total: int) -> Bar:
    """The filled part of the pill. `index` is 1-based and clamped."""
    pill = pill_rect(screen_w, screen_h)
    count = max(1, int(total))
    step = min(max(1, int(index)), count)
    width = int((pill.width - 2 * PROGRESS_INSET) * step / count)
    return Bar(
        pill.x + PROGRESS_INSET,
        pill.y + PROGRESS_INSET,
        max(0, width),
        max(0, pill.height - 2 * PROGRESS_INSET),
    )


class Overlay:
    """A thin wrapper over one override-redirect ARGB window."""

    def __init__(self, *, display_factory: Any = None, colour: int = ORANGE) -> None:
        self._display_factory = display_factory
        self._display: Any = None
        self._window: Any = None
        self._gc: Any = None
        self._root: Any = None
        self._screen_w = 0
        self._screen_h = 0
        self._colour = colour
        self._hidden = False
        self._hotkey_code: int | None = None
        self.hotkey_reason = ""

    # -- lifecycle ---------------------------------------------------------
    def open(self) -> dict[str, Any]:
        try:
            display = self._display_factory() if self._display_factory else self._connect()
            self._display = display
            screen = display.screen()
            self._root = screen.root
            self._screen_w = int(screen.width_in_pixels)
            self._screen_h = int(screen.height_in_pixels)
            depth = self._argb_depth(screen)
            window = self._root.create_window(
                0,
                0,
                self._screen_w,
                self._screen_h,
                0,
                depth,
                self._input_output(),
                0,
                background_pixel=0,
                override_redirect=True,
                event_mask=0,
            )
            self._window = window
            self._empty_input_region(window)
            self._gc = window.create_gc(foreground=self._colour)
            window.map()
            display.sync()
            self._draw(1, 1)
            armed = self._grab_hotkey()
            return {
                "ok": True,
                "width": self._screen_w,
                "height": self._screen_h,
                "depth": depth,
                "hotkey": armed,
                "hotkey_reason": self.hotkey_reason,
            }
        except Exception as exc:  # noqa: BLE001 - an overlay is optional, driving is not
            self.close()
            return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}

    def _connect(self) -> Any:
        from Xlib import display as xdisplay

        return xdisplay.Display()

    @staticmethod
    def _input_output() -> Any:
        from Xlib import X

        return X.InputOutput

    @staticmethod
    def _argb_depth(screen: Any) -> int:
        for depth in screen.allowed_depths:
            if int(depth.depth) == 32:
                return 32
        return int(screen.root_depth)

    @staticmethod
    def _empty_input_region(window: Any) -> None:
        """No rectangle receives a pointer event: clicks fall through."""
        from Xlib.ext import shape

        window.shape_rectangles(shape.SO.Set, shape.SK.Input, 0, 0, [])

    def _grab_hotkey(self) -> bool:
        """Super+Esc, grabbed on the root window. A failed grab is reported."""
        try:
            from Xlib import XK, X

            code = self._display.keysym_to_keycode(XK.string_to_keysym("Escape"))
            if not code:
                self.hotkey_reason = "the display has no Escape keycode"
                return False
            self._root.grab_key(code, X.Mod4Mask, True, X.GrabModeAsync, X.GrabModeAsync)
            self._display.sync()
            self._hotkey_code = int(code)
            return True
        except Exception as exc:  # noqa: BLE001
            self.hotkey_reason = f"hotkey grab failed: {type(exc).__name__}: {exc}"
            return False

    def close(self) -> None:
        if self._hotkey_code is not None and self._root is not None:
            with suppress(Exception):
                from Xlib import X

                self._root.ungrab_key(self._hotkey_code, X.Mod4Mask)
        for item in ("_gc", "_window"):
            handle = getattr(self, item)
            if handle is not None:
                # Teardown is best-effort: a dead display must not leak a raise.
                with suppress(Exception):
                    handle.destroy()
                setattr(self, item, None)
        if self._display is not None:
            with suppress(Exception):
                self._display.close()
            self._display = None
        self._hotkey_code = None

    # -- drawing -----------------------------------------------------------
    def _draw(self, index: int, total: int) -> None:
        if self._window is None or self._gc is None:
            return
        for bar in edge_bars(self._screen_w, self._screen_h):
            self._window.fill_rectangle(self._gc, bar.x, bar.y, bar.width, bar.height)
        pill = pill_rect(self._screen_w, self._screen_h)
        self._window.fill_rectangle(self._gc, pill.x, pill.y, pill.width, pill.height)
        if self._window is not None and self._display is not None:
            self._display.sync()

    def note_progress(self, index: int, total: int) -> dict[str, Any]:
        if self._window is None:
            return {"ok": False, "reason": "the overlay is not open"}
        try:
            progress = progress_rect(self._screen_w, self._screen_h, index, total)
            pill = pill_rect(self._screen_w, self._screen_h)
            self._window.fill_rectangle(
                self._gc, pill.x, pill.y, pill.width, pill.height
            )
            self._window.fill_rectangle(
                self._gc, progress.x, progress.y, progress.width, progress.height
            )
            self._display.sync()
            return {"ok": True, "step": index, "total": total}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}

    def hide(self) -> dict[str, Any]:
        if self._window is None:
            return {"ok": False, "reason": "the overlay is not open"}
        try:
            self._window.unmap()
            self._display.sync()
            self._hidden = True
            return {"ok": True, "hidden": True}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}

    def show(self) -> dict[str, Any]:
        if self._window is None:
            return {"ok": False, "reason": "the overlay is not open"}
        try:
            self._window.map()
            self._display.sync()
            self._hidden = False
            return {"ok": True, "hidden": False}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}

    # -- the human's veto --------------------------------------------------
    def hotkey_pressed(self) -> bool:
        """True once Super+Esc was pressed since the last check."""
        if self._display is None or self._hotkey_code is None:
            return False
        from Xlib import X

        pressed = False
        try:
            while self._display.pending_events():
                event = self._display.next_event()
                if getattr(event, "type", None) == X.KeyPress and getattr(event, "detail", None) == self._hotkey_code:
                    pressed = True
        except Exception:  # noqa: BLE001
            return False
        return pressed
