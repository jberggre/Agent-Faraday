"""Windows desktop backend: SendInput, EnumWindows, WTS guards."""
from __future__ import annotations

import ctypes
import logging
import time
from pathlib import Path
from typing import Any

from .desktop_backend import WindowInfo

logger = logging.getLogger(__name__)

# Windows message constants
_GW_HWNDNEXT = 2
_GA_ROOT = 2

# Window style constants
_ES_PASSWORD = 0x00000020
_GWL_STYLE = -16

# Mouse event flags
_MOUSEEVENTF_ABSOLUTE = 0x8000
_MOUSEEVENTF_VIRTUALDESK = 0x4000
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_MIDDLEDOWN = 0x0020
_MOUSEEVENTF_MIDDLEUP = 0x0040
_MOUSEEVENTF_WHEEL = 0x0800

# Keyboard event flags
_KEYEVENTF_UNICODE = 0x0004
_KEYEVENTF_KEYUP = 0x0002

# Virtual key codes
_VK_RETURN = 0x0D
_VK_BACK = 0x08
_VK_TAB = 0x09
_VK_ESCAPE = 0x1B
_VK_SPACE = 0x20
_VK_DELETE = 0x2E
_VK_INSERT = 0x2D
_VK_HOME = 0x24
_VK_END = 0x23
_VK_PRIOR = 0x21  # PageUp
_VK_NEXT = 0x22   # PageDown
_VK_UP = 0x26
_VK_DOWN = 0x28
_VK_LEFT = 0x25
_VK_RIGHT = 0x27

# WTS constants
_WTS_SESSIONSTATE_LOCK = 0x80000000

# Named key mapping
_NAMED_KEYS = {
    "enter": _VK_RETURN,
    "return": _VK_RETURN,
    "tab": _VK_TAB,
    "esc": _VK_ESCAPE,
    "escape": _VK_ESCAPE,
    "space": _VK_SPACE,
    "backspace": _VK_BACK,
    "delete": _VK_DELETE,
    "del": _VK_DELETE,
    "insert": _VK_INSERT,
    "home": _VK_HOME,
    "end": _VK_END,
    "pageup": _VK_PRIOR,
    "pagedown": _VK_NEXT,
    "up": _VK_UP,
    "down": _VK_DOWN,
    "left": _VK_LEFT,
    "right": _VK_RIGHT,
}


def _dll(name: str) -> Any:
    """Load a Windows DLL. This is the one seam tests replace."""
    return ctypes.WinDLL(name)


class WindowsBackend:
    """Windows desktop control backend."""

    name = "windows"

    def __init__(self) -> None:
        self._held: set[tuple[str, int]] = set()
        self._user32: Any = None
        self._dpi_set = False

    def _get_user32(self) -> Any:
        if self._user32 is None:
            self._user32 = _dll("user32")
        return self._user32

    def _ensure_dpi_awareness(self) -> None:
        """Set per-monitor v2 DPI awareness once."""
        if self._dpi_set:
            return
        try:
            user32 = self._get_user32()
            # SetProcessDpiAwarenessContext(-4) = DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
            # This is a Windows 10+ function
            if hasattr(user32, "SetProcessDpiAwarenessContext"):
                user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
            self._dpi_set = True
        except Exception as e:  # noqa: BLE001
            logger.debug("Failed to set DPI awareness: %s", e)

    # -- seeing ----------------------------------------------------------

    def idle_ms(self) -> tuple[int | None, str]:
        """Return idle time in milliseconds using GetLastInputInfo."""
        try:
            user32 = self._get_user32()
            
            class LASTINPUTINFO(ctypes.Structure):
                _fields_ = [
                    ("cbSize", ctypes.c_uint),
                    ("dwTime", ctypes.c_uint),
                ]
            
            info = LASTINPUTINFO()
            info.cbSize = ctypes.sizeof(LASTINPUTINFO)
            
            if not user32.GetLastInputInfo(ctypes.byref(info)):
                return None, "GetLastInputInfo failed"
            
            # GetTickCount64 returns milliseconds since system start
            kernel32 = _dll("kernel32")
            tick = kernel32.GetTickCount64()
            idle = tick - info.dwTime
            return int(idle), ""
        except Exception as exc:  # noqa: BLE001
            return None, f"GetLastInputInfo failed: {exc}"

    def lock_state(self) -> bool | None:
        """Return True if screen is locked, False if unlocked, None if no GUI session."""
        try:
            # Check if we have an interactive desktop
            user32 = self._get_user32()
            hdesktop = user32.OpenInputDesktop(0, False, 0x0100)  # DESKTOP_READOBJECTS
            if not hdesktop:
                return None
            
            # Check WTS session state
            wtsapi32 = _dll("wtsapi32")
            
            class WTS_SESSION_INFO_1(ctypes.Structure):
                _fields_ = [
                    ("pDesktopName", ctypes.c_wchar_p),
                    ("SessionId", ctypes.c_ulong),
                    ("State", ctypes.c_ulong),
                ]
            
            info = WTS_SESSION_INFO_1()
            size = ctypes.c_ulong(0)
            
            # WTSQuerySessionInformationW with WTSSessionInfoEx
            result = wtsapi32.WTSQuerySessionInformationW(
                None,  # WTS_CURRENT_SERVER_HANDLE
                0,     # WTS_CURRENT_SESSION
                7,     # WTSSessionInfoEx
                ctypes.byref(info),
                ctypes.byref(size)
            )
            
            if result:
                # Check if session is locked
                locked = bool(info.State & _WTS_SESSIONSTATE_LOCK)
                return locked
            
            return None
        except Exception:  # noqa: BLE001
            return None

    def windows(self, limit: int) -> list[WindowInfo]:
        """Return list of visible windows."""
        try:
            user32 = self._get_user32()
            results: list[WindowInfo] = []
            
            # EnumWindows callback
            WINENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_long)
            
            def enum_callback(hwnd: ctypes.c_void_p, lParam: ctypes.c_long) -> bool:
                if len(results) >= limit:
                    return False
                
                # Check if window is visible
                if not user32.IsWindowVisible(hwnd):
                    return True
                
                # Get window text
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buffer = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buffer, length + 1)
                    title = buffer.value
                else:
                    title = ""
                
                # Get window rect
                class RECT(ctypes.Structure):
                    _fields_ = [
                        ("left", ctypes.c_long),
                        ("top", ctypes.c_long),
                        ("right", ctypes.c_long),
                        ("bottom", ctypes.c_long),
                    ]
                
                rect = RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
                
                # Get process ID
                pid = ctypes.c_ulong(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                
                # Check if focused
                focused_hwnd = user32.GetForegroundWindow()
                is_focused = hwnd == focused_hwnd
                
                # Get app name (simplified - would need GetProcessImageFileName for full path)
                app_name = ""
                
                results.append({
                    "id": int(hwnd),
                    "title": title,
                    "app": app_name,
                    "pid": int(pid.value) if pid.value else None,
                    "x": rect.left,
                    "y": rect.top,
                    "w": rect.right - rect.left,
                    "h": rect.bottom - rect.top,
                    "focused": is_focused,
                })
                
                return True
            
            callback = WINENUMPROC(enum_callback)
            user32.EnumWindows(callback, 0)
            
            return results
        except Exception:  # noqa: BLE001
            return []

    def focused(self) -> WindowInfo | None:
        """Return the focused window, or None."""
        try:
            user32 = self._get_user32()
            hwnd = user32.GetForegroundWindow()
            if not hwnd:
                return None
            
            # Get window info
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buffer = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buffer, length + 1)
                title = buffer.value
            else:
                title = ""
            
            class RECT(ctypes.Structure):
                _fields_ = [
                    ("left", ctypes.c_long),
                    ("top", ctypes.c_long),
                    ("right", ctypes.c_long),
                    ("bottom", ctypes.c_long),
                ]
            
            rect = RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            
            return {
                "id": int(hwnd),
                "title": title,
                "app": "",
                "pid": int(pid.value) if pid.value else None,
                "x": rect.left,
                "y": rect.top,
                "w": rect.right - rect.left,
                "h": rect.bottom - rect.top,
                "focused": True,
            }
        except Exception:  # noqa: BLE001
            return None

    def above(self, window_id: int) -> list[tuple[int, int, int, int]] | None:
        """Return rects of windows above the given window."""
        try:
            user32 = self._get_user32()
            
            # Check if the window exists
            if not user32.IsWindow(window_id):
                return None
            
            results: list[tuple[int, int, int, int]] = []
            
            # Walk the z-order from the target window upward
            # GW_HWNDPREV = 3
            current = user32.GetWindow(window_id, 3)
            
            while current:
                # Check if window is visible and not minimized
                if user32.IsWindowVisible(current) and not user32.IsIconic(current):
                    # Get window rect
                    class RECT(ctypes.Structure):
                        _fields_ = [
                            ("left", ctypes.c_long),
                            ("top", ctypes.c_long),
                            ("right", ctypes.c_long),
                            ("bottom", ctypes.c_long),
                        ]
                    
                    rect = RECT()
                    user32.GetWindowRect(current, ctypes.byref(rect))
                    results.append((rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top))
                
                # Move to the next window in z-order
                current = user32.GetWindow(current, 3)
            
            return results
        except Exception:  # noqa: BLE001
            return None

    def capture(self, path: Path, region: tuple[int, int, int, int] | None) -> None:
        """Capture screen to path using PIL.ImageGrab."""
        from PIL import ImageGrab

        if region:
            bbox = region
        else:
            bbox = None
        img = ImageGrab.grab(bbox=bbox, all_screens=True)
        img.save(str(path))

    # -- acting ----------------------------------------------------------

    def type_text(self, text: str, should_stop: Any = None) -> dict[str, Any]:
        """Type text as Unicode events."""
        typed = 0
        skipped = 0
        stopped = False

        try:
            self._ensure_dpi_awareness()
            user32 = self._get_user32()
            
            class KEYBDINPUT(ctypes.Structure):
                _fields_ = [
                    ("wVk", ctypes.c_ushort),
                    ("wScan", ctypes.c_ushort),
                    ("dwFlags", ctypes.c_ulong),
                    ("time", ctypes.c_ulong),
                    ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
                ]
            
            class INPUT(ctypes.Structure):
                class _INPUT_UNION(ctypes.Union):
                    _fields_ = [("ki", KEYBDINPUT)]
                _fields_ = [
                    ("type", ctypes.c_ulong),
                    ("union", _INPUT_UNION),
                ]
            
            for char in text:
                if should_stop is not None and should_stop():
                    stopped = True
                    break
                
                # Send as Unicode
                inp = INPUT()
                inp.type = 1  # INPUT_KEYBOARD
                inp.union.ki.wVk = 0
                inp.union.ki.wScan = ord(char)
                inp.union.ki.dwFlags = _KEYEVENTF_UNICODE
                inp.union.ki.time = 0
                inp.union.ki.dwExtraInfo = None
                
                user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
                time.sleep(0.01)
                
                # Key up
                inp.union.ki.dwFlags = _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP
                user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
                time.sleep(0.01)
                
                typed += 1
        except Exception as e:  # noqa: BLE001
            logger.debug("Failed to send text input: %s", e)

        return {"typed": typed, "skipped": skipped, "stopped": stopped}

    def key(self, combo: str) -> None:
        """Press a key combination."""
        from .desktop_backend import normalize_combo
        
        parts = normalize_combo(combo, "win32")
        
        # Map key names to virtual key codes
        VK_CTRL = 0x11
        VK_SHIFT = 0x10
        VK_ALT = 0x12
        VK_WIN = 0x5B
        
        def get_vk(name: str) -> int:
            if name in _NAMED_KEYS:
                return _NAMED_KEYS[name]
            if name == "ctrl":
                return VK_CTRL
            if name == "shift":
                return VK_SHIFT
            if name == "alt":
                return VK_ALT
            if name == "win":
                return VK_WIN
            if len(name) == 1:
                # Single character: a-z or 0-9
                if 'a' <= name <= 'z':
                    return ord(name.upper())
                if '0' <= name <= '9':
                    return ord(name)
            raise ValueError(f"unknown key {name!r} in {combo!r}")
        
        # Convert all parts to virtual key codes
        vks = [get_vk(part) for part in parts]
        
        user32 = self._get_user32()
        
        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", ctypes.c_ushort),
                ("wScan", ctypes.c_ushort),
                ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
            ]
        
        class INPUT(ctypes.Structure):
            class _INPUT_UNION(ctypes.Union):
                _fields_ = [("ki", KEYBDINPUT)]
            _fields_ = [
                ("type", ctypes.c_ulong),
                ("union", _INPUT_UNION),
            ]
        
        try:
            # Press modifiers in order, then the key
            for vk in vks:
                inp = INPUT()
                inp.type = 1  # INPUT_KEYBOARD
                inp.union.ki.wVk = vk
                inp.union.ki.wScan = 0
                inp.union.ki.dwFlags = 0  # key down
                inp.union.ki.time = 0
                inp.union.ki.dwExtraInfo = None
                user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
                time.sleep(0.01)
            
            # Release in reverse order
            for vk in reversed(vks):
                inp = INPUT()
                inp.type = 1  # INPUT_KEYBOARD
                inp.union.ki.wVk = vk
                inp.union.ki.wScan = 0
                inp.union.ki.dwFlags = _KEYEVENTF_KEYUP  # key up
                inp.union.ki.time = 0
                inp.union.ki.dwExtraInfo = None
                user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
                time.sleep(0.01)
        finally:
            # Always release all held keys
            self.release_all()

    def move(self, x: int, y: int) -> None:
        """Move mouse to (x, y) in screenshot pixels."""
        self._ensure_dpi_awareness()
        user32 = self._get_user32()
        
        # Get virtual screen bounds using SystemParametersInfo
        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]
        
        rect = RECT()
        # SPI_GETWORKAREA = 0x0030
        user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
        
        # Normalize coordinates to 0-65535 range
        width = rect.right - rect.left
        height = rect.bottom - rect.top
        
        if width > 0 and height > 0:
            dx = int((x - rect.left) * 65535 / width)
            dy = int((y - rect.top) * 65535 / height)
        else:
            dx = 32767
            dy = 32767
        
        # Clamp to valid range
        dx = max(0, min(65535, dx))
        dy = max(0, min(65535, dy))
        
        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", ctypes.c_long),
                ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
            ]
        
        class INPUT(ctypes.Structure):
            class _INPUT_UNION(ctypes.Union):
                _fields_ = [("mi", MOUSEINPUT)]
            _fields_ = [
                ("type", ctypes.c_ulong),
                ("union", _INPUT_UNION),
            ]
        
        inp = INPUT()
        inp.type = 0  # INPUT_MOUSE
        inp.union.mi.dx = dx
        inp.union.mi.dy = dy
        inp.union.mi.mouseData = 0
        inp.union.mi.dwFlags = _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK
        inp.union.mi.time = 0
        inp.union.mi.dwExtraInfo = None
        
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

    def click(self, x: int, y: int, button: str, count: int) -> None:
        """Click at (x, y) in screenshot pixels."""
        self._ensure_dpi_awareness()
        user32 = self._get_user32()
        
        # Get virtual screen bounds
        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]
        
        rect = RECT()
        user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
        
        # Normalize coordinates to 0-65535 range
        width = rect.right - rect.left
        height = rect.bottom - rect.top
        
        if width > 0 and height > 0:
            dx = int((x - rect.left) * 65535 / width)
            dy = int((y - rect.top) * 65535 / height)
        else:
            dx = 32767
            dy = 32767
        
        # Clamp to valid range
        dx = max(0, min(65535, dx))
        dy = max(0, min(65535, dy))
        
        # Map button to flags
        if button == "left":
            down_flag = _MOUSEEVENTF_LEFTDOWN
            up_flag = _MOUSEEVENTF_LEFTUP
        elif button == "right":
            down_flag = _MOUSEEVENTF_RIGHTDOWN
            up_flag = _MOUSEEVENTF_RIGHTUP
        else:  # middle
            down_flag = _MOUSEEVENTF_MIDDLEDOWN
            up_flag = _MOUSEEVENTF_MIDDLEUP
        
        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", ctypes.c_long),
                ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
            ]
        
        class INPUT(ctypes.Structure):
            class _INPUT_UNION(ctypes.Union):
                _fields_ = [("mi", MOUSEINPUT)]
            _fields_ = [
                ("type", ctypes.c_ulong),
                ("union", _INPUT_UNION),
            ]
        
        for _ in range(count):
            # Move to position
            inp = INPUT()
            inp.type = 0  # INPUT_MOUSE
            inp.union.mi.dx = dx
            inp.union.mi.dy = dy
            inp.union.mi.mouseData = 0
            inp.union.mi.dwFlags = _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK
            inp.union.mi.time = 0
            inp.union.mi.dwExtraInfo = None
            user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
            
            # Button down
            inp.union.mi.dwFlags = _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK | down_flag
            user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
            
            # Button up
            inp.union.mi.dwFlags = _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK | up_flag
            user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

    def scroll(self, x: int, y: int, dx: int, dy: int) -> None:
        """Scroll at (x, y). Positive dy is up."""
        self.move(x, y)
        
        user32 = self._get_user32()
        
        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", ctypes.c_long),
                ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
            ]
        
        class INPUT(ctypes.Structure):
            class _INPUT_UNION(ctypes.Union):
                _fields_ = [("mi", MOUSEINPUT)]
            _fields_ = [
                ("type", ctypes.c_ulong),
                ("union", _INPUT_UNION),
            ]
        
        _MOUSEEVENTF_HWHEEL = 0x1000
        
        # Send vertical wheel if dy is not 0
        if dy != 0:
            inp = INPUT()
            inp.type = 0  # INPUT_MOUSE
            inp.union.mi.dx = 0
            inp.union.mi.dy = 0
            inp.union.mi.mouseData = dy * 120  # positive dy is up
            inp.union.mi.dwFlags = _MOUSEEVENTF_WHEEL
            inp.union.mi.time = 0
            inp.union.mi.dwExtraInfo = None
            user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
            time.sleep(0.01)
        
        # Send horizontal wheel if dx is not 0
        if dx != 0:
            inp = INPUT()
            inp.type = 0  # INPUT_MOUSE
            inp.union.mi.dx = 0
            inp.union.mi.dy = 0
            inp.union.mi.mouseData = dx * 120
            inp.union.mi.dwFlags = _MOUSEEVENTF_HWHEEL
            inp.union.mi.time = 0
            inp.union.mi.dwExtraInfo = None
            user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
            time.sleep(0.01)

    def drag(
        self, x1: int, y1: int, x2: int, y2: int, button: str, steps: int = 12
    ) -> None:
        """Drag from (x1, y1) to (x2, y2)."""
        self.move(x1, y1)
        
        user32 = self._get_user32()
        
        # Map button to flags
        if button == "left":
            down_flag = _MOUSEEVENTF_LEFTDOWN
            up_flag = _MOUSEEVENTF_LEFTUP
        elif button == "right":
            down_flag = _MOUSEEVENTF_RIGHTDOWN
            up_flag = _MOUSEEVENTF_RIGHTUP
        else:  # middle
            down_flag = _MOUSEEVENTF_MIDDLEDOWN
            up_flag = _MOUSEEVENTF_MIDDLEUP
        
        # Add to held set
        self._held.add((button, 0))
        
        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", ctypes.c_long),
                ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
            ]
        
        class INPUT(ctypes.Structure):
            class _INPUT_UNION(ctypes.Union):
                _fields_ = [("mi", MOUSEINPUT)]
            _fields_ = [
                ("type", ctypes.c_ulong),
                ("union", _INPUT_UNION),
            ]
        
        try:
            # Press the button
            inp = INPUT()
            inp.type = 0  # INPUT_MOUSE
            inp.union.mi.dx = 0
            inp.union.mi.dy = 0
            inp.union.mi.mouseData = 0
            inp.union.mi.dwFlags = down_flag
            inp.union.mi.time = 0
            inp.union.mi.dwExtraInfo = None
            user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
            time.sleep(0.01)
            
            # Make evenly spaced moves ending exactly at (x2, y2)
            for i in range(1, steps + 1):
                # Interpolate position
                t = i / steps
                x = int(x1 + (x2 - x1) * t)
                y = int(y1 + (y2 - y1) * t)
                self.move(x, y)
                time.sleep(0.01)
        finally:
            # Always release the button
            inp = INPUT()
            inp.type = 0  # INPUT_MOUSE
            inp.union.mi.dx = 0
            inp.union.mi.dy = 0
            inp.union.mi.mouseData = 0
            inp.union.mi.dwFlags = up_flag
            inp.union.mi.time = 0
            inp.union.mi.dwExtraInfo = None
            user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
            time.sleep(0.01)
            
            # Remove from held set
            self._held.discard((button, 0))

    def focus(self, window_id: int) -> None:
        """Focus a window."""
        user32 = self._get_user32()
        
        # Check if window is minimized and restore it
        if user32.IsIconic(window_id):
            # SW_RESTORE = 9
            user32.ShowWindow(window_id, 9)
        
        # Bring to foreground
        result = user32.SetForegroundWindow(window_id)
        if result == 0:
            raise OSError(f"Windows refused to bring window {window_id} to the front")

    # -- guards ----------------------------------------------------------

    def secure_input(self) -> bool | None:
        """Return True if a secure input field has focus, False if not, None if unknown."""
        try:
            user32 = self._get_user32()
            
            # Check if focused control has ES_PASSWORD style
            class GUI_THREAD_INFO(ctypes.Structure):
                _fields_ = [
                    ("cbSize", ctypes.c_uint),
                    ("flags", ctypes.c_uint),
                    ("hwndActive", ctypes.c_void_p),
                    ("hwndFocus", ctypes.c_void_p),
                    ("hwndCapture", ctypes.c_void_p),
                    ("hwndMenuOwner", ctypes.c_void_p),
                    ("hwndMoveSize", ctypes.c_void_p),
                    ("hwndCaret", ctypes.c_void_p),
                    ("rcCaret", ctypes.c_long * 4),
                ]
            
            info = GUI_THREAD_INFO()
            info.cbSize = ctypes.sizeof(GUI_THREAD_INFO)
            
            gui_thread_info_ok = False
            if user32.GetGUIThreadInfo(0, ctypes.byref(info)):
                # Check if the focused window has ES_PASSWORD style
                style = user32.GetWindowLongW(info.hwndFocus, _GWL_STYLE)
                if style & _ES_PASSWORD:
                    return True
                gui_thread_info_ok = True
            
            # Check if foreground process is a secure process
            hwnd = user32.GetForegroundWindow()
            if hwnd:
                pid = ctypes.c_ulong(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                
                kernel32 = _dll("kernel32")
                # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
                h = kernel32.OpenProcess(0x1000, False, pid.value)
                if h:
                    try:
                        # QueryFullProcessImageNameW
                        buffer = ctypes.create_unicode_buffer(260)
                        size = ctypes.c_ulong(260)
                        if kernel32.QueryFullProcessImageNameW(h, 0, buffer, ctypes.byref(size)):
                            image_name = buffer.value.lower()
                            # Check if it's a secure process
                            secure_processes = ["consent.exe", "credentialuibroker.exe", "logonui.exe"]
                            basename = image_name.split("\\")[-1] if "\\" in image_name else image_name
                            if basename in secure_processes:
                                return True
                    finally:
                        kernel32.CloseHandle(h)
            
            # Return False only if both checks were read and neither matched
            if gui_thread_info_ok:
                return False
            
            # Return None if we couldn't read anything
            return None
        except Exception:  # noqa: BLE001
            return None

    def permissions(self) -> dict[str, bool | None]:
        """Return permission status."""
        try:
            # Check if we have an interactive desktop
            user32 = self._get_user32()
            hdesktop = user32.OpenInputDesktop(0, False, 0x0100)
            interactive_desktop = bool(hdesktop)
            
            # Check if foreground window is elevated
            foreground_elevated = None
            
            hwnd = user32.GetForegroundWindow()
            if hwnd:
                pid = ctypes.c_ulong(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                
                kernel32 = _dll("kernel32")
                advapi32 = _dll("advapi32")
                
                # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
                h = kernel32.OpenProcess(0x1000, False, pid.value)
                if h:
                    try:
                        # TOKEN_QUERY = 0x0008
                        token = ctypes.c_void_p(0)
                        if advapi32.OpenProcessToken(h, 0x0008, ctypes.byref(token)):
                            try:
                                # TokenElevation = 20
                                class TOKEN_ELEVATION(ctypes.Structure):
                                    _fields_ = [("TokenIsElevated", ctypes.c_ulong)]
                                
                                elevation = TOKEN_ELEVATION()
                                size = ctypes.c_ulong(ctypes.sizeof(TOKEN_ELEVATION))
                                
                                if advapi32.GetTokenInformation(token, 20, ctypes.byref(elevation), size, ctypes.byref(size)):
                                    foreground_elevated = bool(elevation.TokenIsElevated)
                            finally:
                                # CloseHandle(token) - token is a handle
                                kernel32.CloseHandle(token)
                    finally:
                        kernel32.CloseHandle(h)
            
            return {
                "interactive_desktop": interactive_desktop,
                "foreground_elevated": foreground_elevated,
            }
        except Exception:  # noqa: BLE001
            return {
                "interactive_desktop": False,
                "foreground_elevated": None,
            }

    def release_all(self) -> None:
        """Release any held mouse button and modifier key."""
        if not self._held:
            return
        
        user32 = self._get_user32()
        
        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", ctypes.c_ushort),
                ("wScan", ctypes.c_ushort),
                ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
            ]
        
        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", ctypes.c_long),
                ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
            ]
        
        class INPUT(ctypes.Structure):
            class _INPUT_UNION(ctypes.Union):
                _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]
            _fields_ = [
                ("type", ctypes.c_ulong),
                ("union", _INPUT_UNION),
            ]
        
        # Release all held keys and buttons
        for (button, vk) in list(self._held):
            if vk > 0:  # keyboard key
                inp = INPUT()
                inp.type = 1  # INPUT_KEYBOARD
                inp.union.ki.wVk = vk
                inp.union.ki.wScan = 0
                inp.union.ki.dwFlags = _KEYEVENTF_KEYUP
                inp.union.ki.time = 0
                inp.union.ki.dwExtraInfo = None
                user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
            else:  # mouse button
                inp = INPUT()
                inp.type = 0  # INPUT_MOUSE
                inp.union.mi.dx = 0
                inp.union.mi.dy = 0
                inp.union.mi.mouseData = 0
                # Map button name to up flag
                if button == "left":
                    inp.union.mi.dwFlags = _MOUSEEVENTF_LEFTUP
                elif button == "right":
                    inp.union.mi.dwFlags = _MOUSEEVENTF_RIGHTUP
                else:  # middle
                    inp.union.mi.dwFlags = _MOUSEEVENTF_MIDDLEUP
                inp.union.mi.time = 0
                inp.union.mi.dwExtraInfo = None
                user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
        
        self._held.clear()

    def window_at(self, x: int, y: int) -> int | None:
        """Return the id of the frontmost window under (x, y), or None."""
        try:
            user32 = self._get_user32()
            
            class POINT(ctypes.Structure):
                _fields_ = [
                    ("x", ctypes.c_long),
                    ("y", ctypes.c_long),
                ]
            
            point = POINT(x, y)
            hwnd = user32.WindowFromPoint(point)
            if not hwnd:
                return None
            
            # Get the root window (top-level)
            root = user32.GetAncestor(hwnd, _GA_ROOT)
            if not root:
                return None
            
            return int(root)
        except Exception:  # noqa: BLE001
            return None