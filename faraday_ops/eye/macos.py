"""The macOS underlay: the eye in its own window, directly beneath the terminal.

Like the X11 one (`x11.py`), this relies on a translucent terminal: a window
kept just below it, with the terminal's bounds, shows through as its
background. The window

- is a borderless `NSWindow` that ignores mouse events, is never key, and lives
  in an accessory app, so it takes no clicks or focus and has no Dock icon or
  Cmd-Tab entry;
- is ordered with `orderWindow:relativeTo:` (`NSWindowBelow`) against the
  terminal's window number, and is on screen only while it is directly below
  the terminal in `CGWindowListCopyWindowInfo`'s front-to-back list, so it can
  never cover the terminal's text;
- follows the terminal by reading its bounds from that list whenever
  `visible()` is asked (there is no event for another app's window moving);
- is hidden while the terminal is minimised or on another Space
  (`kCGWindowIsOnscreen` false) and reports `alive()` False once the window
  number is gone from the list;
- is drawn from `AtlasPainter` (the glyph atlas, no per-cell text calls) as a
  CGImage shown by an `NSImageView`.

Only a window of a known terminal app owned by an ancestor of this process is
ever used. PyObjC is optional (`pip install 'faraday[macos]'`) and is
imported only when a window is made or checked; nothing here needs it on other
systems. This module has not been run on a Mac.
"""
from __future__ import annotations

import contextlib
import importlib
import os
import subprocess
import sys
from collections.abc import Callable, Iterable
from typing import Any, NamedTuple

import numpy as np

from faraday_ops.eye.atlas import AtlasPainter
from faraday_ops.eye.x11 import CELL_H, CELL_W

# Owner names (kCGWindowOwnerName) of the terminals we will sit under.
TERMINAL_APPS = ("Terminal", "iTerm2", "kitty", "WezTerm", "wezterm-gui", "Ghostty", "Alacritty")

NS_WINDOW_BELOW = -1
NS_BORDERLESS = 0
NS_BACKING_BUFFERED = 2
NS_POLICY_ACCESSORY = 1
NS_IMAGE_SCALE_NONE = 2
NS_IGNORES_CYCLE = 1 << 6
INSTALL_HINT = "PyObjC is not installed (pip install 'faraday[macos]')"


class Cocoa(NamedTuple):
    AppKit: Any
    Quartz: Any
    Foundation: Any
    objc: Any


def load_cocoa() -> tuple[Cocoa | None, str]:
    """(PyObjC modules, why not): None with a reason when this is not macOS or
    PyObjC is missing."""
    if sys.platform != "darwin":
        return None, "not macOS"
    try:
        mods = [importlib.import_module(name) for name in ("AppKit", "Quartz", "Foundation", "objc")]
    except ImportError:
        return None, INSTALL_HINT
    return Cocoa(*mods), ""


# -- finding the terminal's window -------------------------------------------


def parent_pid(pid: int) -> int | None:
    """The parent of `pid` from `ps`, or None."""
    if pid <= 0:
        return None
    try:
        out = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True,
                             text=True, timeout=2, check=False).stdout
        return int(out.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def pick_terminal_window(
    start_pid: int,
    entries: Iterable[dict[str, Any]],
    *,
    parent_of: Callable[[int], int | None] = parent_pid,
    apps: tuple[str, ...] = TERMINAL_APPS,
) -> tuple[int | None, str]:
    """(window number, why): the front-most normal window of a known terminal app
    owned by the nearest ancestor of `start_pid` that owns any. `entries` is
    CGWindowListCopyWindowInfo's list, front to back."""
    windows = [e for e in entries if e.get("kCGWindowLayer") == 0]
    pid, seen, nearest = start_pid, set(), ""
    while pid and pid > 0 and pid not in seen and len(seen) < 64:
        seen.add(pid)
        own = [e for e in windows if e.get("kCGWindowOwnerPID") == pid]
        for entry in own:
            if entry.get("kCGWindowOwnerName") in apps:
                return int(entry["kCGWindowNumber"]), ""
        if own and not nearest:
            nearest = str(own[0].get("kCGWindowOwnerName"))
        pid = parent_of(pid) or 0
    if nearest:
        return None, f"the nearest window is {nearest}, not a known terminal"
    return None, "no window found for this terminal"


def _window_list(cocoa: Cocoa, on_screen_only: bool) -> list[dict[str, Any]]:
    q = cocoa.Quartz
    options = (q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements
               if on_screen_only else q.kCGWindowListOptionAll)
    return list(q.CGWindowListCopyWindowInfo(options, q.kCGNullWindowID) or [])


def find_terminal(parent_pid_: int | None = None, cocoa: Cocoa | None = None) -> tuple[int | None, str]:
    """(window number, why): the terminal window this process runs in."""
    if cocoa is None:
        cocoa, why = load_cocoa()
        if cocoa is None:
            return None, why
    try:
        return pick_terminal_window(parent_pid_ or os.getpid(), _window_list(cocoa, True))
    except Exception:  # noqa: BLE001 - a probe never raises
        return None, "the window search failed"


def check(parent_pid_: int | None = None) -> tuple[bool, str]:
    """(usable, why not): PyObjC is present and a terminal window was found."""
    number, why = find_terminal(parent_pid_)
    return number is not None, why


def macos_ok() -> bool:
    return check()[0]


# -- the backend --------------------------------------------------------------


class MacUnderlay:
    """A `Backend`: the eye in a click-through window kept just below the terminal's window."""

    def __init__(self, window_number: int | None, cocoa: Cocoa | None = None) -> None:
        self.window_number = window_number
        self._cocoa = cocoa
        self.target: tuple[int, int, int, int] | None = None  # x, y (top-left), w, h in points
        self._win: Any = None
        self._view: Any = None
        self._app: Any = None
        self._shown = False
        self._gone = False
        self._failed = False
        self._painter: AtlasPainter | None = None

    # -- Backend --------------------------------------------------------------

    def start(self, cols_hint: int, rows_hint: int) -> bool:
        cocoa = self._cocoa or load_cocoa()[0]
        if cocoa is None or not self.window_number:
            return False
        self._cocoa = cocoa
        try:
            ak = cocoa.AppKit
            self._app = ak.NSApplication.sharedApplication()
            self._app.setActivationPolicy_(NS_POLICY_ACCESSORY)  # no Dock icon, no Cmd-Tab
            entry = self._terminal_entry(_window_list(cocoa, False))
            bounds = self._bounds(entry) if entry else None
            if bounds is None or bounds[2] <= 0 or bounds[3] <= 0:
                return False
            self.target = bounds
            win = ak.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
                self._frame(bounds), NS_BORDERLESS, NS_BACKING_BUFFERED, False
            )
            win.setIgnoresMouseEvents_(True)
            win.setOpaque_(True)
            win.setHasShadow_(False)
            win.setReleasedWhenClosed_(False)
            win.setHidesOnDeactivate_(False)
            win.setLevel_(0)  # NSNormalWindowLevel: the terminal's own
            win.setCollectionBehavior_(NS_IGNORES_CYCLE)
            with contextlib.suppress(Exception):
                if hasattr(ak, "NSColor"):
                    win.setBackgroundColor_(
                        ak.NSColor.colorWithCalibratedRed_green_blue_alpha_(
                            5 / 255, 6 / 255, 11 / 255, 1.0
                        )
                    )
            view = ak.NSImageView.alloc().initWithFrame_(ak.NSMakeRect(0, 0, bounds[2], bounds[3]))
            view.setImageScaling_(NS_IMAGE_SCALE_NONE)
            win.setContentView_(view)
            self._win, self._view = win, view  # still off screen: _sync orders it in
            self._sync()
        except Exception:  # noqa: BLE001 - no window, no PyObjC: refuse, never raise
            self.close()
            return False
        return True

    def draw(self, glyphs: np.ndarray, colours: np.ndarray) -> None:
        if not self._shown or self.target is None or self._failed:
            return
        cocoa = self._cocoa
        _x, _y, w, h = self.target
        width, height = w, h  # the terminal's bounds; a bigger grid is cropped
        try:
            if self._painter is None:
                self._painter = AtlasPainter("rgba")
            data = self._painter.paint(glyphs, colours, width, height).tobytes()
            q, ak = cocoa.Quartz, cocoa.AppKit  # type: ignore[union-attr]
            with cocoa.objc.autorelease_pool():  # type: ignore[union-attr]
                provider = q.CGDataProviderCreateWithCFData(
                    cocoa.Foundation.NSData.dataWithBytes_length_(data, len(data))  # type: ignore[union-attr]
                )
                image = q.CGImageCreate(
                    width, height, 8, 32, width * 4, q.CGColorSpaceCreateDeviceRGB(),
                    q.kCGImageAlphaNoneSkipLast | q.kCGBitmapByteOrderDefault, provider, None,
                    False, q.kCGRenderingIntentDefault,
                )
                self._view.setImage_(ak.NSImage.alloc().initWithCGImage_size_(image, ak.NSMakeSize(width, height)))
                self._win.displayIfNeeded()
        except Exception:  # noqa: BLE001 - a frame that cannot be shown ends the drawing
            self._failed = True
            self._hide()

    def visible(self) -> bool:
        self._sync()
        return self._shown and not self._gone and not self._failed

    def alive(self) -> bool:
        self._sync()
        return not self._gone

    def size(self) -> tuple[int, int]:
        if self.target is None:
            return (80, 24)
        _x, _y, w, h = self.target
        return max(1, w // CELL_W), max(1, h // CELL_H)

    def close(self) -> None:
        win, self._win, self._view = self._win, None, None
        self._shown = False
        if win is not None:
            with contextlib.suppress(Exception):
                win.orderOut_(None)
                win.close()

    # -- following the terminal ----------------------------------------------

    def _terminal_entry(self, entries: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
        return next((e for e in entries if e.get("kCGWindowNumber") == self.window_number), None)

    @staticmethod
    def _bounds(entry: dict[str, Any]) -> tuple[int, int, int, int] | None:
        b = entry.get("kCGWindowBounds")
        try:
            return round(b["X"]), round(b["Y"]), round(b["Width"]), round(b["Height"])
        except (KeyError, TypeError):
            return None

    def _frame(self, bounds: tuple[int, int, int, int]) -> Any:
        """Quartz bounds (origin top-left) as an NSWindow frame (origin bottom-left
        of the primary screen)."""
        ak = self._cocoa.AppKit  # type: ignore[union-attr]
        x, y, w, h = bounds
        screens = ak.NSScreen.screens()
        if not screens:
            return ak.NSMakeRect(x, y, w, h)
        primary = screens[0].frame().size.height
        return ak.NSMakeRect(x, primary - y - h, w, h)

    def _pump(self) -> None:
        """Let AppKit run its pending events without blocking."""
        cocoa = self._cocoa
        past = cocoa.Foundation.NSDate.distantPast()  # type: ignore[union-attr]
        for _ in range(100):  # bounded, so a busy loop never starves the frame
            event = self._app.nextEventMatchingMask_untilDate_inMode_dequeue_(
                cocoa.AppKit.NSEventMaskAny, past, cocoa.Foundation.NSDefaultRunLoopMode, True  # type: ignore[union-attr]
            )
            if event is None:
                break
            self._app.sendEvent_(event)

    def _hide(self) -> None:
        if self._shown and self._win is not None:
            self._win.orderOut_(None)
        self._shown = False

    def _directly_below(self, entries: list[dict[str, Any]]) -> bool:
        """Is the eye the next normal on-screen window after the terminal, front to back?"""
        eye = int(self._win.windowNumber())
        order = [e.get("kCGWindowNumber") for e in entries
                 if e.get("kCGWindowLayer") == 0 and e.get("kCGWindowIsOnscreen")]
        if self.window_number not in order or eye not in order:
            return False
        return order.index(eye) - order.index(self.window_number) == 1

    def _sync(self) -> None:
        """Bring the eye in line with the terminal: gone, minimised, moved, or no
        longer directly beneath it. It is on screen only when directly below."""
        if self._win is None or self._gone:
            return
        self._pump()
        entries = _window_list(self._cocoa, False)  # type: ignore[arg-type]
        entry = self._terminal_entry(entries)
        if entry is None:
            self._gone = True
            self._hide()
            return
        bounds = self._bounds(entry)
        if not entry.get("kCGWindowIsOnscreen") or bounds is None or bounds[2] <= 0 or bounds[3] <= 0:
            self._hide()  # minimised, on another Space, or no size
            return
        moved = bounds != self.target
        if moved:
            self.target = bounds
            self._win.setFrame_display_(self._frame(bounds), False)
            self._view.setFrame_(self._cocoa.AppKit.NSMakeRect(0, 0, bounds[2], bounds[3]))  # type: ignore[union-attr]
        if self._shown and self._directly_below(entries):
            return
        self._hide()  # never leave an eye that may be above the text on screen
        self._win.orderWindow_relativeTo_(NS_WINDOW_BELOW, self.window_number)
        self._shown = True
        if not self._directly_below(_window_list(self._cocoa, False)):  # type: ignore[arg-type]
            self._hide()


def create() -> MacUnderlay:
    """The registry's factory: an underlay for this process's terminal window."""
    return MacUnderlay(find_terminal()[0])
