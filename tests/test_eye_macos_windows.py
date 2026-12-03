"""The Windows and macOS underlays, against fakes of user32/gdi32/kernel32 and
AppKit/Quartz. Nothing here touches a real window system; what these show is
the call sequences and the safety rules, not that Windows or macOS accept them.
"""

from __future__ import annotations

import contextlib
import ctypes
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from faraday_ops.eye import choose, macos, run, windows
from faraday_ops.eye.x11 import CELL_H, CELL_W

ROOT = Path(__file__).resolve().parent.parent
TERM = 0x1000


# -- a fake Windows ---------------------------------------------------------


class FakeWindows:
    """user32, gdi32 and kernel32 over one little desktop: a z-order list (top
    first), a visible set, and the terminal's client rectangle."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.order = [0x2000, TERM, 0x3000]  # an editor above the terminal, a browser below
        self.visible = {0x2000, TERM, 0x3000}
        self.client = [100, 50, 800, 450]  # x, y, w, h on screen
        self.iconic = False
        self.exists = True
        self.respect_insert_after = True  # False: a Windows that ignores the sibling
        self.eye = 0
        self.violations = 0  # times the eye was shown without being directly below
        self.hook: tuple | None = None
        self.dib: Any = None
        self.user32 = SimpleNamespace(**{n: self._rec("user32", n) for n in (
            "IsWindow", "SetProcessDPIAware", "GetClientRect", "ClientToScreen", "CreateWindowExW",
            "SetWindowPos", "GetWindowThreadProcessId", "SetWinEventHook", "UnhookWinEvent",
            "PeekMessageW", "DispatchMessageW", "GetWindow", "IsIconic", "IsWindowVisible",
            "DestroyWindow", "GetDC", "ReleaseDC", "UpdateLayeredWindow", "GetTopWindow",
            "GetClassNameW", "GetForegroundWindow", "GetAncestor")})
        self.gdi32 = SimpleNamespace(**{n: self._rec("gdi32", n) for n in (
            "CreateCompatibleDC", "CreateDIBSection", "SelectObject", "DeleteObject", "DeleteDC")})
        self.kernel32 = SimpleNamespace(**{n: self._rec("kernel32", n) for n in (
            "GetConsoleWindow", "CreateToolhelp32Snapshot", "Process32FirstW", "Process32NextW",
            "CloseHandle")})
        self.cloaked = 0
        self.dwm_ok = True
        self.dwmapi = SimpleNamespace(DwmGetWindowAttribute=self._rec("dwmapi", "DwmGetWindowAttribute"))
        self.api = windows.Api(self.user32, self.gdi32, self.kernel32, self.dwmapi)
        self.classes: dict[int, str] = {}
        self.owners: dict[int, int] = {}
        self.processes: list[tuple[int, int, str]] = []
        self._cursor = 0
        self.foreground = 0

    def _rec(self, lib: str, name: str):
        impl = getattr(self, f"_{name}", None)

        def call(*args):
            self.calls.append((name, *args))
            return impl(*args) if impl else 1

        return call

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]

    def of(self, name: str) -> list[tuple]:
        return [c for c in self.calls if c[0] == name]

    # user32 ----------------------------------------------------------------
    def _IsWindow(self, hwnd):
        return self.exists if hwnd == TERM else 1

    def _IsIconic(self, hwnd):
        return self.iconic

    def _IsWindowVisible(self, hwnd):
        return hwnd in self.visible

    def _GetClientRect(self, hwnd, ref):
        ref._obj.left, ref._obj.top = 0, 0
        ref._obj.right, ref._obj.bottom = self.client[2], self.client[3]
        return 1

    def _ClientToScreen(self, hwnd, ref):
        ref._obj.x, ref._obj.y = self.client[0], self.client[1]
        return 1

    def _CreateWindowExW(self, *args):
        self.eye = 0x9000
        self.order.insert(0, self.eye)  # a new window starts on top of everything, hidden
        return self.eye

    def _SetWindowPos(self, hwnd, after, x, y, w, h, flags):
        if hwnd == self.eye and after == TERM and self.respect_insert_after:
            self.order.remove(hwnd)
            self.order.insert(self.order.index(TERM) + 1, hwnd)
        if flags & windows.SWP_SHOWWINDOW:
            self.visible.add(hwnd)
        if flags & windows.SWP_HIDEWINDOW:
            self.visible.discard(hwnd)
        self._audit()
        return 1

    def _audit(self):
        if self.eye in self.visible and self.order.index(self.eye) < self.order.index(TERM):
            self.violations += 1

    def _GetWindow(self, hwnd, which):
        assert which == windows.GW_HWNDNEXT
        i = self.order.index(hwnd)
        return self.order[i + 1] if i + 1 < len(self.order) else 0

    def _GetWindowThreadProcessId(self, hwnd, ref):
        ref._obj.value = self.owners.get(hwnd, 4321)
        return 77

    def _SetWinEventHook(self, lo, hi, mod, callback, pid, thread, flags):
        self.hook = (lo, hi, callback, pid, thread, flags)
        return 0x55

    def _GetDC(self, hwnd):
        return 0x600

    def _UpdateLayeredWindow(self, hwnd, hdc_dst, ptdst, size, hdc_src, ptsrc, key, blend, flags):
        self.layered = SimpleNamespace(
            pos=(ptdst._obj.x, ptdst._obj.y), size=(size._obj.cx, size._obj.cy), blend=blend._obj,
            flags=flags, hdc_src=hdc_src, pixels=self.dib.copy() if self.dib is not None else None)
        return 1

    def _GetTopWindow(self, hwnd):
        return self.order[0] if self.order else 0

    def _GetClassNameW(self, hwnd, buf, n):
        buf.value = self.classes.get(hwnd, "Other")
        return len(buf.value)

    def _GetForegroundWindow(self):
        return self.foreground

    def _DwmGetWindowAttribute(self, hwnd, attr, ref, size):
        assert attr == windows.DWMWA_CLOAKED
        if not self.dwm_ok:
            return 0x80004005  # E_FAIL
        ref._obj.value = self.cloaked if hwnd == TERM else 0
        return 0
        ref._obj.value = self.cloaked
        return 0

    # gdi32 -----------------------------------------------------------------
    def _CreateCompatibleDC(self, hdc):
        return 0x610

    def _CreateDIBSection(self, hdc, info, usage, bits, section, offset):
        header = info._obj
        self.dib_header = header
        self._buffer = (ctypes.c_ubyte * (header.biWidth * -header.biHeight * 4))()
        bits._obj.value = ctypes.addressof(self._buffer)
        self.dib = np.frombuffer(self._buffer, dtype=np.uint8).reshape(-header.biHeight, header.biWidth, 4)
        return 0x700

    def _SelectObject(self, hdc, obj):
        return 0x701

    # kernel32 --------------------------------------------------------------
    def _GetConsoleWindow(self):
        return 0

    def _CreateToolhelp32Snapshot(self, flags, pid):
        self._cursor = 0
        return 0x800

    def _Process32FirstW(self, snap, ref):
        return self._next(ref)

    def _Process32NextW(self, snap, ref):
        return self._next(ref)

    def _next(self, ref):
        if self._cursor >= len(self.processes):
            return 0
        pid, ppid, exe = self.processes[self._cursor]
        self._cursor += 1
        ref._obj.th32ProcessID, ref._obj.th32ParentProcessID, ref._obj.szExeFile = pid, ppid, exe
        return 1


@pytest.fixture
def desk() -> FakeWindows:
    return FakeWindows()


def started(desk: FakeWindows) -> windows.WinUnderlay:
    eye = windows.WinUnderlay(TERM, api=desk.api)
    assert eye.start(80, 24)
    return eye


# -- Windows: the call sequence ----------------------------------------------


def test_windows_creates_then_inserts_after_the_terminal_then_hooks_moves(desk):
    started(desk)
    names = desk.names()
    create, place = names.index("CreateWindowExW"), names.index("SetWindowPos")
    assert create < place < names.index("SetWinEventHook")
    style = desk.of("CreateWindowExW")[0][1]
    assert style == (windows.WS_EX_LAYERED | windows.WS_EX_TOOLWINDOW | windows.WS_EX_NOACTIVATE
                     | windows.WS_EX_TRANSPARENT)
    first = desk.of("SetWindowPos")[0]
    assert first[1:3] == (desk.eye, TERM)  # insert-after the terminal
    assert first[3:7] == (100, 50, 800, 450)
    assert first[7] == windows.SWP_NOACTIVATE  # placed first without showing
    lo, hi, _cb, _pid, _thread, flags = desk.hook
    assert lo == hi == windows.EVENT_OBJECT_LOCATIONCHANGE
    assert flags == windows.WINEVENT_OUTOFCONTEXT | windows.WINEVENT_SKIPOWNPROCESS


def test_windows_every_placement_is_after_the_terminal_and_never_activates(desk):
    eye = started(desk)
    eye.visible()
    for call in desk.of("SetWindowPos"):
        hwnd, after, *_rest, flags = call[1:]
        if flags & windows.SWP_HIDEWINDOW:
            continue
        assert after == TERM
        assert flags & windows.SWP_NOACTIVATE
        assert not flags & windows.SWP_NOZORDER
    assert desk.order.index(TERM) + 1 == desk.order.index(desk.eye)
    assert eye.visible() and desk.violations == 0


def test_windows_a_location_event_moves_the_eye_after_the_terminal(desk):
    eye = started(desk)
    before = len(desk.of("SetWindowPos"))
    desk.client[:] = [300, 120, 640, 360]
    callback = desk.hook[2]
    callback(0x55, windows.EVENT_OBJECT_LOCATIONCHANGE, TERM, windows.OBJID_WINDOW, 0, 0, 0)
    assert eye.visible()
    moved = desk.of("SetWindowPos")[before:]
    assert moved and moved[-1][1:7] == (desk.eye, TERM, 300, 120, 640, 360)
    assert eye.size() == (640 // CELL_W, 360 // CELL_H)


def test_windows_events_for_other_windows_or_objects_do_nothing(desk):
    eye = started(desk)
    eye.visible()
    before = len(desk.of("SetWindowPos"))
    desk.client[:] = [1, 1, 100, 100]
    callback = desk.hook[2]
    callback(0x55, windows.EVENT_OBJECT_LOCATIONCHANGE, 0x2000, windows.OBJID_WINDOW, 0, 0, 0)
    callback(0x55, windows.EVENT_OBJECT_LOCATIONCHANGE, TERM, 4, 0, 0, 0)  # a caret, not the window
    eye.visible()
    assert len(desk.of("SetWindowPos")) == before


# -- Windows: safety rules ---------------------------------------------------


def test_windows_the_eye_is_never_shown_while_it_may_be_above_the_terminal(desk):
    desk.respect_insert_after = False  # a Windows that will not put it below
    eye = windows.WinUnderlay(TERM, api=desk.api)
    assert eye.start(80, 24)
    assert not eye.visible()
    assert desk.violations == 0


def test_windows_a_raised_terminal_hides_then_re_places_the_eye_under_it(desk):
    eye = started(desk)
    assert eye.visible()
    desk.order.remove(TERM)
    desk.order.insert(0, TERM)  # the terminal was raised; the editor now sits between
    assert desk.order.index(desk.eye) - desk.order.index(TERM) != 1
    assert eye.visible()
    assert desk.order.index(desk.eye) - desk.order.index(TERM) == 1
    assert desk.violations == 0
    hides = [c for c in desk.of("SetWindowPos") if c[7] & windows.SWP_HIDEWINDOW]
    assert hides, "it went out of sight before being moved"


def test_windows_minimised_terminal_hides_the_eye_and_restoring_shows_it(desk):
    eye = started(desk)
    assert eye.visible()
    desk.iconic = True
    assert not eye.visible() and eye.alive()
    assert desk.eye not in desk.visible
    desk.iconic = False
    assert eye.visible() and desk.eye in desk.visible


def test_windows_alive_is_false_once_the_terminal_window_is_gone(desk):
    eye = started(desk)
    assert eye.alive()
    desk.exists = False
    assert not eye.alive() and not eye.visible()


def test_windows_start_refuses_without_a_window_an_api_or_a_live_terminal(desk, monkeypatch):
    assert not windows.WinUnderlay(None, api=desk.api).start(80, 24)
    desk.exists = False
    assert not windows.WinUnderlay(TERM, api=desk.api).start(80, 24)
    assert desk.of("CreateWindowExW") == []
    monkeypatch.setattr(windows, "load_api", lambda: None)  # what Linux gets
    assert not windows.WinUnderlay(TERM).start(80, 24)


def test_windows_size_defaults_before_start_and_follows_the_client_area(desk):
    assert windows.WinUnderlay(TERM, api=desk.api).size() == (80, 24)
    assert started(desk).size() == (160, 50)


def test_windows_close_releases_everything_and_is_repeatable(desk):
    eye = started(desk)
    eye.visible()
    eye.draw(np.full((5, 5), "@", dtype="<U1"), np.full((5, 5, 3), 200, dtype=np.uint8))
    eye.close()
    eye.close()
    names = desk.names()
    for name in ("UnhookWinEvent", "DeleteObject", "DeleteDC", "DestroyWindow", "ReleaseDC"):
        assert names.count(name) == 1, name
    assert not eye.visible()


def test_windows_a_terminal_on_another_virtual_desktop_hides_the_eye(desk):
    eye = started(desk)
    assert eye.visible()
    desk.cloaked = 2  # DWM_CLOAKED_SHELL: another virtual desktop; IsWindowVisible is still true
    assert not eye.visible() and eye.alive()
    assert desk.eye not in desk.visible
    before = len(desk.of("UpdateLayeredWindow"))
    eye.draw(np.full((5, 5), "#", dtype="<U1"), np.full((5, 5, 3), 90, dtype=np.uint8))
    assert len(desk.of("UpdateLayeredWindow")) == before
    desk.cloaked = 0
    assert eye.visible()


def test_windows_when_dwm_cannot_say_the_terminal_counts_as_not_cloaked(desk):
    desk.dwm_ok = False
    assert started(desk).visible()
    no_dwm = FakeWindows()
    no_dwm.api = windows.Api(no_dwm.user32, no_dwm.gdi32, no_dwm.kernel32)
    assert started(no_dwm).visible()


def test_windows_every_frame_is_presented_at_exactly_the_terminals_size(desk):
    eye = started(desk)
    big = (np.full((50, 160), "#", dtype="<U1"), np.full((50, 160, 3), 90, dtype=np.uint8))
    eye.draw(*big)
    assert desk.layered.size == (800, 450)
    desk.client[2:] = [300, 180]  # the terminal shrank; the loop still holds the old grid
    desk.hook[2](0x55, windows.EVENT_OBJECT_LOCATIONCHANGE, TERM, 0, 0, 0, 0)
    eye.visible()
    eye.draw(*big)
    assert desk.layered.size == (300, 180) and desk.layered.pos == (100, 50)
    eye.draw(np.full((60, 200), "#", dtype="<U1"), np.full((60, 200, 3), 90, dtype=np.uint8))
    assert desk.layered.size == (300, 180)  # a grid bigger than the window is cropped
    assert desk.layered.pixels.shape[:2] == (180, 300)


# -- Windows: drawing ----------------------------------------------------------


def test_windows_draws_a_32_bit_dib_and_presents_it_with_per_pixel_alpha(desk):
    eye = started(desk)
    assert eye.visible()
    glyphs = np.full((50, 160), " ", dtype="<U1")
    glyphs[3, 4] = "@"
    colours = np.zeros((50, 160, 3), dtype=np.uint8)
    colours[3, 4] = (200, 100, 50)  # R, G, B
    eye.draw(glyphs, colours)
    header = desk.dib_header
    assert (header.biBitCount, header.biWidth, header.biHeight) == (32, 800, -450)  # top-down
    shown = desk.layered
    assert shown.flags == windows.ULW_ALPHA
    assert (shown.blend.BlendOp, shown.blend.SourceConstantAlpha, shown.blend.AlphaFormat) == (
        windows.AC_SRC_OVER, 255, windows.AC_SRC_ALPHA)
    assert shown.pos == (100, 50) and shown.size == (800, 450)
    assert (shown.pixels[..., 3] == 255).all()  # opaque everywhere
    cell = shown.pixels[3 * CELL_H:4 * CELL_H, 4 * CELL_W:5 * CELL_W, :3]
    assert cell[..., 2].max() > cell[..., 0].max()  # BGRA: red is the third byte


def test_windows_one_present_per_frame_and_none_while_hidden(desk):
    eye = started(desk)
    glyphs, colours = np.full((50, 160), "#", dtype="<U1"), np.full((50, 160, 3), 90, dtype=np.uint8)
    eye.draw(glyphs, colours)
    eye.draw(glyphs, colours)
    eye.draw(glyphs, colours)
    assert len(desk.of("UpdateLayeredWindow")) == 3  # one present per frame
    assert len(desk.of("CreateDIBSection")) == 1  # one DIB, reused
    desk.iconic = True
    eye.visible()
    before = len(desk.of("UpdateLayeredWindow"))
    eye.draw(glyphs, colours)
    assert len(desk.of("UpdateLayeredWindow")) == before


def test_windows_a_resize_makes_a_new_dib_of_the_new_size(desk):
    eye = started(desk)
    eye.visible()
    glyphs, colours = np.full((10, 10), "#", dtype="<U1"), np.full((10, 10, 3), 90, dtype=np.uint8)
    eye.draw(glyphs, colours)
    desk.client[2:] = [400, 200]
    desk.hook[2](0x55, windows.EVENT_OBJECT_LOCATIONCHANGE, TERM, 0, 0, 0, 0)
    eye.visible()
    eye.draw(glyphs, colours)
    assert len(desk.of("CreateDIBSection")) == 2
    assert desk.dib_header.biWidth == 400 and desk.dib_header.biHeight == -200
    assert len(desk.of("DeleteObject")) == 1


# -- Windows: finding the terminal -------------------------------------------

# explorer(1) > WindowsTerminal(100) > pwsh(200) > faraday(300) > eye(400); an editor (500)
TREE = {400: 300, 300: 200, 200: 100, 100: 1, 500: 1}


def test_windows_the_window_comes_from_the_parent_chain_and_class():
    windows_ = [(0xA, 500, "Chrome_WidgetWin_1"), (0xB, 100, "CASCADIA_HOSTING_WINDOW_CLASS")]
    assert windows.find_terminal_window(400, windows_, parent_of=TREE.get) == 0xB


def test_windows_a_known_terminal_process_counts_without_a_known_class():
    windows_ = [(0xA, 100, "SomeOtherClass")]
    exe = {100: "alacritty.exe"}.get
    assert windows.find_terminal_window(400, windows_, parent_of=TREE.get, exe_of=lambda p: exe(p, "")) == 0xA


def test_windows_an_unrelated_or_non_terminal_window_is_never_picked():
    assert windows.find_terminal_window(400, [(0xA, 500, "ConsoleWindowClass")], parent_of=TREE.get) is None
    assert windows.find_terminal_window(400, [(0xA, 100, "Notepad")], parent_of=TREE.get) is None
    assert windows.find_terminal_window(400, [], parent_of=TREE.get) is None


def test_windows_find_terminal_walks_the_real_snapshot_and_window_list(desk):
    desk.processes = [(100, 1, "WindowsTerminal.exe"), (200, 100, "pwsh.exe"), (400, 200, "python.exe")]
    desk.classes = {0x2000: "Chrome_WidgetWin_1", TERM: "CASCADIA_HOSTING_WINDOW_CLASS"}
    desk.owners = {0x2000: 500, TERM: 100}
    hwnd, why = windows.find_terminal(400, api=desk.api)
    assert (hwnd, why) == (TERM, "")


def test_windows_find_terminal_says_why_when_there_is_none(desk):
    desk.processes = [(400, 1, "python.exe")]
    hwnd, why = windows.find_terminal(400, api=desk.api)
    assert hwnd is None and "no console host" in why


def test_windows_find_terminal_is_not_windows_elsewhere():
    if sys.platform != "win32":
        assert windows.find_terminal() == (None, "not Windows")
        assert windows.load_api() is None


# -- a fake macOS ---------------------------------------------------------------


class FakeMac:
    """AppKit, Quartz, Foundation and objc over one desktop: a front-to-back list
    of window numbers and each terminal-owned window's bounds."""

    TERM = 4001

    def __init__(self) -> None:
        self.log: list[tuple] = []
        self.entries = {
            9001: {"kCGWindowOwnerPID": 900, "kCGWindowOwnerName": "Safari", "kCGWindowLayer": 0,
                   "kCGWindowBounds": {"X": 0, "Y": 0, "Width": 500, "Height": 500}},
            self.TERM: {"kCGWindowOwnerPID": 100, "kCGWindowOwnerName": "iTerm2", "kCGWindowLayer": 0,
                        "kCGWindowBounds": {"X": 100, "Y": 80, "Width": 800, "Height": 450}},
            9002: {"kCGWindowOwnerPID": 901, "kCGWindowOwnerName": "Finder", "kCGWindowLayer": 0,
                   "kCGWindowBounds": {"X": 0, "Y": 0, "Width": 300, "Height": 300}},
            9100: {"kCGWindowOwnerPID": 902, "kCGWindowOwnerName": "Window Server", "kCGWindowLayer": 25,
                   "kCGWindowBounds": {"X": 0, "Y": 0, "Width": 1440, "Height": 24}},
        }
        self.order = [9100, 9001, self.TERM, 9002]  # front to back
        self.onscreen = {9100, 9001, self.TERM, 9002}
        self.respect_order = True
        self.windows: list[Any] = []
        mac = self
        self.app = SimpleNamespace(
            setActivationPolicy_=lambda p: mac.log.append(("setActivationPolicy_", p)),
            nextEventMatchingMask_untilDate_inMode_dequeue_=lambda *a: None,
            sendEvent_=lambda e: None)
        self.AppKit = SimpleNamespace(
            NSApplication=SimpleNamespace(sharedApplication=lambda: mac.app),
            NSWindow=self._window_class(), NSImageView=self._view_class(),
            NSImage=SimpleNamespace(alloc=lambda: SimpleNamespace(
                initWithCGImage_size_=lambda img, size: SimpleNamespace(image=img, size=size))),
            NSScreen=SimpleNamespace(screens=lambda: [SimpleNamespace(
                frame=lambda: SimpleNamespace(size=SimpleNamespace(height=1000)))]),
            NSMakeRect=lambda *a: tuple(a), NSMakeSize=lambda *a: tuple(a), NSEventMaskAny=2**64 - 1)
        self.Quartz = SimpleNamespace(
            kCGWindowListOptionAll=0, kCGWindowListOptionOnScreenOnly=1,
            kCGWindowListExcludeDesktopElements=16, kCGNullWindowID=0,
            CGWindowListCopyWindowInfo=self._list,
            CGDataProviderCreateWithCFData=lambda data: ("provider", data),
            CGColorSpaceCreateDeviceRGB=lambda: "rgb",
            CGImageCreate=self._image, kCGImageAlphaNoneSkipLast=5, kCGBitmapByteOrderDefault=0,
            kCGRenderingIntentDefault=0)
        self.Foundation = SimpleNamespace(
            NSData=SimpleNamespace(dataWithBytes_length_=lambda b, n: b),
            NSDate=SimpleNamespace(distantPast=lambda: "past"), NSDefaultRunLoopMode="default")

        @contextlib.contextmanager
        def pool():
            yield

        self.objc = SimpleNamespace(autorelease_pool=pool)
        self.cocoa = macos.Cocoa(self.AppKit, self.Quartz, self.Foundation, self.objc)
        self.images: list[Any] = []

    def _list(self, options, _wid):
        out = []
        for number in self.order:
            if options & 1 and number not in self.onscreen:
                continue
            entry = dict(self.entries[number], kCGWindowNumber=number)
            entry["kCGWindowIsOnscreen"] = number in self.onscreen
            out.append(entry)
        for number, entry in self.entries.items():  # the minimised/off-Space ones are listed too
            if number not in self.order and not options & 1:
                out.append(dict(entry, kCGWindowNumber=number, kCGWindowIsOnscreen=False))
        return out

    def _image(self, w, h, bits, bpp, stride, space, info, provider, decode, interp, intent):
        image = SimpleNamespace(w=w, h=h, bits=bits, bpp=bpp, stride=stride, info=info, data=provider[1])
        self.images.append(image)
        return image

    def _window_class(self):
        mac = self

        class Window:
            number = 9500

            @classmethod
            def alloc(cls):
                return cls()

            def __init__(self):
                self.frame = None

            def initWithContentRect_styleMask_backing_defer_(self, rect, style, backing, defer):
                self.frame = rect
                mac.windows.append(self)
                mac.log.append(("initWithContentRect", rect, style, backing, defer))
                return self

            def windowNumber(self):
                return self.number

            def orderWindow_relativeTo_(self, mode, other):
                mac.log.append(("orderWindow_relativeTo_", mode, other))
                mac.onscreen.add(self.number)
                mac.entries.setdefault(self.number, {
                    "kCGWindowOwnerPID": 1, "kCGWindowOwnerName": "python", "kCGWindowLayer": 0,
                    "kCGWindowBounds": {"X": 0, "Y": 0, "Width": 1, "Height": 1}})
                if mac.respect_order:
                    if self.number in mac.order:
                        mac.order.remove(self.number)
                    mac.order.insert(mac.order.index(other) + (1 if mode == -1 else 0), self.number)
                elif self.number not in mac.order:
                    mac.order.insert(0, self.number)  # ends up on top

            def orderOut_(self, _):
                mac.log.append(("orderOut_", None))
                mac.onscreen.discard(self.number)

            def setFrame_display_(self, frame, display):
                self.frame = frame
                mac.log.append(("setFrame_display_", frame, display))

            def close(self):
                mac.log.append(("close",))

            def displayIfNeeded(self):
                mac.log.append(("displayIfNeeded",))

            def __getattr__(self, name):  # a setter: setIgnoresMouseEvents_ and the like
                if name.startswith("set") and name.endswith("_"):
                    return lambda value: mac.log.append((name, value))
                raise AttributeError(name)  # makeKey*, orderFront*, activate...: never available

        return Window

    def _view_class(self):
        mac = self

        class View:
            @classmethod
            def alloc(cls):
                return cls()

            def initWithFrame_(self, frame):
                self.frame, self.image = frame, None
                return self

            def setImageScaling_(self, scaling):
                pass

            def setFrame_(self, frame):
                self.frame = frame

            def setImage_(self, image):
                self.image = image
                mac.log.append(("setImage_", image))

        return View

    def names(self) -> list[str]:
        return [entry[0] for entry in self.log]

    def eye_gap(self) -> int:
        shown = [n for n in self.order if n in self.onscreen and self.entries[n]["kCGWindowLayer"] == 0]
        return shown.index(9500) - shown.index(self.TERM)


@pytest.fixture
def mac() -> FakeMac:
    return FakeMac()


def mac_started(mac: FakeMac) -> macos.MacUnderlay:
    eye = macos.MacUnderlay(mac.TERM, cocoa=mac.cocoa)
    assert eye.start(80, 24)
    return eye


# -- macOS: the call sequence and safety rules --------------------------------


def test_macos_creates_a_borderless_click_through_window_ordered_below_the_terminal(mac):
    mac_started(mac)
    names = mac.names()
    assert names.index("setActivationPolicy_") < names.index("initWithContentRect")
    assert ("setActivationPolicy_", macos.NS_POLICY_ACCESSORY) in mac.log  # no Dock icon
    _n, rect, style, _backing, defer = next(e for e in mac.log if e[0] == "initWithContentRect")
    assert style == 0 and defer is False  # borderless
    assert rect == (100, 1000 - 80 - 450, 800, 450)  # Quartz top-left to Cocoa bottom-left
    assert ("setIgnoresMouseEvents_", True) in mac.log
    assert names.index("initWithContentRect") < names.index("orderWindow_relativeTo_")
    assert ("orderWindow_relativeTo_", macos.NS_WINDOW_BELOW, mac.TERM) in mac.log
    assert mac.eye_gap() == 1


def test_macos_never_asks_for_key_focus_or_the_front(mac):
    eye = mac_started(mac)
    eye.visible()
    eye.draw(np.full((5, 5), "@", dtype="<U1"), np.full((5, 5, 3), 200, dtype=np.uint8))
    assert not {n for n in mac.names() if n.startswith(("makeKey", "orderFront", "activate"))}


def test_macos_follows_the_terminal_when_it_moves_or_resizes(mac):
    eye = mac_started(mac)
    mac.entries[mac.TERM]["kCGWindowBounds"] = {"X": 300, "Y": 120, "Width": 640, "Height": 360}
    assert eye.visible()
    assert ("setFrame_display_", (300, 1000 - 120 - 360, 640, 360), False) in mac.log
    assert eye.size() == (640 // CELL_W, 360 // CELL_H)


def test_macos_a_raised_terminal_has_the_eye_hidden_then_put_back_under_it(mac):
    eye = mac_started(mac)
    mac.order.remove(mac.TERM)
    mac.order.insert(1, mac.TERM)  # raised above Safari; eye is now two windows down
    mac.order.remove(9500)
    mac.order.insert(mac.order.index(mac.TERM) + 2, 9500)
    assert eye.visible()
    assert mac.eye_gap() == 1
    assert "orderOut_" in mac.names()


def test_macos_the_eye_stays_hidden_if_it_cannot_be_put_directly_below(mac):
    mac.respect_order = False  # the window server puts it on top
    eye = macos.MacUnderlay(mac.TERM, cocoa=mac.cocoa)
    eye.start(80, 24)
    assert not eye.visible()
    assert 9500 not in mac.onscreen  # it was taken off screen again


def test_macos_minimised_terminal_hides_the_eye_and_restoring_shows_it(mac):
    eye = mac_started(mac)
    assert eye.visible()
    mac.onscreen.discard(mac.TERM)
    assert not eye.visible() and eye.alive()
    assert 9500 not in mac.onscreen
    mac.onscreen.add(mac.TERM)
    assert eye.visible() and mac.eye_gap() == 1


def test_macos_alive_is_false_once_the_terminal_window_is_gone(mac):
    eye = mac_started(mac)
    assert eye.alive()
    mac.order.remove(mac.TERM)
    del mac.entries[mac.TERM]
    mac.onscreen.discard(mac.TERM)
    assert not eye.alive() and not eye.visible()


def test_macos_start_refuses_without_a_window_pyobjc_or_a_terminal_window(mac, monkeypatch):
    assert not macos.MacUnderlay(None, cocoa=mac.cocoa).start(80, 24)
    assert not macos.MacUnderlay(31337, cocoa=mac.cocoa).start(80, 24)
    assert mac.windows == []
    monkeypatch.setattr(macos, "load_cocoa", lambda: (None, macos.INSTALL_HINT))
    assert not macos.MacUnderlay(mac.TERM).start(80, 24)


def test_macos_draws_a_cgimage_of_the_atlas_frame_into_the_image_view(mac):
    eye = mac_started(mac)
    glyphs = np.full((50, 160), " ", dtype="<U1")
    glyphs[3, 4] = "@"
    colours = np.zeros((50, 160, 3), dtype=np.uint8)
    colours[3, 4] = (200, 100, 50)
    assert eye.visible()
    eye.draw(glyphs, colours)
    (image,) = mac.images
    assert (image.w, image.h, image.bits, image.bpp, image.stride) == (800, 450, 8, 32, 3200)
    assert image.info == 5  # kCGImageAlphaNoneSkipLast
    pixels = np.frombuffer(image.data, dtype=np.uint8).reshape(450, 800, 4)
    cell = pixels[3 * CELL_H:4 * CELL_H, 4 * CELL_W:5 * CELL_W]
    assert cell[..., 0].max() > cell[..., 2].max()  # RGBA: red first
    assert mac.names().count("setImage_") == 1
    assert eye._view.image.size == (800, 450)


def test_macos_a_grid_bigger_than_the_terminal_is_cropped_to_its_bounds(mac):
    eye = mac_started(mac)
    mac.entries[mac.TERM]["kCGWindowBounds"] = {"X": 100, "Y": 80, "Width": 300, "Height": 180}
    assert eye.visible()
    eye.draw(np.full((60, 200), "#", dtype="<U1"), np.full((60, 200, 3), 90, dtype=np.uint8))
    (image,) = mac.images
    assert (image.w, image.h) == (300, 180)
    assert eye._view.image.size == (300, 180)


def test_macos_does_not_draw_while_hidden(mac):
    eye = mac_started(mac)
    mac.onscreen.discard(mac.TERM)
    eye.visible()
    eye.draw(np.full((5, 5), "@", dtype="<U1"), np.full((5, 5, 3), 200, dtype=np.uint8))
    assert mac.images == []


def test_macos_close_takes_the_window_off_screen_and_is_repeatable(mac):
    eye = mac_started(mac)
    eye.close()
    eye.close()
    assert mac.names().count("close") == 1 and 9500 not in mac.onscreen
    assert not eye.visible()


# -- macOS: finding the terminal and PyObjC -------------------------------------

PTREE = {400: 300, 300: 200, 200: 100, 100: 1, 900: 1}


def _entries(*rows):
    return [{"kCGWindowNumber": n, "kCGWindowOwnerPID": pid, "kCGWindowOwnerName": name,
             "kCGWindowLayer": layer} for n, pid, name, layer in rows]


def test_macos_the_front_window_of_an_ancestors_terminal_app_is_picked():
    entries = _entries((1, 900, "Safari", 0), (2, 100, "iTerm2", 0), (3, 100, "iTerm2", 0))
    assert macos.pick_terminal_window(400, entries, parent_of=PTREE.get) == (2, "")


@pytest.mark.parametrize("app", macos.TERMINAL_APPS)
def test_macos_every_known_terminal_app_is_accepted(app):
    assert macos.pick_terminal_window(400, _entries((7, 100, app, 0)), parent_of=PTREE.get) == (7, "")


def test_macos_other_apps_and_other_layers_are_never_picked():
    assert macos.pick_terminal_window(400, _entries((1, 900, "iTerm2", 0)), parent_of=PTREE.get)[0] is None
    assert macos.pick_terminal_window(400, _entries((1, 100, "iTerm2", 25)), parent_of=PTREE.get)[0] is None
    number, why = macos.pick_terminal_window(400, _entries((1, 200, "Xcode", 0)), parent_of=PTREE.get)
    assert number is None and "Xcode" in why
    assert macos.pick_terminal_window(400, [], parent_of=PTREE.get)[1] == "no window found for this terminal"


def test_macos_missing_pyobjc_is_a_reason_not_an_error(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    for name in ("AppKit", "Quartz", "Foundation", "objc"):
        monkeypatch.setitem(sys.modules, name, None)  # import raises ImportError
    assert macos.load_cocoa() == (None, macos.INSTALL_HINT)
    ok, why = macos.check()
    assert not ok and "PyObjC" in why and "faraday[macos]" in why
    assert macos.macos_ok() is False
    probes = run.RealProbes()
    assert probes.macos_ok() is False and "PyObjC" in probes.macos_why()
    assert not macos.MacUnderlay(5).start(80, 24)


def test_macos_find_terminal_and_check_with_a_fake_pyobjc(mac, monkeypatch):
    monkeypatch.setattr(macos, "parent_pid", PTREE.get)
    monkeypatch.setattr(macos, "pick_terminal_window", lambda pid, entries, **kw: (
        mac.TERM if any(e["kCGWindowNumber"] == mac.TERM for e in entries) else None, ""))
    assert macos.find_terminal(400, cocoa=mac.cocoa) == (mac.TERM, "")


# -- registry, probes, and nothing imported on Linux ----------------------------


@pytest.mark.parametrize(("platform", "module"), [
    ("win32", "windows"), ("darwin", "macos"), ("linux", "x11"), ("freebsd14", "x11")])
def test_underlay_resolves_to_the_platforms_module(monkeypatch, platform, module):
    monkeypatch.setattr(sys, "platform", platform)
    assert run._module_for("underlay") == module
    assert run._module_for("image") == "kitty"


def test_both_modules_offer_a_factory_the_registry_can_find():
    assert callable(windows.create) and callable(macos.create)


def test_the_windows_probe_reports_the_window_and_the_reason(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(windows, "find_terminal", lambda *a, **k: (0x1234, ""))
    probes = run.RealProbes()
    assert probes.windows_terminal_hwnd() == 0x1234
    pick = choose.choose({}, "win32", probes, "auto")
    assert pick.backend == "underlay" and "0x1234" in pick.reason
    monkeypatch.setattr(windows, "find_terminal", lambda *a, **k: (None, "no console host"))
    probes = run.RealProbes()
    assert probes.windows_terminal_hwnd() is None
    pick = choose.choose({}, "win32", probes, "auto")
    assert pick.backend != "underlay" and "no console host" in pick.reason


def test_the_macos_probe_reports_the_reason_when_the_underlay_is_unusable(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(macos, "check", lambda *a: (False, macos.INSTALL_HINT))
    probes = run.RealProbes()
    pick = choose.choose({}, "darwin", probes, "auto")
    assert pick.backend != "underlay" and "PyObjC" in pick.reason
    monkeypatch.setattr(macos, "check", lambda *a: (True, ""))
    assert choose.choose({}, "darwin", run.RealProbes(), "auto").backend == "underlay"


def test_the_real_probes_say_no_on_the_wrong_platform():
    if sys.platform not in ("darwin", "win32"):
        probes = run.RealProbes()
        assert probes.macos_ok() is False and probes.windows_terminal_hwnd() is None


def test_importing_the_modules_loads_no_pyobjc_and_no_windows_dlls():
    code = (
        "import sys, ctypes\n"
        "import faraday_ops.eye.macos, faraday_ops.eye.windows\n"
        "loaded = [m for m in ('AppKit', 'Quartz', 'Foundation', 'objc', 'Xlib') if m in sys.modules]\n"
        "assert not loaded, loaded\n"
        "assert not hasattr(ctypes, 'windll') or sys.platform == 'win32'\n"
        "print('clean')\n"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=False)
    assert out.stdout.strip() == "clean", out.stderr


def test_pyobjc_is_an_optional_extra_never_a_dependency():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    deps = text.split("dependencies = [", 1)[1].split("]", 1)[0]
    assert "pyobjc" not in deps.lower()
    extra = text.split("[project.optional-dependencies]", 1)[1].split("\n[", 1)[0]
    assert "pyobjc-framework-Cocoa" in extra and "pyobjc-framework-Quartz" in extra


# -- the atlas painter ----------------------------------------------------------

from faraday_ops.eye import atlas  # noqa: E402
from faraday_ops.eye.x11 import BACKGROUND, GLYPHS  # noqa: E402


def solid_tiles() -> np.ndarray:
    tiles = np.zeros((len(GLYPHS), CELL_H, CELL_W), dtype=np.uint8)
    tiles[1:] = 255
    return tiles


def test_atlas_full_coverage_is_the_cell_colour_and_blank_is_the_background():
    painter = atlas.AtlasPainter("rgba", tiles=solid_tiles())
    glyphs = np.array([["@", " "]], dtype="<U1")
    colours = np.array([[[200, 100, 50], [200, 100, 50]]], dtype=np.uint8)
    frame = painter.paint(glyphs, colours, 3 * CELL_W, CELL_H + 2)
    assert (frame[:CELL_H, :CELL_W] == (200, 100, 50, 255)).all()
    assert (frame[:CELL_H, CELL_W:2 * CELL_W] == (*BACKGROUND, 255)).all()  # blank inside the grid
    assert (frame[:, 2 * CELL_W:] == (*BACKGROUND, 255)).all()  # the margin: no seam
    assert (frame[CELL_H:] == (*BACKGROUND, 255)).all()
    bgra = atlas.AtlasPainter("bgra", tiles=solid_tiles()).paint(glyphs, colours)
    assert tuple(bgra[0, 0]) == (50, 100, 200, 255)
    assert tuple(bgra[0, CELL_W]) == (BACKGROUND[2], BACKGROUND[1], BACKGROUND[0], 255)


def test_atlas_partial_coverage_is_between_background_and_colour():
    tiles = solid_tiles()
    tiles[1] = 128
    frame = atlas.AtlasPainter("rgba", tiles=tiles).paint(
        np.array([[GLYPHS[1]]], dtype="<U1"), np.array([[[205, 106, 11]]], dtype=np.uint8))
    assert tuple(frame[0, 0, :3]) == (105, 56, 11)  # halfway, within the shift's rounding


def test_atlas_matches_the_cairo_painter_when_pycairo_is_present():
    from faraday_ops.eye import x11

    try:
        reference = x11.FramePainter(rgba=True)
    except RuntimeError:
        pytest.skip("no pycairo")
    rng = np.random.default_rng(3)
    glyphs = rng.choice(list(GLYPHS), (6, 9)).astype("<U1")
    colours = rng.integers(0, 256, (6, 9, 3), dtype=np.uint8)
    expected = reference.paint(glyphs, colours).copy()
    ours = atlas.AtlasPainter("rgba").paint(glyphs, colours)
    assert ours.shape == expected.shape
    assert np.abs(ours.astype(int) - expected.astype(int))[..., :3].max() <= 2


def test_atlas_crops_to_the_size_asked_for():
    painter = atlas.AtlasPainter("rgba", tiles=solid_tiles())
    frame = painter.paint(np.full((10, 10), "@", dtype="<U1"), np.full((10, 10, 3), 90, dtype=np.uint8),
                          3 * CELL_W + 2, 2 * CELL_H + 1)
    assert frame.shape == (2 * CELL_H + 1, 3 * CELL_W + 2, 4)
    assert (frame[:2 * CELL_H, :3 * CELL_W, :3] == 90).all()
    assert (frame[2 * CELL_H:] == (*BACKGROUND, 255)).all() and (frame[:, 3 * CELL_W:] == (*BACKGROUND, 255)).all()


def test_atlas_an_incremental_repaint_equals_a_full_one_and_leaves_other_cells_alone():
    rng = np.random.default_rng(5)
    glyphs = rng.choice(list(GLYPHS), (8, 12)).astype("<U1")
    colours = rng.integers(0, 256, (8, 12, 3), dtype=np.uint8)
    out = np.zeros((8 * CELL_H, 12 * CELL_W, 4), dtype=np.uint8)
    painter = atlas.AtlasPainter("bgra", tiles=solid_tiles())
    painter.paint(glyphs, colours, out=out)
    out[0, 0] = (1, 2, 3, 4)  # a marker in a cell that will not change
    next_glyphs, next_colours = glyphs.copy(), colours.copy()
    next_glyphs[5, 7] = "@" if glyphs[5, 7] != "@" else "."
    next_colours[2, 3] = (9, 9, 9)  # a colour change on an inked cell...
    next_glyphs[2, 3] = "#"
    painter.paint(next_glyphs, next_colours, out=out)
    assert tuple(out[0, 0]) == (1, 2, 3, 4)  # untouched, so it was not repainted
    fresh = atlas.AtlasPainter("bgra", tiles=solid_tiles()).paint(next_glyphs, next_colours)
    assert (out[CELL_H:] == fresh[CELL_H:]).all()
    assert (out[:CELL_H, CELL_W:] == fresh[:CELL_H, CELL_W:]).all()


def test_atlas_a_new_buffer_or_grid_is_painted_in_full():
    painter = atlas.AtlasPainter("rgba", tiles=solid_tiles())
    glyphs, colours = np.full((4, 4), "@", dtype="<U1"), np.full((4, 4, 3), 70, dtype=np.uint8)
    painter.paint(glyphs, colours, out=np.zeros((4 * CELL_H, 4 * CELL_W, 4), dtype=np.uint8))
    other = np.zeros((4 * CELL_H, 4 * CELL_W, 4), dtype=np.uint8)
    painter.paint(glyphs, colours, out=other)
    assert (other[..., :3] == 70).all()
    bigger = painter.paint(np.full((5, 5), "@", dtype="<U1"), np.full((5, 5, 3), 70, dtype=np.uint8))
    assert bigger.shape[:2] == (5 * CELL_H, 5 * CELL_W) and (bigger[..., :3] == 70).all()
