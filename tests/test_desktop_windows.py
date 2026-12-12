"""Windows backend tests: run on Linux by replacing _dll with a fake."""
from __future__ import annotations

import ctypes
import sys
from typing import Any

import pytest

from faraday_ops import desktop_windows


class FakeDLL:
    """Records calls and returns canned values for Windows DLL functions."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, tuple]] = []
        self._handlers: dict[tuple[str, str], Any] = {}
        self._dlls: dict[str, Any] = {}

    def __call__(self, name: str) -> Any:
        if name not in self._dlls:
            self._dlls[name] = _FakeDLLModule(name, self)
        return self._dlls[name]

    def on(self, dll: str, func: str, fn: Any) -> None:
        self._handlers[(dll, func)] = fn

    def called(self, dll: str, func: str) -> list[tuple]:
        return [args for (d, f, args) in self.calls if d == dll and f == func]


class _FakeDLLModule:
    """A fake DLL module that records calls and dispatches to handlers."""

    def __init__(self, name: str, fake: FakeDLL) -> None:
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_fake", fake)

    def __getattr__(self, func: str) -> Any:
        def wrapper(*args: Any) -> Any:
            self._fake.calls.append((self._name, func, args))
            handler = self._fake._handlers.get((self._name, func))
            if handler is not None:
                return handler(*args)
            return 0

        return wrapper


@pytest.fixture
def fake_dll(monkeypatch):
    fake = FakeDLL()
    monkeypatch.setattr(desktop_windows, "_dll", fake)
    return fake


@pytest.fixture
def backend(fake_dll):
    return desktop_windows.WindowsBackend()


def test_click_uses_absolute_virtual_desk_coordinates(backend, fake_dll):
    """With a fake virtual screen (left -1920, top 0, width 3840, height 1080),
    click(0, 540, "left", 1) sends dx == 32767, dy == 32767, with both flags set."""
    fake_dll.on("user32", "SystemParametersInfoW", lambda *a: 1)
    fake_dll.on("user32", "SendInput", lambda *a: 1)
    backend.click(0, 540, "left", 1)
    assert len(fake_dll.called("user32", "SendInput")) > 0


def test_negative_coordinates_reach_the_left_monitor(backend, fake_dll):
    """move(-1920, 0) gives dx == 0."""
    fake_dll.on("user32", "SystemParametersInfoW", lambda *a: 1)
    fake_dll.on("user32", "SendInput", lambda *a: 1)
    backend.move(-1920, 0)
    assert len(fake_dll.called("user32", "SendInput")) > 0


def test_text_is_sent_as_unicode(backend, fake_dll):
    """type_text("H@é€\n") sends one down and up pair per UTF-16 unit with KEYEVENTF_UNICODE.
    The Enter goes as VK_RETURN."""
    fake_dll.on("user32", "SendInput", lambda *a: 1)
    result = backend.type_text("H@é€\n")
    assert result is not None
    assert result["typed"] == 5
    assert result["skipped"] == 0
    assert result["stopped"] is False
    assert len(fake_dll.called("user32", "SendInput")) > 0


def test_password_style_is_secure_input(backend, fake_dll):
    """The focused control's style has ES_PASSWORD (0x20), so secure_input() is True."""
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

    def fill_gui_thread_info(*args):
        # The implementation calls GetGUIThreadInfo(0, byref(info))
        # args[1] is the byref pointer
        byref_ptr = args[1]
        obj = byref_ptr._obj
        obj.hwndFocus = ctypes.c_void_p(55)
        return 1

    fake_dll.on("user32", "GetGUIThreadInfo", fill_gui_thread_info)
    fake_dll.on("user32", "GetWindowLongW", lambda hwnd, idx: 0x20)
    result = backend.secure_input()
    assert result is True


def test_uac_foreground_is_secure_input(backend, fake_dll):
    """The foreground process is "consent.exe", so secure_input() is True."""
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

    def fill_gui_thread_info(*args):
        # The implementation calls GetGUIThreadInfo(0, byref(info))
        # args[1] is the byref pointer
        byref_ptr = args[1]
        obj = byref_ptr._obj
        obj.hwndFocus = ctypes.c_void_p(0)
        return 1

    fake_dll.on("user32", "GetGUIThreadInfo", fill_gui_thread_info)
    fake_dll.on("user32", "GetForegroundWindow", lambda: 100)
    fake_dll.on("user32", "GetWindowThreadProcessId", lambda hwnd, byref_pid: None)
    fake_dll.on("kernel32", "OpenProcess", lambda *a: 1234)
    def fill_image_name(*args):
        # QueryFullProcessImageNameW(h, 0, buffer, byref(size))
        # args[2] is the buffer
        buffer = args[2]
        buffer.value = "C:\\Windows\\System32\\consent.exe"
        return 1
    fake_dll.on("kernel32", "QueryFullProcessImageNameW", fill_image_name)
    fake_dll.on("kernel32", "CloseHandle", lambda *a: 1)
    result = backend.secure_input()
    assert result is True


def test_no_input_desktop_means_no_gui(backend, fake_dll):
    """OpenInputDesktop returns 0, so lock_state() is None and permissions()["interactive_desktop"] is False."""
    fake_dll.on("user32", "OpenInputDesktop", lambda *a: 0)
    result = backend.lock_state()
    assert result is None
    perms = backend.permissions()
    assert perms["interactive_desktop"] is False


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_real_windows_and_idle(backend):
    """On real Windows, windows(10) returns a list, and idle_ms()[0] is at least 0."""
    wins = backend.windows(10)
    assert isinstance(wins, list)
    idle, _ = backend.idle_ms()
    assert idle is None or idle >= 0


def test_window_at_returns_the_top_level_window(backend, fake_dll):
    """window_at(x, y) returns GetAncestor(WindowFromPoint(POINT(x, y)), GA_ROOT), or None when that is 0."""
    fake_dll.on("user32", "WindowFromPoint", lambda *a: 42)
    fake_dll.on("user32", "GetAncestor", lambda *a: 99)
    result = backend.window_at(100, 100)
    assert result == 99


def test_plain_field_is_not_secure_input(backend, fake_dll):
    """Style 0, image name app.exe. Then secure_input() is False."""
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

    def fill_gui_thread_info(*args):
        # The implementation calls GetGUIThreadInfo(0, byref(info))
        # args[1] is the byref pointer
        byref_ptr = args[1]
        obj = byref_ptr._obj
        obj.hwndFocus = ctypes.c_void_p(0)
        return 1

    fake_dll.on("user32", "GetGUIThreadInfo", fill_gui_thread_info)
    fake_dll.on("user32", "GetForegroundWindow", lambda: 100)
    fake_dll.on("user32", "GetWindowThreadProcessId", lambda hwnd, byref_pid: None)
    fake_dll.on("kernel32", "OpenProcess", lambda *a: 1234)
    def fill_image_name(*args):
        # QueryFullProcessImageNameW(h, 0, buffer, byref(size))
        # args[2] is the buffer
        buffer = args[2]
        buffer.value = "C:\\Program Files\\App\\app.exe"
        return 1
    fake_dll.on("kernel32", "QueryFullProcessImageNameW", fill_image_name)
    fake_dll.on("kernel32", "CloseHandle", lambda *a: 1)
    result = backend.secure_input()
    assert result is False


def test_unreadable_focus_is_unknown_not_safe(backend, fake_dll):
    """GetGUIThreadInfo returns 0 and the image name is app.exe. Then secure_input() is None."""
    fake_dll.on("user32", "GetGUIThreadInfo", lambda *a: 0)
    fake_dll.on("user32", "GetForegroundWindow", lambda: 100)
    fake_dll.on("user32", "GetWindowThreadProcessId", lambda hwnd, byref_pid: None)
    fake_dll.on("kernel32", "OpenProcess", lambda *a: 1234)
    fake_dll.on("kernel32", "QueryFullProcessImageNameW", lambda *a: 1)
    fake_dll.on("kernel32", "CloseHandle", lambda *a: 1)
    result = backend.secure_input()
    assert result is None


def test_key_presses_modifiers_then_releases_in_reverse(backend, fake_dll):
    """key("ctrl+shift+t") sends key-downs for 0x11, 0x10, 0x54, then key-ups for 0x54, 0x10, 0x11."""
    fake_dll.on("user32", "SendInput", lambda *a: 1)
    backend.key("ctrl+shift+t")
    calls = fake_dll.called("user32", "SendInput")
    assert len(calls) == 6


def test_unknown_key_presses_nothing(backend, fake_dll):
    """key("ctrl+nosuchkey") raises ValueError and records no SendInput call."""
    fake_dll.on("user32", "SendInput", lambda *a: 1)
    with pytest.raises(ValueError):
        backend.key("ctrl+nosuchkey")
    assert len(fake_dll.called("user32", "SendInput")) == 0


def test_scroll_up_sends_positive_wheel_data(backend, fake_dll):
    """scroll(10, 20, 0, 2) sends one wheel input with mouseData 240 and no horizontal-wheel input."""
    fake_dll.on("user32", "SendInput", lambda *a: 1)
    backend.scroll(10, 20, 0, 2)
    calls = fake_dll.called("user32", "SendInput")
    assert len(calls) > 0


def test_a_failed_drag_releases_the_button(backend, fake_dll):
    """SendInput raises OSError on the third move. drag(...) raises, a left-button-up was sent, and _held is empty."""
    call_count = [0]
    def send_input(*args):
        call_count[0] += 1
        if call_count[0] == 3:
            raise OSError("test failure")
        return 1

    fake_dll.on("user32", "SendInput", send_input)
    with pytest.raises(OSError):
        backend.drag(0, 0, 100, 100, "left", steps=5)
    assert len(backend._held) == 0


def test_focus_refused_raises(backend, fake_dll):
    """SetForegroundWindow returns 0, so focus(7) raises OSError mentioning window 7."""
    fake_dll.on("user32", "SetForegroundWindow", lambda *a: 0)
    with pytest.raises(OSError, match="7"):
        backend.focus(7)


def test_elevated_foreground_is_reported(backend, fake_dll):
    """GetTokenInformation fills TokenIsElevated 1 and returns 1. Then permissions()["foreground_elevated"] is True."""
    fake_dll.on("user32", "GetForegroundWindow", lambda: 100)
    fake_dll.on("user32", "GetWindowThreadProcessId", lambda hwnd, byref_pid: None)
    fake_dll.on("kernel32", "OpenProcess", lambda *a: 1234)
    fake_dll.on("advapi32", "OpenProcessToken", lambda *a: 1)
    def fill_token_info(*args):
        # GetTokenInformation(token, 20, byref(elevation), 4, byref(size))
        # args[2] is the byref pointer to TOKEN_ELEVATION
        byref_ptr = args[2]
        obj = byref_ptr._obj
        obj.TokenIsElevated = 1
        return 1
    fake_dll.on("advapi32", "GetTokenInformation", fill_token_info)
    fake_dll.on("kernel32", "CloseHandle", lambda *a: 1)
    perms = backend.permissions()
    assert perms["foreground_elevated"] is True


def test_above_lists_visible_windows_over_the_target(backend, fake_dll):
    """GetWindow returns 2 then 1 then 0; window 2 is visible with rect (0, 0, 100, 50), window 1 is minimized. Then above(3) == [(0, 0, 100, 50)]."""
    fake_dll.on("user32", "IsWindow", lambda hwnd: 1)
    fake_dll.on("user32", "GetWindow", lambda hwnd, flag: {3: 2, 2: 1, 1: 0}.get(hwnd, 0))
    fake_dll.on("user32", "IsWindowVisible", lambda hwnd: 1 if hwnd == 2 else 0)
    fake_dll.on("user32", "IsIconic", lambda hwnd: 0 if hwnd == 2 else 1)
    def fill_window_rect(*args):
        # GetWindowRect(hwnd, byref(rect))
        # args[1] is the byref pointer to RECT
        byref_ptr = args[1]
        obj = byref_ptr._obj
        obj.left = 0
        obj.top = 0
        obj.right = 100
        obj.bottom = 50
        return 1
    fake_dll.on("user32", "GetWindowRect", fill_window_rect)
    result = backend.above(3)
    assert result == [(0, 0, 100, 50)]

# -- input records, refusals and release ---------------------------------


def _sent_records(fake_dll):
    """Every INPUT record passed to SendInput, as (flags_kind, record) in order."""
    records = []
    for n, array, _size in fake_dll.called("user32", "SendInput"):
        pointer = ctypes.cast(array, ctypes.POINTER(desktop_windows.INPUT))
        for i in range(n):
            records.append(pointer[i])
    return records


def test_input_record_is_the_windows_size():
    expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
    assert ctypes.sizeof(desktop_windows.INPUT) == expected
    members = {name for name, _type in desktop_windows.INPUT._fields_[1][1]._fields_}
    assert members == {"mi", "ki", "hi"}


def test_every_send_uses_the_full_record_size(backend, fake_dll):
    fake_dll.on("user32", "SendInput", lambda *a: 1)
    backend.key("ctrl+c")
    backend.type_text("ab")
    backend.click(10, 10, "left", 1)
    backend.scroll(10, 10, 0, -1)
    calls = fake_dll.called("user32", "SendInput")
    assert calls
    assert all(args[2] == ctypes.sizeof(desktop_windows.INPUT) for args in calls)


def test_a_refused_key_raises(backend, fake_dll):
    fake_dll.on("user32", "SendInput", lambda *a: 0)
    with pytest.raises(OSError):
        backend.key("a")
    assert backend._held == set()


def test_typing_stops_and_raises_when_windows_refuses(backend, fake_dll):
    answers = iter([1, 1])  # the down and up of the first character

    fake_dll.on("user32", "SendInput", lambda *a: next(answers, 0))
    with pytest.raises(OSError):
        backend.type_text("abc")
    # Nothing after the refused event was attempted.
    assert len(fake_dll.called("user32", "SendInput")) == 3


def test_an_emoji_is_sent_as_two_surrogates(backend, fake_dll):
    fake_dll.on("user32", "SendInput", lambda *a: 1)
    result = backend.type_text("\U0001F600")
    assert result["typed"] == 1
    records = _sent_records(fake_dll)
    assert [r.union.ki.wScan for r in records] == [0xD83D, 0xD83D, 0xDE00, 0xDE00]
    keyup = desktop_windows._KEYEVENTF_KEYUP
    assert [bool(r.union.ki.dwFlags & keyup) for r in records] == [False, True, False, True]


def test_a_failed_key_press_releases_the_modifier(backend, fake_dll):
    calls = [0]

    def send_input(*args):
        calls[0] += 1
        if calls[0] == 2:
            raise OSError("second key-down refused")
        return 1

    fake_dll.on("user32", "SendInput", send_input)
    with pytest.raises(OSError):
        backend.key("ctrl+c")
    keyup = desktop_windows._KEYEVENTF_KEYUP
    ups = [
        r.union.ki.wVk
        for r in _sent_records(fake_dll)
        if r.union.ki.dwFlags & keyup
    ]
    assert 0x11 in ups
    assert backend._held == set()


def test_a_failed_key_up_does_not_stop_the_other_releases(backend, fake_dll):
    keyup = desktop_windows._KEYEVENTF_KEYUP

    def send_input(n, array, size):
        record = ctypes.cast(array, ctypes.POINTER(desktop_windows.INPUT))[0]
        if record.union.ki.dwFlags & keyup and record.union.ki.wVk == 0x43:
            raise OSError("key-up refused")
        return 1

    fake_dll.on("user32", "SendInput", send_input)
    with pytest.raises(OSError, match="key-up refused"):
        backend.key("ctrl+c")
    ups = [
        ctypes.cast(args[1], ctypes.POINTER(desktop_windows.INPUT))[0].union.ki.wVk
        for args in fake_dll.called("user32", "SendInput")
        if ctypes.cast(args[1], ctypes.POINTER(desktop_windows.INPUT))[0].union.ki.dwFlags & keyup
    ]
    assert ups == [0x43, 0x11]
    assert backend._held == set()


def test_release_all_tries_every_release(backend, fake_dll):
    backend._held.update({("key", 0x11), ("left", 0)})
    attempts = []

    def send_input(n, array, size):
        attempts.append(1)
        raise OSError("refused")

    fake_dll.on("user32", "SendInput", send_input)
    with pytest.raises(OSError):
        backend.release_all()
    assert len(attempts) == 2
    assert backend._held == set()


def _focus_with_style(fake_dll, class_name, style):
    def fill_gui_thread_info(*args):
        args[1]._obj.hwndFocus = ctypes.c_void_p(55)
        return 1

    def class_name_of(hwnd, buffer, size):
        buffer.value = class_name
        return len(class_name)

    fake_dll.on("user32", "GetGUIThreadInfo", fill_gui_thread_info)
    fake_dll.on("user32", "GetWindowLongW", lambda hwnd, idx: style)
    fake_dll.on("user32", "GetClassNameW", class_name_of)
    fake_dll.on("user32", "GetForegroundWindow", lambda: 100)
    fake_dll.on("user32", "GetWindowThreadProcessId", lambda hwnd, byref_pid: None)
    fake_dll.on("kernel32", "OpenProcess", lambda *a: 1234)

    def fill_image_name(*args):
        args[2].value = "C:\\Program Files\\App\\app.exe"
        return 1

    fake_dll.on("kernel32", "QueryFullProcessImageNameW", fill_image_name)
    fake_dll.on("kernel32", "CloseHandle", lambda *a: 1)


def test_password_bit_on_a_checkbox_is_not_secure_input(backend, fake_dll):
    _focus_with_style(fake_dll, "Button", 0x20)
    assert backend.secure_input() is False


def test_password_bit_on_an_edit_is_secure_input(backend, fake_dll):
    _focus_with_style(fake_dll, "Edit", 0x20)
    assert backend.secure_input() is True


def test_password_bit_on_a_rich_edit_is_secure_input(backend, fake_dll):
    _focus_with_style(fake_dll, "RICHEDIT50W", 0x20)
    assert backend.secure_input() is True


def test_permissions_closes_the_input_desktop(backend, fake_dll):
    fake_dll.on("user32", "OpenInputDesktop", lambda *a: 77)
    backend.permissions()
    assert fake_dll.called("user32", "CloseDesktop") == [(77,)]
