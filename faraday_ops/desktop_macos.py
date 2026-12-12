"""macOS desktop backend: CoreGraphics input and windows, Accessibility guards.

Everything goes through `ctypes` and the one seam `_lib(framework)`, so the tests
can replace the whole operating system. Every foreign function is declared with
explicit `restype` and `argtypes` before it is called: an undeclared pointer
return is truncated to 32 bits on a 64-bit process, which is the classic crash.

Coordinates arrive in screenshot pixels. The OS wants points, so every position
is divided by `backing_scale()` (2.0 on a Retina display). Negative coordinates
(a monitor to the left of or above the main one) pass through unchanged.
"""
from __future__ import annotations

import ctypes
import time
from pathlib import Path
from typing import Any

from .desktop_backend import WindowInfo, normalize_combo

VP = ctypes.c_void_p

# CoreFoundation constants
_UTF8 = 0x08000100  # kCFStringEncodingUTF8
_NUM_SINT64 = 4  # kCFNumberSInt64Type

# CGEventType
_LEFT_DOWN, _LEFT_UP, _RIGHT_DOWN, _RIGHT_UP, _MOVED = 1, 2, 3, 4, 5
_LEFT_DRAGGED, _RIGHT_DRAGGED = 6, 7
_OTHER_DOWN, _OTHER_UP, _OTHER_DRAGGED = 25, 26, 27
_CLICK_STATE = 1  # kCGMouseEventClickState
_HID_EVENT_TAP = 0  # kCGHIDEventTap
_SCROLL_UNIT_LINE = 1  # kCGScrollEventUnitLine

# (down, up, dragged, CGMouseButton) per button name
_BUTTONS = {
    "left": (_LEFT_DOWN, _LEFT_UP, _LEFT_DRAGGED, 0),
    "right": (_RIGHT_DOWN, _RIGHT_UP, _RIGHT_DRAGGED, 1),
    "middle": (_OTHER_DOWN, _OTHER_UP, _OTHER_DRAGGED, 2),
}

# CGWindowListOption
_ON_SCREEN_ONLY = 1
_EXCLUDE_DESKTOP = 1 << 4
_SESSION_COMBINED = 0  # kCGEventSourceStateCombinedSessionState
_ANY_INPUT_EVENT = 0xFFFFFFFF  # kCGAnyInputEventType

# AXError
_AX_API_DISABLED = -25211
_AX_NO_VALUE = -25212

_UNITS_PER_CHUNK = 20
_SETTLE_S = 0.01

# Modifier name -> (virtual key code, CGEventFlags mask)
_MODIFIERS = {
    "cmd": (55, 0x100000),
    "shift": (56, 0x20000),
    "alt": (58, 0x80000),
    "ctrl": (59, 0x40000),
}

# Virtual key codes (kVK_ANSI_* and friends) from HIToolbox/Events.h.
_KEYCODES: dict[str, int] = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17,
    "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26,
    "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35,
    "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45,
    "m": 46, ".": 47, "`": 50,
    "enter": 36, "return": 36, "tab": 48, "space": 49, "backspace": 51, "esc": 53,
    "escape": 53, "delete": 117, "del": 117, "insert": 114, "home": 115, "end": 119,
    "pageup": 116, "pagedown": 121, "left": 123, "right": 124, "down": 125, "up": 126,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111, "f13": 105, "f14": 107, "f15": 113,
    "f16": 106, "f17": 64, "f18": 79, "f19": 80, "f20": 90,
}


class CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class CGRect(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_double),
        ("y", ctypes.c_double),
        ("w", ctypes.c_double),
        ("h", ctypes.c_double),
    ]


def _lib(name: str) -> Any:
    """Load a macOS framework. This is the one seam tests replace."""
    from .desktop_backend import refuse_if_real_desktop_is_off

    refuse_if_real_desktop_is_off()
    path = f"/System/Library/Frameworks/{name}.framework/{name}"
    return ctypes.CDLL(path)


def _fn(framework: str, name: str, restype: Any, *argtypes: Any) -> Any:
    """Look up a foreign function and declare its signature before use."""
    func = getattr(_lib(framework), name)
    func.restype = restype
    func.argtypes = list(argtypes)
    return func


def _cg(name: str, restype: Any, *argtypes: Any) -> Any:
    return _fn("CoreGraphics", name, restype, *argtypes)


def _cf(name: str, restype: Any, *argtypes: Any) -> Any:
    return _fn("CoreFoundation", name, restype, *argtypes)


def _ax(name: str, restype: Any, *argtypes: Any) -> Any:
    return _fn("ApplicationServices", name, restype, *argtypes)


# -- CoreFoundation helpers ----------------------------------------------


def _cf_release(handle: Any) -> None:
    if handle:
        _cf("CFRelease", None, VP)(handle)


def _cf_string(text: str) -> Any:
    """A new CFString; the caller releases it."""
    handle = _cf("CFStringCreateWithCString", VP, VP, ctypes.c_char_p, ctypes.c_uint32)(
        None, text.encode("utf-8"), _UTF8
    )
    if not handle:
        raise OSError(f"could not create a CFString for {text!r}")
    return handle


def _cf_to_str(handle: Any) -> str | None:
    """Python str from a CFString, or None for NULL or an unreadable string."""
    if not handle:
        return None
    length = _cf("CFStringGetLength", ctypes.c_long, VP)(handle)
    size = int(
        _cf("CFStringGetMaximumSizeForEncoding", ctypes.c_long, ctypes.c_long, ctypes.c_uint32)(
            length, _UTF8
        )
    ) + 1
    buffer = ctypes.create_string_buffer(size)
    ok = _cf(
        "CFStringGetCString", ctypes.c_ubyte, VP, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32
    )(handle, buffer, size, _UTF8)
    return buffer.value.decode("utf-8", "replace") if ok else None


def _cf_array_count(array: Any) -> int:
    return int(_cf("CFArrayGetCount", ctypes.c_long, VP)(array))


def _cf_array_at(array: Any, index: int) -> Any:
    return _cf("CFArrayGetValueAtIndex", VP, VP, ctypes.c_long)(array, index)


def _cf_dict_get(dictionary: Any, key: str) -> Any:
    """The value for `key` (borrowed, not retained), or None when absent."""
    cf_key = _cf_string(key)
    try:
        return _cf("CFDictionaryGetValue", VP, VP, VP)(dictionary, cf_key)
    finally:
        _cf_release(cf_key)


def _cf_number(handle: Any) -> int | None:
    """A CFNumber as a Python int, or None for NULL or a failed conversion."""
    if not handle:
        return None
    out = ctypes.c_int64()
    ok = _cf("CFNumberGetValue", ctypes.c_ubyte, VP, ctypes.c_int, ctypes.POINTER(ctypes.c_int64))(
        handle, _NUM_SINT64, ctypes.pointer(out)
    )
    return int(out.value) if ok else None


def _cf_bool(handle: Any) -> bool:
    return bool(handle) and bool(_cf("CFBooleanGetValue", ctypes.c_ubyte, VP)(handle))


def _cf_true() -> Any:
    """The kCFBooleanTrue constant (a data symbol, so read it from the library)."""
    return VP.in_dll(_lib("CoreFoundation"), "kCFBooleanTrue").value


# -- display scale -------------------------------------------------------


def backing_scale() -> float:
    """Pixels per point of the main display (2.0 on Retina); 1.0 when unreadable."""
    try:
        display = _cg("CGMainDisplayID", ctypes.c_uint32)()
        mode = _cg("CGDisplayCopyDisplayMode", VP, ctypes.c_uint32)(display)
        if not mode:
            return 1.0
        try:
            pixels = _cg("CGDisplayModeGetPixelWidth", ctypes.c_size_t, VP)(mode)
            points = _cg("CGDisplayModeGetWidth", ctypes.c_size_t, VP)(mode)
        finally:
            _cg("CGDisplayModeRelease", None, VP)(mode)
        if points > 0 and pixels > 0:
            return float(pixels) / float(points)
    except Exception:  # noqa: BLE001, S110 - an unreadable display is just "not scaled"
        pass
    return 1.0


def _keycode(name: str) -> int:
    code = _KEYCODES.get(name)
    if code is None and name in _MODIFIERS:
        code = _MODIFIERS[name][0]
    if code is None:
        raise ValueError(f"cannot map the key {name!r} on a Mac keyboard")
    return code


def _utf16_chunks(text: str, limit: int = _UNITS_PER_CHUNK) -> list[tuple[str, list[int]]]:
    """Split `text` into pieces of at most `limit` UTF-16 units, never mid-pair."""
    chunks: list[tuple[str, list[int]]] = []
    chars = ""
    units: list[int] = []
    for char in text:
        raw = char.encode("utf-16-le")
        char_units = [int.from_bytes(raw[i : i + 2], "little") for i in range(0, len(raw), 2)]
        if units and len(units) + len(char_units) > limit:
            chunks.append((chars, units))
            chars, units = "", []
        chars += char
        units += char_units
    if units:
        chunks.append((chars, units))
    return chunks


class MacBackend:
    """macOS desktop control backend."""

    name = "macos"

    def __init__(self) -> None:
        # What this backend pressed and has not released, as ("mouse"|"key", detail).
        self._held: set[tuple[str, int]] = set()
        self._last_point = CGPoint(0.0, 0.0)

    # -- seeing ----------------------------------------------------------

    def idle_ms(self) -> tuple[int | None, str]:
        try:
            seconds = _cg(
                "CGEventSourceSecondsSinceLastEventType",
                ctypes.c_double,
                ctypes.c_int32,
                ctypes.c_uint32,
            )(_SESSION_COMBINED, _ANY_INPUT_EVENT)
        except Exception as exc:  # noqa: BLE001
            return None, f"idle time unreadable: {exc}"
        if seconds < 0:
            return None, "the system reported no idle time"
        return int(seconds * 1000), ""

    def lock_state(self) -> bool | None:
        """True when locked, False when not, None when this is not a GUI session."""
        try:
            session = _cg("CGSessionCopyCurrentDictionary", VP)()
            if not session:
                return None
            try:
                return _cf_bool(_cf_dict_get(session, "CGSSessionScreenIsLocked"))
            finally:
                _cf_release(session)
        except Exception:  # noqa: BLE001
            return None

    def _layer0(self) -> list[dict[str, Any]]:
        """On-screen normal windows, front to back, in points."""
        array = _cg("CGWindowListCopyWindowInfo", VP, ctypes.c_uint32, ctypes.c_uint32)(
            _ON_SCREEN_ONLY | _EXCLUDE_DESKTOP, 0
        )
        if not array:
            return []
        found: list[dict[str, Any]] = []
        try:
            for index in range(_cf_array_count(array)):
                item = _cf_array_at(array, index)
                if not item:
                    continue
                if _cf_number(_cf_dict_get(item, "kCGWindowLayer")) != 0:
                    continue
                number = _cf_number(_cf_dict_get(item, "kCGWindowNumber"))
                bounds = _cf_dict_get(item, "kCGWindowBounds")
                if number is None or not bounds:
                    continue
                rect = CGRect()
                if not _cg(
                    "CGRectMakeWithDictionaryRepresentation",
                    ctypes.c_ubyte,
                    VP,
                    ctypes.POINTER(CGRect),
                )(bounds, ctypes.pointer(rect)):
                    continue
                pid = _cf_number(_cf_dict_get(item, "kCGWindowOwnerPID"))
                found.append(
                    {
                        "id": int(number),
                        "app": _cf_to_str(_cf_dict_get(item, "kCGWindowOwnerName")) or "",
                        "title": _cf_to_str(_cf_dict_get(item, "kCGWindowName")) or "",
                        "pid": pid,
                        "rect": (rect.x, rect.y, rect.w, rect.h),
                    }
                )
        finally:
            _cf_release(array)
        return found

    def windows(self, limit: int) -> list[WindowInfo]:
        scale = backing_scale()
        out: list[WindowInfo] = []
        for index, item in enumerate(self._layer0()[: max(0, int(limit))]):
            x, y, w, h = item["rect"]
            out.append(
                {
                    "id": item["id"],
                    "title": item["title"],
                    "app": item["app"],
                    "pid": item["pid"],
                    "x": round(x * scale),
                    "y": round(y * scale),
                    "w": round(w * scale),
                    "h": round(h * scale),
                    "focused": index == 0,
                }
            )
        return out

    def focused(self) -> WindowInfo | None:
        found = self.windows(1)
        return found[0] if found else None

    def above(self, window_id: int) -> list[tuple[int, int, int, int]] | None:
        scale = backing_scale()
        rects: list[tuple[int, int, int, int]] = []
        for item in self._layer0():
            if item["id"] == int(window_id):
                return rects
            x, y, w, h = item["rect"]
            rects.append((round(x * scale), round(y * scale), round(w * scale), round(h * scale)))
        return None

    def window_at(self, x: int, y: int) -> int | None:
        scale = backing_scale()
        px, py = x / scale, y / scale
        for item in self._layer0():
            wx, wy, ww, wh = item["rect"]
            if wx <= px < wx + ww and wy <= py < wy + wh:
                return item["id"]
        return None

    def capture(self, path: Path, region: tuple[int, int, int, int] | None) -> None:
        """Capture the screen to `path` using PIL.ImageGrab (which runs screencapture)."""
        from .desktop_backend import refuse_if_real_desktop_is_off

        refuse_if_real_desktop_is_off()
        from PIL import ImageGrab

        ImageGrab.grab(bbox=region if region else None).save(str(path))

    # -- event plumbing --------------------------------------------------

    def _point(self, x: int, y: int) -> CGPoint:
        scale = backing_scale()
        return CGPoint(x / scale, y / scale)

    def _post(self, event: Any) -> None:
        if not event:
            raise OSError("the system refused to create an input event")
        try:
            _cg("CGEventPost", None, ctypes.c_uint32, VP)(_HID_EVENT_TAP, event)
        finally:
            _cf_release(event)

    def _mouse(self, kind: int, point: CGPoint, button: int, clicks: int | None = None) -> None:
        event = _cg(
            "CGEventCreateMouseEvent", VP, VP, ctypes.c_uint32, CGPoint, ctypes.c_uint32
        )(None, kind, point, button)
        if event and clicks is not None:
            _cg("CGEventSetIntegerValueField", None, VP, ctypes.c_uint32, ctypes.c_int64)(
                event, _CLICK_STATE, clicks
            )
        self._last_point = point
        self._post(event)

    def _key_event(self, code: int, down: bool, flags: int) -> Any:
        event = _cg("CGEventCreateKeyboardEvent", VP, VP, ctypes.c_uint16, ctypes.c_ubyte)(
            None, code, 1 if down else 0
        )
        if event:
            _cg("CGEventSetFlags", None, VP, ctypes.c_uint64)(event, flags)
        return event

    # -- acting ----------------------------------------------------------

    def type_text(self, text: str, should_stop: Any = None) -> dict[str, Any]:
        """Type `text` as Unicode events, at most 20 UTF-16 units at a time."""
        typed = 0
        stopped = False
        for chars, units in _utf16_chunks(text):
            if should_stop is not None and should_stop():
                stopped = True
                break
            for down in (True, False):
                event = self._key_event(0, down, 0)
                if event:
                    _cg(
                        "CGEventKeyboardSetUnicodeString",
                        None,
                        VP,
                        ctypes.c_ulong,
                        ctypes.POINTER(ctypes.c_uint16),
                    )(event, len(units), (ctypes.c_uint16 * len(units))(*units))
                self._post(event)
            typed += len(chars)
            time.sleep(_SETTLE_S)
        return {"typed": typed, "skipped": "", "stopped": stopped}

    def key(self, combo: str) -> None:
        parts = normalize_combo(combo, "darwin")
        # Resolve every code first: an unknown key must post nothing at all.
        codes = [_keycode(name) for name in parts]
        flags = 0
        for name in parts:
            if name in _MODIFIERS:
                flags |= _MODIFIERS[name][1]
        target = codes[-1]
        self._held.add(("key", target))
        try:
            self._post(self._key_event(target, True, flags))
        finally:
            try:
                self._post(self._key_event(target, False, flags))
            finally:
                self._held.discard(("key", target))

    def move(self, x: int, y: int) -> None:
        self._mouse(_MOVED, self._point(x, y), 0)

    def click(self, x: int, y: int, button: str, count: int) -> None:
        down, up, _, number = _BUTTONS[button]
        point = self._point(x, y)
        self._mouse(_MOVED, point, number)
        time.sleep(_SETTLE_S)
        for index in range(1, max(1, int(count)) + 1):
            self._held.add(("mouse", number))
            self._mouse(down, point, number, index)
            self._mouse(up, point, number, index)
            self._held.discard(("mouse", number))
            time.sleep(_SETTLE_S)

    def scroll(self, x: int, y: int, dx: int, dy: int) -> None:
        self.move(x, y)
        # The non-variadic form: the variadic one passes its wheel counts wrongly on arm64.
        event = _cg(
            "CGEventCreateScrollWheelEvent2",
            VP,
            VP,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_int32,
            ctypes.c_int32,
            ctypes.c_int32,
        )(None, _SCROLL_UNIT_LINE, 2, int(dy), int(dx), 0)
        self._post(event)

    def drag(self, x1: int, y1: int, x2: int, y2: int, button: str, steps: int = 12) -> None:
        down, up, dragged, number = _BUTTONS[button]
        start = self._point(x1, y1)
        end = self._point(x2, y2)
        self._mouse(_MOVED, start, number)
        time.sleep(_SETTLE_S)
        self._held.add(("mouse", number))
        try:
            self._mouse(down, start, number, 1)
            steps = max(1, int(steps))
            for index in range(1, steps + 1):
                point = CGPoint(
                    start.x + (end.x - start.x) * index / steps,
                    start.y + (end.y - start.y) * index / steps,
                )
                self._mouse(dragged, point, number)
                time.sleep(_SETTLE_S / 2)
        finally:
            try:
                self._mouse(up, self._last_point, number, 1)
            finally:
                self._held.discard(("mouse", number))

    def focus(self, window_id: int) -> None:
        target = next((w for w in self._layer0() if w["id"] == int(window_id)), None)
        if target is None:
            raise OSError(f"window {window_id} is not on screen, so it cannot be focused")
        if target["pid"] is None:
            raise OSError(f"the system did not say which app owns window {window_id}")
        try:
            app = _ax("AXUIElementCreateApplication", VP, ctypes.c_int32)(target["pid"])
            if not app:
                raise OSError(f"could not reach the app that owns window {window_id}")
            attribute = _cf_string("AXFrontmost")
            try:
                error = _ax("AXUIElementSetAttributeValue", ctypes.c_int32, VP, VP, VP)(
                    app, attribute, _cf_true()
                )
            finally:
                _cf_release(attribute)
                _cf_release(app)
        except OSError:
            raise
        except Exception as exc:
            raise OSError(f"could not bring window {window_id} to the front: {exc}") from exc
        if error == _AX_API_DISABLED:
            raise OSError("Accessibility permission is not granted, so windows cannot be focused")
        if error:
            raise OSError(
                f"the system would not bring window {window_id} to the front (AX error {error})"
            )

    # -- guards ----------------------------------------------------------

    def _carbon_secure(self) -> bool | None:
        try:
            return bool(_fn("Carbon", "IsSecureEventInputEnabled", ctypes.c_ubyte)())
        except Exception:  # noqa: BLE001
            return None

    def _ax_attribute(self, element: Any, name: str) -> tuple[int, Any]:
        copy = _ax(
            "AXUIElementCopyAttributeValue", ctypes.c_int32, VP, VP, ctypes.POINTER(VP)
        )
        key = _cf_string(name)
        try:
            out = VP()
            error = copy(element, key, ctypes.pointer(out))
            return int(error), out.value
        finally:
            _cf_release(key)

    def _ax_secure(self) -> bool | None:
        """Is the focused UI element a secure text field? None when unreadable."""
        held: list[Any] = []
        try:
            system = _ax("AXUIElementCreateSystemWide", VP)()
            if not system:
                return None
            held.append(system)
            error, element = self._ax_attribute(system, "AXFocusedUIElement")
            if error == _AX_NO_VALUE:
                return False  # read fine: nothing has focus
            if error or not element:
                return None  # includes kAXErrorAPIDisabled
            held.append(element)
            error, subrole = self._ax_attribute(element, "AXSubrole")
            if error == _AX_NO_VALUE:
                return False  # the element simply has no subrole
            if error:
                return None
            held.append(subrole)
            return _cf_to_str(subrole) == "AXSecureTextField"
        except Exception:  # noqa: BLE001
            return None
        finally:
            for handle in held:
                try:
                    _cf_release(handle)
                except Exception:  # noqa: BLE001, S110
                    pass

    def secure_input(self) -> bool | None:
        """True if either signal says a password field has focus; None if unknowable."""
        carbon = self._carbon_secure()
        if carbon:
            return True
        accessibility = self._ax_secure()
        if accessibility:
            return True
        if carbon is False and accessibility is False:
            return False
        return None

    def permissions(self) -> dict[str, bool | None]:
        try:
            accessibility: bool | None = bool(_ax("AXIsProcessTrusted", ctypes.c_ubyte)())
        except Exception:  # noqa: BLE001
            accessibility = None
        try:
            screen: bool | None = bool(_cg("CGPreflightScreenCaptureAccess", ctypes.c_ubyte)())
        except Exception:  # noqa: BLE001 - macOS before 10.15 has no such call
            screen = None
        return {
            "accessibility": accessibility,
            "screen_recording": screen,
            "gui_session": self.lock_state() is not None,
        }

    def release_all(self) -> None:
        """Release only what this backend pressed and left down. Never raises."""
        held, self._held = sorted(self._held), set()
        for kind, detail in held:
            try:
                if kind == "mouse":
                    up = next(b[1] for b in _BUTTONS.values() if b[3] == detail)
                    self._mouse(up, self._last_point, detail, 1)
                else:
                    self._post(self._key_event(detail, False, 0))
            except Exception:  # noqa: BLE001, S110 - best effort: the session may be gone
                pass
