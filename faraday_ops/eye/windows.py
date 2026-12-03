"""The Windows underlay: the eye in its own window, directly beneath the terminal.

Like the X11 one (`x11.py`), this relies on a translucent terminal: a window
kept just below it, with the same position and size, shows through as the
terminal's background. The window

- is layered, a tool window, no-activate and transparent to input
  (`WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT`),
  so it never takes focus or clicks and is not in the taskbar or Alt-Tab;
- is placed with `SetWindowPos(eye, hwnd_terminal, ..., SWP_NOACTIVATE)`: the
  terminal is the "insert after" window, which puts the eye directly beneath it;
- is hidden unless `GetWindow(terminal, GW_HWNDNEXT)` is the eye, and while the
  terminal is minimised, so it can never cover the terminal's text;
- follows the terminal: `SetWinEventHook(EVENT_OBJECT_LOCATIONCHANGE)` flags a
  move or resize, and the next `visible()` re-reads the client area and moves;
- is drawn into a 32-bit DIB section by `AtlasPainter` (the glyph atlas, no
  per-cell text calls) and presented with `UpdateLayeredWindow`, per-pixel
  alpha fully opaque.

Nothing here touches ctypes' Windows parts at import time. The Windows
functions are reached through `load_api()`, which returns None elsewhere; the
tests pass fakes. This module has not been run on Windows.
"""
from __future__ import annotations

import contextlib
import ctypes
import os
import sys
from collections.abc import Callable, Iterable
from ctypes import wintypes
from typing import Any, NamedTuple

import numpy as np

from faraday_ops.eye.atlas import AtlasPainter
from faraday_ops.eye.x11 import CELL_H, CELL_W

# Window styles and calls (values fixed by the Win32 headers).
WS_POPUP = 0x80000000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
EX_STYLE = WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SWP_HIDEWINDOW = 0x0080

GW_HWNDNEXT = 2  # the window below
GA_ROOTOWNER = 3
PM_REMOVE = 1
ULW_ALPHA = 2
AC_SRC_OVER = 0
AC_SRC_ALPHA = 1
DIB_RGB_COLORS = 0
EVENT_OBJECT_LOCATIONCHANGE = 0x800B
OBJID_WINDOW = 0
WINEVENT_OUTOFCONTEXT = 0
WINEVENT_SKIPOWNPROCESS = 2
TH32CS_SNAPPROCESS = 0x2
DWMWA_CLOAKED = 14
INVALID_HANDLE = ctypes.c_void_p(-1).value

WINDOW_CLASSES = ("CASCADIA_HOSTING_WINDOW_CLASS", "ConsoleWindowClass")
TERMINAL_EXES = (  # lower case
    "windowsterminal.exe", "wt.exe", "conhost.exe", "openconsole.exe",
    "alacritty.exe", "wezterm-gui.exe", "kitty.exe", "mintty.exe",
)


class Api(NamedTuple):
    user32: Any
    gdi32: Any
    kernel32: Any
    dwmapi: Any = None  # for DWMWA_CLOAKED; None when it cannot be loaded


class _BlendFunction(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


class _Msg(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("message", wintypes.UINT), ("wParam", wintypes.WPARAM),
                ("lParam", wintypes.LPARAM), ("time", wintypes.DWORD), ("pt", wintypes.POINT)]


class _ProcessEntry(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]


def load_api() -> Api | None:
    """user32, gdi32 and kernel32 with their argument types declared (64-bit
    handles are not ints), or None when this is not Windows."""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    except OSError:
        return None
    H, P, U, INT = wintypes.HANDLE, ctypes.c_void_p, wintypes.UINT, ctypes.c_int
    sig: dict[Any, dict[str, tuple[Any, list[Any]]]] = {
        user32: {
            "CreateWindowExW": (wintypes.HWND, [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                                wintypes.DWORD, INT, INT, INT, INT, wintypes.HWND,
                                                wintypes.HMENU, wintypes.HINSTANCE, P]),
            "DestroyWindow": (wintypes.BOOL, [wintypes.HWND]),
            "SetWindowPos": (wintypes.BOOL, [wintypes.HWND, wintypes.HWND, INT, INT, INT, INT, U]),
            "GetWindow": (wintypes.HWND, [wintypes.HWND, U]),
            "GetTopWindow": (wintypes.HWND, [wintypes.HWND]),
            "GetAncestor": (wintypes.HWND, [wintypes.HWND, U]),
            "IsWindow": (wintypes.BOOL, [wintypes.HWND]),
            "IsIconic": (wintypes.BOOL, [wintypes.HWND]),
            "IsWindowVisible": (wintypes.BOOL, [wintypes.HWND]),
            "GetClientRect": (wintypes.BOOL, [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]),
            "ClientToScreen": (wintypes.BOOL, [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]),
            "GetWindowThreadProcessId": (wintypes.DWORD, [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]),
            "GetClassNameW": (INT, [wintypes.HWND, wintypes.LPWSTR, INT]),
            "GetForegroundWindow": (wintypes.HWND, []),
            "GetDC": (wintypes.HDC, [wintypes.HWND]),
            "ReleaseDC": (INT, [wintypes.HWND, wintypes.HDC]),
            "UpdateLayeredWindow": (wintypes.BOOL, [wintypes.HWND, wintypes.HDC,
                                                    ctypes.POINTER(wintypes.POINT),
                                                    ctypes.POINTER(wintypes.SIZE), wintypes.HDC,
                                                    ctypes.POINTER(wintypes.POINT), wintypes.COLORREF,
                                                    ctypes.POINTER(_BlendFunction), wintypes.DWORD]),
            "SetWinEventHook": (H, [wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE, P,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]),
            "UnhookWinEvent": (wintypes.BOOL, [H]),
            "PeekMessageW": (wintypes.BOOL, [ctypes.POINTER(_Msg), wintypes.HWND, U, U, U]),
            "DispatchMessageW": (ctypes.c_ssize_t, [ctypes.POINTER(_Msg)]),
            "SetProcessDPIAware": (wintypes.BOOL, []),
        },
        gdi32: {
            "CreateCompatibleDC": (wintypes.HDC, [wintypes.HDC]),
            "CreateDIBSection": (wintypes.HBITMAP, [wintypes.HDC, P, U, ctypes.POINTER(P), wintypes.HANDLE,
                                                    wintypes.DWORD]),
            "SelectObject": (wintypes.HGDIOBJ, [wintypes.HDC, wintypes.HGDIOBJ]),
            "DeleteObject": (wintypes.BOOL, [wintypes.HGDIOBJ]),
            "DeleteDC": (wintypes.BOOL, [wintypes.HDC]),
        },
        kernel32: {
            "GetConsoleWindow": (wintypes.HWND, []),
            "CreateToolhelp32Snapshot": (wintypes.HANDLE, [wintypes.DWORD, wintypes.DWORD]),
            "Process32FirstW": (wintypes.BOOL, [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]),
            "Process32NextW": (wintypes.BOOL, [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]),
            "CloseHandle": (wintypes.BOOL, [wintypes.HANDLE]),
        },
    }
    for lib, funcs in sig.items():
        for name, (restype, argtypes) in funcs.items():
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = restype, argtypes
    try:
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)  # type: ignore[attr-defined]
        dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
        dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, P, wintypes.DWORD]
    except (OSError, AttributeError):
        dwmapi = None
    return Api(user32, gdi32, kernel32, dwmapi)


# -- finding the terminal's window -------------------------------------------


def find_terminal_window(
    start_pid: int,
    windows: Iterable[tuple[int, int, str]],
    *,
    parent_of: Callable[[int], int | None],
    exe_of: Callable[[int], str] = lambda _pid: "",
    prefer: int | None = None,
) -> int | None:
    """The terminal window of the nearest ancestor of `start_pid` that owns one.

    `windows` is (hwnd, pid, class name) of visible top-level windows. A window
    counts when its class is a console host's (`WINDOW_CLASSES`) or its process
    is a known terminal (`TERMINAL_EXES`); an ancestor's other windows (a
    shell's own, an IDE's) never do. `prefer` wins among one process's windows.
    """
    table = list(windows)
    pid, seen = start_pid, set()
    while pid and pid > 0 and pid not in seen and len(seen) < 64:
        seen.add(pid)
        own = [hwnd for hwnd, owner, cls in table
               if owner == pid and (cls in WINDOW_CLASSES or exe_of(pid).lower() in TERMINAL_EXES)]
        if own:
            return prefer if prefer in own else own[0]
        pid = parent_of(pid) or 0
    return None


def _class_name(api: Api, hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    return buf.value if api.user32.GetClassNameW(hwnd, buf, 256) else ""


def _process_table(api: Api) -> dict[int, tuple[int, str]]:
    """pid -> (parent pid, lower-case exe name) from a Toolhelp snapshot."""
    table: dict[int, tuple[int, str]] = {}
    snap = api.kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE:
        return table
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(_ProcessEntry)
        ok = api.kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            table[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile.lower())
            ok = api.kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        api.kernel32.CloseHandle(snap)
    return table


def _hwnd_cloaked(api: Api, hwnd: int) -> bool:
    """Is `hwnd` DWM-cloaked (e.g. suspended UWP app or on another virtual desktop)?"""
    dwm = api.dwmapi
    if dwm is None:
        return False
    value = wintypes.DWORD()
    try:
        if dwm.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(value), 4) != 0:
            return False
    except Exception:  # noqa: BLE001 - an unanswerable question is "not cloaked"
        return False
    return bool(value.value)


def _visible_windows(api: Api, hwnds: Iterable[int]) -> list[tuple[int, int, str]]:
    found = []
    for hwnd in hwnds:
        if not api.user32.IsWindowVisible(hwnd) or _hwnd_cloaked(api, hwnd):
            continue
        pid = wintypes.DWORD()
        api.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        found.append((hwnd, pid.value, _class_name(api, hwnd)))
    return found


def _enum_windows(api: Api) -> list[int]:
    """Top-level windows, front to back, by walking GetWindow(GW_HWNDNEXT)
    from the top (no callback type needed)."""
    hwnds, hwnd = [], api.user32.GetTopWindow(None)
    while hwnd and hwnd not in hwnds and len(hwnds) < 4096:
        hwnds.append(hwnd)
        hwnd = api.user32.GetWindow(hwnd, GW_HWNDNEXT)
    return hwnds


def find_terminal(parent_pid: int | None = None, api: Api | None = None) -> tuple[int | None, str]:
    """(hwnd, why): the console host or terminal window this process runs in.

    Walks the parent-pid chain against the visible top-level windows (see
    `find_terminal_window`); failing that, the console window of this process
    (`GetConsoleWindow`) or the owner of its pseudo-console. A reason is given
    when there is none.
    """
    if api is None:
        if sys.platform != "win32":
            return None, "not Windows"
        api = load_api()
        if api is None:
            return None, "user32 is not available"
    try:
        table = _process_table(api)
        found = find_terminal_window(
            parent_pid or os.getpid(),
            _visible_windows(api, _enum_windows(api)),
            parent_of=lambda pid: table.get(pid, (0, ""))[0],
            exe_of=lambda pid: table.get(pid, (0, ""))[1],
            prefer=api.user32.GetForegroundWindow() or None,
        )
        if found:
            return found, ""
        console = api.kernel32.GetConsoleWindow()
        for hwnd in (console, console and api.user32.GetAncestor(console, GA_ROOTOWNER)):
            if hwnd and _class_name(api, hwnd) in WINDOW_CLASSES:
                return hwnd, ""
        return None, "no console host or terminal window belongs to this process"
    except Exception:  # noqa: BLE001 - a probe never raises
        return None, "the window search failed"


def terminal_hwnd(parent_pid: int | None = None) -> int | None:
    return find_terminal(parent_pid)[0]


# -- the backend --------------------------------------------------------------


class WinUnderlay:
    """A `Backend`: the eye in a click-through window kept just below `hwnd_terminal`."""

    def __init__(self, hwnd_terminal: int | None, api: Api | None = None) -> None:
        self.hwnd_terminal = hwnd_terminal
        self._api = api
        self.target: tuple[int, int, int, int] | None = None  # x, y, w, h: the client area on screen
        self.eye = 0
        self._shown = False
        self._gone = False
        self._failed = False
        self._dirty = True  # the terminal moved (or nothing was read yet)
        self._hook = 0
        self._callback: Any = None  # kept referenced: the hook calls into it
        self._painter: AtlasPainter | None = None
        self._screen_dc = 0
        self._mem_dc = 0
        self._bitmap = 0
        self._old_bitmap = 0
        self._dib: np.ndarray | None = None

    # -- Backend --------------------------------------------------------------

    def start(self, cols_hint: int, rows_hint: int) -> bool:
        api = self._api or load_api()
        if api is None or not self.hwnd_terminal:
            return False
        self._api = api
        try:
            user32 = api.user32
            if not user32.IsWindow(self.hwnd_terminal):
                return False
            with contextlib.suppress(Exception):
                user32.SetProcessDPIAware()  # else DWM scales the frame and blurs it
            rect = self._client_rect()
            if rect is None or rect[2] <= 0 or rect[3] <= 0:
                return False
            self.target, self._dirty = rect, False
            x, y, w, h = rect
            self.eye = user32.CreateWindowExW(EX_STYLE, "Static", "Faraday eye", WS_POPUP,
                                              x, y, w, h, None, None, None, None)
            if not self.eye:
                return False
            # Not shown yet: the first show below also names the terminal as the
            # window to go after, so the eye is never on top of it.
            user32.SetWindowPos(self.eye, self.hwnd_terminal, x, y, w, h, SWP_NOACTIVATE)
            self._follow()
            self._sync()
        except Exception:  # noqa: BLE001 - no window, no API: refuse, never raise
            self.close()
            return False
        return True

    def draw(self, glyphs: np.ndarray, colours: np.ndarray) -> None:
        if not self._shown or self.target is None or self._failed:
            return
        _x, _y, w, h = self.target
        width, height = w, h  # exactly the terminal's size: the layered window is resized to it
        try:
            if self._painter is None:
                self._painter = AtlasPainter("bgra")
            dib = self._dib_for(width, height)
            self._painter.paint(glyphs, colours, width, height, out=dib)
            user32 = self._api.user32  # type: ignore[union-attr]
            origin, size = wintypes.POINT(self.target[0], self.target[1]), wintypes.SIZE(width, height)
            source = wintypes.POINT(0, 0)
            blend = _BlendFunction(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)  # per-pixel alpha, all opaque
            if not user32.UpdateLayeredWindow(
                self.eye, self._screen_dc, ctypes.byref(origin), ctypes.byref(size),
                self._mem_dc, ctypes.byref(source), 0, ctypes.byref(blend), ULW_ALPHA,
            ):
                raise RuntimeError("UpdateLayeredWindow failed")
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
        api = self._api
        self._shown = False
        if api is None:
            return
        if self._hook:
            with contextlib.suppress(Exception):
                api.user32.UnhookWinEvent(self._hook)
        self._hook = 0
        self._release_dib()
        if self.eye:
            with contextlib.suppress(Exception):
                api.user32.DestroyWindow(self.eye)
        self.eye = 0
        if self._screen_dc:
            with contextlib.suppress(Exception):
                api.user32.ReleaseDC(None, self._screen_dc)
        self._screen_dc = 0
        self._callback = None

    # -- following the terminal ----------------------------------------------

    def _follow(self) -> None:
        """Ask for the terminal's location changes (delivered by `_pump`)."""
        user32 = self._api.user32  # type: ignore[union-attr]
        pid = wintypes.DWORD()
        thread = user32.GetWindowThreadProcessId(self.hwnd_terminal, ctypes.byref(pid))
        make = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
        proto = make(None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, wintypes.LONG,
                     wintypes.LONG, wintypes.DWORD, wintypes.DWORD)
        self._callback = proto(self._on_event)
        self._hook = user32.SetWinEventHook(
            EVENT_OBJECT_LOCATIONCHANGE, EVENT_OBJECT_LOCATIONCHANGE, None, self._callback,
            pid.value, thread, WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS,
        )

    def _on_event(self, _hook: Any, event: int, hwnd: int, id_object: int, _id_child: int,
                  _thread: int, _time: int) -> None:
        if event == EVENT_OBJECT_LOCATIONCHANGE and hwnd == self.hwnd_terminal and id_object == OBJID_WINDOW:
            self._dirty = True

    def _pump(self) -> None:
        """Deliver pending messages, which is what runs the out-of-context hook."""
        user32 = self._api.user32  # type: ignore[union-attr]
        msg = _Msg()
        for _ in range(100):  # bounded, so a busy loop never starves the frame
            if not user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                break
            user32.DispatchMessageW(ctypes.byref(msg))

    def _client_rect(self) -> tuple[int, int, int, int] | None:
        user32 = self._api.user32  # type: ignore[union-attr]
        rect, origin = wintypes.RECT(), wintypes.POINT(0, 0)
        if not user32.GetClientRect(self.hwnd_terminal, ctypes.byref(rect)):
            return None
        if not user32.ClientToScreen(self.hwnd_terminal, ctypes.byref(origin)):
            return None
        return origin.x, origin.y, rect.right - rect.left, rect.bottom - rect.top

    def _cloaked(self) -> bool:
        """Is the terminal cloaked (on another virtual desktop; it stays "visible")?
        When DWM cannot say, it is taken as not cloaked."""
        dwm = self._api.dwmapi  # type: ignore[union-attr]
        if dwm is None:
            return False
        value = wintypes.DWORD()
        try:
            if dwm.DwmGetWindowAttribute(self.hwnd_terminal, DWMWA_CLOAKED, ctypes.byref(value), 4) != 0:
                return False
        except Exception:  # noqa: BLE001 - an unanswerable question is "no"
            return False
        return bool(value.value)

    def _directly_below(self) -> bool:
        user32 = self._api.user32  # type: ignore[union-attr]
        return bool(self.eye) and user32.GetWindow(self.hwnd_terminal, GW_HWNDNEXT) == self.eye

    def _place(self, show: bool) -> None:
        """Put the eye at the terminal's client area, just after (below) the terminal."""
        x, y, w, h = self.target  # type: ignore[misc]
        flags = SWP_NOACTIVATE | (SWP_SHOWWINDOW if show else 0)
        self._api.user32.SetWindowPos(self.eye, self.hwnd_terminal, x, y, w, h, flags)  # type: ignore[union-attr]

    def _hide(self) -> None:
        if self._shown and self.eye:
            flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_HIDEWINDOW
            self._api.user32.SetWindowPos(self.eye, None, 0, 0, 0, 0, flags)  # type: ignore[union-attr]
        self._shown = False

    def _sync(self) -> None:
        """Bring the eye in line with the terminal: gone, minimised, moved, or
        no longer directly beneath it. It is shown only when directly below."""
        if self._api is None or not self.eye or self._gone:
            return
        user32, term = self._api.user32, self.hwnd_terminal
        self._pump()
        if not user32.IsWindow(term):
            self._gone = True
            self._hide()
            return
        if user32.IsIconic(term) or not user32.IsWindowVisible(term) or self._cloaked():
            self._hide()
            return
        moved = self._dirty or not self._hook
        if moved:
            self._dirty = False
            rect = self._client_rect()
            if rect is None or rect[2] <= 0 or rect[3] <= 0:
                self._hide()
                return
            moved = rect != self.target
            self.target = rect
        if not self._directly_below():
            self._hide()  # never show an eye that may be above the text
            self._place(show=False)
            if not self._directly_below():
                return
            moved = True
        if moved or not self._shown:
            self._place(show=True)
            self._shown = True
            if not self._directly_below():
                self._hide()

    # -- drawing --------------------------------------------------------------

    def _dib_for(self, width: int, height: int) -> np.ndarray:
        """The 32-bit top-down DIB section's pixels, made again when the size changes."""
        if self._dib is not None and self._dib.shape[:2] == (height, width):
            return self._dib
        api = self._api
        self._release_dib()
        if not self._screen_dc:
            self._screen_dc = api.user32.GetDC(None)  # type: ignore[union-attr]
        gdi32 = api.gdi32  # type: ignore[union-attr]
        self._mem_dc = gdi32.CreateCompatibleDC(self._screen_dc)
        info = _BitmapInfoHeader(ctypes.sizeof(_BitmapInfoHeader), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        self._bitmap = gdi32.CreateDIBSection(
            self._mem_dc, ctypes.byref(info), DIB_RGB_COLORS, ctypes.byref(bits), None, 0
        )
        if not self._bitmap or not bits.value:
            raise RuntimeError("CreateDIBSection failed")
        self._old_bitmap = gdi32.SelectObject(self._mem_dc, self._bitmap)
        raw = (ctypes.c_ubyte * (width * height * 4)).from_address(bits.value)
        self._dib = np.frombuffer(raw, dtype=np.uint8).reshape(height, width, 4)
        return self._dib

    def _release_dib(self) -> None:
        api = self._api
        self._dib = None
        if api is None:
            return
        if self._mem_dc and self._old_bitmap:
            with contextlib.suppress(Exception):
                api.gdi32.SelectObject(self._mem_dc, self._old_bitmap)
        if self._bitmap:
            with contextlib.suppress(Exception):
                api.gdi32.DeleteObject(self._bitmap)
        if self._mem_dc:
            with contextlib.suppress(Exception):
                api.gdi32.DeleteDC(self._mem_dc)
        self._bitmap = self._mem_dc = self._old_bitmap = 0


def create() -> WinUnderlay:
    """The registry's factory: an underlay for this process's terminal window."""
    return WinUnderlay(terminal_hwnd())
