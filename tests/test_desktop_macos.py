"""macOS backend tests: run on Linux by replacing `_lib` with a recording fake.

The fake stands in for the whole operating system. Each framework function is a
recording object with a programmable return value and side effect, and calls are
logged as `(framework, function, args)`. CoreFoundation objects are plain Python
objects, so a canned window list is just a list of dicts. A function looked up in
the wrong framework, or listed as missing, raises AttributeError like a real
missing symbol does.
"""
from __future__ import annotations

import ctypes
import sys
from typing import Any

import pytest

from faraday_ops import desktop_macos as mac

VP = ctypes.c_void_p
_UNSET = object()
DOWN, UP = "down", "up"


class Num:
    """A CFNumber or CFBoolean stand-in: always truthy, like a non-NULL pointer."""

    def __init__(self, value: Any) -> None:
        self.value = value


class Handle:
    """A CGEvent stand-in that remembers everything set on it."""

    def __init__(self, name: str, args: tuple) -> None:
        self.name, self.args = name, args
        self.fields: dict[int, int] = {}
        self.flags = 0
        self.unicode: list[int] | None = None

    def snapshot(self) -> Handle:
        copy = Handle(self.name, self.args)
        copy.fields, copy.flags, copy.unicode = dict(self.fields), self.flags, self.unicode
        return copy


class _Objects:
    """Keeps Python objects alive behind the integer a c_void_p would hold."""

    def __init__(self) -> None:
        self.items: list[Any] = []

    def add(self, obj: Any) -> int:
        self.items.append(obj)
        return len(self.items)

    def deref(self, handle: Any) -> Any:
        return self.items[handle - 1] if isinstance(handle, int) else handle


OBJECTS = _Objects()


class Func:
    """One framework function: records calls, returns a value or runs `impl`."""

    def __init__(self, fake: FakeOS, framework: str, name: str, default: Any) -> None:
        self.fake, self.framework, self.name = fake, framework, name
        self.default = default
        self.impl: Any = None
        self.returns: Any = _UNSET
        self.restype: Any = _UNSET
        self.argtypes: Any = _UNSET

    def __call__(self, *args: Any) -> Any:
        self.fake.log.append((self.framework, self.name, args))
        if self.impl is not None:
            return self.impl(*args)
        if self.returns is not _UNSET:
            return self.returns
        return self.default(*args) if callable(self.default) else self.default


class FakeLibrary:
    def __init__(self, fake: FakeOS, framework: str) -> None:
        self._fake, self._framework = fake, framework

    def __getattr__(self, name: str) -> Func:
        return self._fake.func(self._framework, name)


class FakeOS:
    HOMES = (("CF", "CoreFoundation"), ("CG", "CoreGraphics"), ("AX", "ApplicationServices"))

    def __init__(self) -> None:
        self.log: list[tuple[str, str, tuple]] = []
        self.funcs: dict[tuple[str, str], Func] = {}
        self.missing: set[str] = set()
        self.posted: list[Handle] = []  # snapshots taken at CGEventPost time
        self.accessed: list[str] = []
        self.display = (1440, 1440)  # (pixel width, point width)
        self.windows: Any = []
        self.session: Any = {"kCGSSessionOnConsoleKey": Num(True)}
        self.defaults = self._defaults()

    # -- the library seam ----------------------------------------------------
    def __call__(self, framework: str) -> FakeLibrary:
        return FakeLibrary(self, framework)

    def home(self, name: str) -> str | None:
        if name == "IsSecureEventInputEnabled":
            return "Carbon"
        return next((fw for prefix, fw in self.HOMES if name.startswith(prefix)), None)

    def func(self, framework: str, name: str) -> Func:
        self.accessed.append(name)
        if name in self.missing or self.home(name) != framework:
            raise AttributeError(f"{framework} has no symbol {name}")
        key = (framework, name)
        if key not in self.funcs:
            self.funcs[key] = Func(self, framework, name, self.defaults.get(name))
        return self.funcs[key]

    def get(self, name: str) -> Func:
        return self.func(self.home(name) or "", name)

    def calls(self, name: str) -> list[tuple]:
        return [args for _, n, args in self.log if n == name]

    # -- default behaviour ---------------------------------------------------
    def _defaults(self) -> dict[str, Any]:
        deref = OBJECTS.deref

        def create(name: str) -> Any:
            return lambda *args: Handle(name, args)

        def set_field(event: Handle, field: int, value: int) -> None:
            event.fields[field] = value

        def set_flags(event: Handle, flags: int) -> None:
            event.flags = flags

        def set_unicode(event: Handle, length: int, array: Any) -> None:
            assert length == len(array)
            event.unicode = list(array)

        def post(tap: int, event: Handle) -> None:
            self.posted.append(event.snapshot())

        def get_cstring(string: Any, buffer: Any, size: int, encoding: int) -> int:
            buffer.value = deref(string).encode("utf-8")
            return 1

        def number_value(number: Num, kind: int, out: Any) -> int:
            out.contents.value = int(number.value)
            return 1

        def rect(dictionary: dict, out: Any) -> int:
            if "Width" not in dictionary:
                return 0
            r = out.contents
            r.x, r.y, r.w, r.h = (dictionary[k] for k in ("X", "Y", "Width", "Height"))
            return 1

        return {
            "CFStringCreateWithCString": lambda alloc, raw, enc: raw.decode("utf-8"),
            "CFStringGetLength": lambda s: len(deref(s)),
            "CFStringGetMaximumSizeForEncoding": lambda n, enc: n * 4,
            "CFStringGetCString": get_cstring,
            "CFArrayGetCount": len,
            "CFArrayGetValueAtIndex": lambda array, index: array[index],
            "CFDictionaryGetValue": lambda dictionary, key: dictionary.get(key),
            "CFNumberGetValue": number_value,
            "CFBooleanGetValue": lambda boolean: int(bool(boolean.value)),
            "CFRelease": None,
            "CGMainDisplayID": 1,
            "CGDisplayCopyDisplayMode": "mode",
            "CGDisplayModeGetPixelWidth": lambda mode: self.display[0],
            "CGDisplayModeGetWidth": lambda mode: self.display[1],
            "CGDisplayModeRelease": None,
            "CGWindowListCopyWindowInfo": lambda option, relative: self.windows,
            "CGRectMakeWithDictionaryRepresentation": rect,
            "CGSessionCopyCurrentDictionary": lambda: self.session,
            "CGEventSourceSecondsSinceLastEventType": 2.5,
            "CGEventCreateMouseEvent": create("mouse"),
            "CGEventCreateKeyboardEvent": create("key"),
            "CGEventCreateScrollWheelEvent2": create("scroll"),
            "CGEventSetIntegerValueField": set_field,
            "CGEventSetFlags": set_flags,
            "CGEventKeyboardSetUnicodeString": set_unicode,
            "CGEventPost": post,
            "CGPreflightScreenCaptureAccess": 1,
            "AXIsProcessTrusted": 1,
            "IsSecureEventInputEnabled": 0,
        }

    # -- programming helpers ---------------------------------------------------
    def set_scale(self, scale: float) -> None:
        self.display = (int(1440 * scale), 1440)

    def set_carbon(self, value: int) -> None:
        self.get("IsSecureEventInputEnabled").returns = value

    def set_focus(self, *, error: int = 0, subrole: str = "AXTextField", subrole_error: int = 0) -> None:
        """Program the system-wide AX focused element and its subrole."""
        self.get("AXUIElementCreateSystemWide").returns = "system"

        def copy(owner: Any, key: str, out: Any) -> int:
            if owner == "system":
                if error:
                    return error
                out.contents.value = OBJECTS.add({})
                return 0
            if subrole_error:
                return subrole_error
            out.contents.value = OBJECTS.add(subrole)
            return 0

        self.get("AXUIElementCopyAttributeValue").impl = copy

    def wrap(self, name: str, replacement: Any) -> None:
        """Run `replacement(original_default, *args)` in place of the named function."""
        func = self.get(name)
        original = func.default
        func.impl = lambda *args: replacement(original, *args)

    def sequence(self) -> list[tuple[int, int, tuple[float, float]]]:
        """Posted mouse events as (event type, button, (x, y))."""
        return [
            (e.args[1], e.args[3], (e.args[2].x, e.args[2].y)) for e in self.posted if e.name == "mouse"
        ]

    def keys(self) -> list[tuple[str, str | None, int, int]]:
        """Posted keyboard events as (down|up, unicode text, key code, flags)."""
        out = []
        for event in (e for e in self.posted if e.name == "key"):
            text = None
            if event.unicode is not None:
                raw = b"".join(u.to_bytes(2, "little") for u in event.unicode)
                text = raw.decode("utf-16-le")
            out.append((DOWN if event.args[2] else UP, text, event.args[1], event.flags))
        return out


def window(number, app, title="t", bounds=(0, 0, 100, 100), layer=0, pid=500):
    item: dict[str, Any] = {
        "kCGWindowNumber": Num(number),
        "kCGWindowOwnerName": app,
        "kCGWindowLayer": Num(layer),
        "kCGWindowOwnerPID": Num(pid),
        "kCGWindowBounds": dict(zip(("X", "Y", "Width", "Height"), map(float, bounds), strict=True)),
    }
    if title is not None:
        item["kCGWindowName"] = title
    return item


@pytest.fixture
def fake_lib(monkeypatch):
    fake = FakeOS()
    monkeypatch.setattr(mac, "_lib", fake)
    monkeypatch.setattr(mac, "_SETTLE_S", 0, raising=False)
    monkeypatch.setattr(mac, "_cf_true", lambda: "TRUE", raising=False)
    return fake


@pytest.fixture
def backend(fake_lib):
    return mac.MacBackend()


# -- pointer, scale and negative coordinates ----------------------------------


def test_click_converts_pixels_to_points(backend, fake_lib):
    """With a backing scale of 2.0, click(200, 100) posts down and up at (100.0, 50.0)."""
    fake_lib.set_scale(2.0)
    backend.click(200, 100, "left", 1)
    assert fake_lib.sequence() == [
        (5, 0, (100.0, 50.0)),  # the pointer moves there first
        (1, 0, (100.0, 50.0)),
        (2, 0, (100.0, 50.0)),
    ]


def test_negative_coordinates_pass_through(backend, fake_lib):
    """move(-300, 40) with scale 1.0 posts (-300.0, 40.0): never clamped to 0."""
    backend.move(-300, 40)
    assert fake_lib.sequence() == [(5, 0, (-300.0, 40.0))]


def test_a_negative_coordinate_click_is_not_clamped(backend, fake_lib):
    fake_lib.set_scale(2.0)
    backend.click(-300, -40, "left", 1)
    assert [(kind, pos) for kind, _, pos in fake_lib.sequence()] == [
        (5, (-150.0, -20.0)),
        (1, (-150.0, -20.0)),
        (2, (-150.0, -20.0)),
    ]


def test_retina_scale_is_pixel_width_over_point_width(fake_lib):
    fake_lib.display = (3200, 1600)
    assert mac.backing_scale() == 2.0
    assert ("CoreGraphics", "CGDisplayModeRelease", ("mode",)) in fake_lib.log


def test_unreadable_display_means_scale_one(fake_lib):
    fake_lib.get("CGDisplayCopyDisplayMode").returns = None
    assert mac.backing_scale() == 1.0
    fake_lib.get("CGDisplayCopyDisplayMode").returns = "mode"
    fake_lib.display = (0, 0)
    assert mac.backing_scale() == 1.0
    fake_lib.display = (2880, 1440)
    assert mac.backing_scale() == 2.0
    fake_lib.missing.add("CGDisplayModeGetPixelWidth")
    assert mac.backing_scale() == 1.0


def test_click_counts_go_in_the_click_state_field(backend, fake_lib):
    backend.click(10, 20, "left", 2)
    clicks = [e for e in fake_lib.posted if e.name == "mouse" and e.args[1] in (1, 2)]
    assert [(e.args[1], e.fields[1]) for e in clicks] == [(1, 1), (2, 1), (1, 2), (2, 2)]


def test_right_and_middle_buttons_use_their_own_event_types(backend, fake_lib):
    backend.click(1, 1, "right", 1)
    backend.click(1, 1, "middle", 1)
    kinds = [(kind, button) for kind, button, _ in fake_lib.sequence() if kind != 5]
    assert kinds == [(3, 1), (4, 1), (25, 2), (26, 2)]


# -- text -----------------------------------------------------------------------


def test_text_is_sent_as_unicode(backend, fake_lib):
    """"H@é€\\n" arrives exactly, in order, as Unicode strings on key code 0."""
    result = backend.type_text("H@é€\n")
    assert result == {"typed": 5, "skipped": "", "stopped": False}
    events = fake_lib.keys()
    assert [(d, t) for d, t, _, _ in events] == [(DOWN, "H@é€\n"), (UP, "H@é€\n")]
    assert {code for _, _, code, _ in events} == {0}  # no key-code guessing
    assert {flags for *_, flags in events} == {0}
    assert [args[0] for args in fake_lib.calls("CGEventPost")] == [0, 0]  # kCGHIDEventTap


def test_text_is_chunked_at_twenty_utf16_units(backend, fake_lib):
    text = "a" * 45
    result = backend.type_text(text)
    assert result["typed"] == 45
    downs = [t for d, t, *_ in fake_lib.keys() if d == DOWN]
    assert [len(t) for t in downs] == [20, 20, 5]
    assert "".join(downs) == text


def test_a_surrogate_pair_is_never_split_across_chunks(backend, fake_lib):
    text = "a" * 19 + "\U0001f600" + "b"  # the emoji is 2 units and would straddle 20
    result = backend.type_text(text)
    downs = [t for d, t, *_ in fake_lib.keys() if d == DOWN]
    assert downs == ["a" * 19, "\U0001f600b"]
    assert all(len(e.unicode) <= 20 for e in fake_lib.posted)
    assert result["typed"] == 21


def test_type_text_checks_should_stop_between_chunks(backend, fake_lib):
    asked = []

    def stop():
        asked.append(1)
        return len(asked) > 1  # allow the first chunk, stop before the second

    result = backend.type_text("x" * 45, should_stop=stop)
    assert result == {"typed": 20, "skipped": "", "stopped": True}
    assert [d for d, *_ in fake_lib.keys()] == [DOWN, UP]


def test_empty_text_types_nothing(backend, fake_lib):
    assert backend.type_text("") == {"typed": 0, "skipped": "", "stopped": False}
    assert fake_lib.posted == []


# -- keys -----------------------------------------------------------------------


def test_a_chord_posts_the_key_with_modifier_flags(backend, fake_lib):
    backend.key("primary+c")
    assert [(d, code, flags) for d, _, code, flags in fake_lib.keys()] == [
        (DOWN, 8, 0x100000),
        (UP, 8, 0x100000),
    ]
    backend.key("ctrl+shift+left")
    assert fake_lib.keys()[2][2:] == (123, 0x40000 | 0x20000)
    backend.key("f5")
    assert fake_lib.keys()[4][2:] == (96, 0)
    assert backend._held == set()


def test_an_unknown_key_posts_nothing(backend, fake_lib):
    for combo in ("ctrl+é", "cmd+f24", "menu", "primary+@"):
        with pytest.raises(ValueError):
            backend.key(combo)
    assert fake_lib.posted == []
    assert fake_lib.log == []  # nothing was even created


def test_a_failed_key_down_still_posts_the_key_up(backend, fake_lib):
    def post(original, tap, event):
        if event.args[2]:
            raise OSError("boom")
        return original(tap, event)

    fake_lib.wrap("CGEventPost", post)
    with pytest.raises(OSError):
        backend.key("a")
    assert [d for d, *_ in fake_lib.keys()] == [UP]
    assert backend._held == set()


# -- pointer: drag, scroll, release -----------------------------------------------


def test_drag_presses_moves_and_releases(backend, fake_lib):
    fake_lib.set_scale(2.0)
    backend.drag(0, 0, 200, 100, "left", steps=4)
    seq = fake_lib.sequence()
    assert [kind for kind, _, _ in seq] == [5, 1, 6, 6, 6, 6, 2]
    assert [pos for _, _, pos in seq[2:6]] == [(25.0, 12.5), (50.0, 25.0), (75.0, 37.5), (100.0, 50.0)]
    assert seq[-1][2] == (100.0, 50.0)
    assert backend._held == set()


def test_a_failed_drag_releases_the_button(backend, fake_lib):
    dragged = []

    def post(original, tap, event):
        if event.name == "mouse" and event.args[1] == 6:
            dragged.append(1)
            if len(dragged) == 3:
                raise OSError("connection lost mid-drag")
        return original(tap, event)

    fake_lib.wrap("CGEventPost", post)
    with pytest.raises(OSError, match="mid-drag"):
        backend.drag(0, 0, 300, 0, "left", steps=12)
    kinds = [kind for kind, _, _ in fake_lib.sequence()]
    assert kinds[-1] == 2  # the last thing posted is the button release
    assert kinds.count(1) == 1 and kinds.count(2) == 1
    assert kinds.count(6) == 2  # the third drag event never made it
    assert backend._held == set()


def test_scroll_uses_the_non_variadic_call_with_dy_first(backend, fake_lib):
    backend.scroll(40, 60, dx=-3, dy=5)
    assert fake_lib.calls("CGEventCreateScrollWheelEvent2") == [(None, 1, 2, 5, -3, 0)]
    assert "CGEventCreateScrollWheelEvent" not in fake_lib.accessed  # the variadic one breaks on arm64
    assert [e.name for e in fake_lib.posted] == ["mouse", "scroll"]
    assert fake_lib.sequence() == [(5, 0, (40.0, 60.0))]  # the pointer goes to (x, y) first


def test_release_all_releases_exactly_what_is_held(backend, fake_lib):
    backend._held = {("mouse", 0), ("key", 36)}
    backend.release_all()
    mouse = [e for e in fake_lib.posted if e.name == "mouse"]
    keys = [e for e in fake_lib.posted if e.name == "key"]
    assert [(e.args[1], e.args[3]) for e in mouse] == [(2, 0)]  # left up
    assert [(e.args[1], e.args[2]) for e in keys] == [(36, 0)]  # key 36 up
    assert backend._held == set()
    backend.release_all()
    assert len(fake_lib.posted) == 2  # nothing held, nothing more posted


def test_release_all_never_raises(backend, fake_lib):
    def gone(*args):
        raise OSError("gone")

    fake_lib.get("CGEventPost").impl = gone
    backend._held = {("mouse", 1), ("key", 7)}
    backend.release_all()
    assert backend._held == set()


# -- focus ------------------------------------------------------------------------


def test_focus_sets_the_apps_frontmost_attribute(backend, fake_lib):
    fake_lib.windows = [window(1, "Notes", pid=77), window(2, "Safari", pid=88)]
    fake_lib.get("AXUIElementCreateApplication").returns = "app88"
    fake_lib.get("AXUIElementSetAttributeValue").returns = 0
    backend.focus(2)
    assert fake_lib.calls("AXUIElementCreateApplication") == [(88,)]
    assert fake_lib.calls("AXUIElementSetAttributeValue") == [("app88", "AXFrontmost", "TRUE")]


def test_focus_failures_raise_plain_oserrors(backend, fake_lib):
    fake_lib.windows = [window(1, "Notes", pid=77)]
    with pytest.raises(OSError, match="not on screen"):
        backend.focus(99)
    fake_lib.get("AXUIElementCreateApplication").returns = "app"
    setter = fake_lib.get("AXUIElementSetAttributeValue")
    setter.returns = -25211
    with pytest.raises(OSError, match="Accessibility permission"):
        backend.focus(1)
    setter.returns = -25204
    with pytest.raises(OSError, match="-25204"):
        backend.focus(1)
    fake_lib.missing.add("AXUIElementCreateApplication")
    with pytest.raises(OSError, match="could not bring window 1"):
        backend.focus(1)


# -- secure input -----------------------------------------------------------------


def test_secure_input_reads_carbon(backend, fake_lib):
    """When IsSecureEventInputEnabled returns 1, secure_input() is True."""
    fake_lib.set_carbon(1)
    fake_lib.missing.add("AXUIElementCreateSystemWide")  # even with AX unreadable
    assert backend.secure_input() is True


def test_secure_text_field_counts_as_secure_input(backend, fake_lib):
    """Carbon says 0, but the AX focused element's subrole is AXSecureTextField."""
    fake_lib.set_carbon(0)
    fake_lib.set_focus(subrole="AXSecureTextField")
    assert backend.secure_input() is True
    assert [args[1] for args in fake_lib.calls("AXUIElementCopyAttributeValue")] == [
        "AXFocusedUIElement",
        "AXSubrole",
    ]


def test_a_plain_text_field_with_carbon_off_is_not_secure(backend, fake_lib):
    fake_lib.set_carbon(0)
    fake_lib.set_focus(subrole="AXSearchField")
    assert backend.secure_input() is False


def test_no_focused_element_counts_as_read_and_not_secure(backend, fake_lib):
    fake_lib.set_carbon(0)
    fake_lib.set_focus(error=-25212)  # kAXErrorNoValue
    assert backend.secure_input() is False
    fake_lib.set_focus(subrole_error=-25212)  # focused, but it has no subrole
    assert backend.secure_input() is False


def test_unreadable_focus_is_unknown_not_safe(backend, fake_lib):
    """Carbon says 0 and the AX call is refused, so the answer is None."""
    fake_lib.set_carbon(0)
    fake_lib.set_focus(error=-25211)  # kAXErrorAPIDisabled
    assert backend.secure_input() is None
    fake_lib.set_focus(error=-25204)  # kAXErrorCannotComplete
    assert backend.secure_input() is None


def test_a_missing_symbol_or_exception_is_unknown(backend, fake_lib):
    fake_lib.set_carbon(0)
    fake_lib.missing.add("AXUIElementCreateSystemWide")
    assert backend.secure_input() is None
    fake_lib.missing.clear()

    def explode(*args):
        raise RuntimeError("bad")

    fake_lib.set_focus()
    fake_lib.get("AXUIElementCopyAttributeValue").impl = explode
    assert backend.secure_input() is None
    fake_lib.set_focus(subrole="AXTextField")
    fake_lib.missing.add("IsSecureEventInputEnabled")  # Carbon unreadable, AX says not secure
    assert backend.secure_input() is None


def test_carbon_unreadable_but_ax_secure_is_still_secure(backend, fake_lib):
    fake_lib.missing.add("IsSecureEventInputEnabled")
    fake_lib.set_focus(subrole="AXSecureTextField")
    assert backend.secure_input() is True


# -- session, idle, permissions -------------------------------------------------------


def test_no_session_dictionary_means_no_gui(backend, fake_lib):
    """CGSessionCopyCurrentDictionary returns NULL: lock_state() is None, no GUI session."""
    fake_lib.session = None
    assert backend.lock_state() is None
    assert backend.permissions()["gui_session"] is False


def test_lock_state_reads_the_session_flag_and_releases_the_dictionary(backend, fake_lib):
    fake_lib.session = {"CGSSessionScreenIsLocked": Num(True)}
    assert backend.lock_state() is True
    assert ("CoreFoundation", "CFRelease", (fake_lib.session,)) in fake_lib.log
    assert backend.permissions()["gui_session"] is True
    fake_lib.session = {"CGSSessionScreenIsLocked": Num(False)}
    assert backend.lock_state() is False
    fake_lib.session = {"kCGSSessionOnConsoleKey": Num(True)}  # no lock key: not locked
    assert backend.lock_state() is False


def test_idle_ms_converts_seconds_since_any_input(backend, fake_lib):
    idle = fake_lib.get("CGEventSourceSecondsSinceLastEventType")
    idle.returns = 1.5
    assert backend.idle_ms() == (1500, "")
    assert fake_lib.calls("CGEventSourceSecondsSinceLastEventType") == [(0, 0xFFFFFFFF)]
    idle.returns = -1.0
    ms, why = backend.idle_ms()
    assert ms is None and why
    fake_lib.missing.add("CGEventSourceSecondsSinceLastEventType")
    ms, why = backend.idle_ms()
    assert ms is None and "unreadable" in why


def test_permissions_are_reported(backend, fake_lib):
    """AXIsProcessTrusted returns 0, so permissions()["accessibility"] is False."""
    fake_lib.get("AXIsProcessTrusted").returns = 0
    assert backend.permissions() == {
        "accessibility": False,
        "screen_recording": True,
        "gui_session": True,
    }


def test_screen_recording_is_unknown_when_the_symbol_is_missing(backend, fake_lib):
    fake_lib.missing.add("CGPreflightScreenCaptureAccess")
    assert backend.permissions()["screen_recording"] is None
    fake_lib.missing.clear()
    fake_lib.get("CGPreflightScreenCaptureAccess").returns = 0
    assert backend.permissions()["screen_recording"] is False


def test_idle_and_lock_do_not_crash_without_symbols(backend, fake_lib):
    fake_lib.missing.update({"CGSessionCopyCurrentDictionary", "CGEventSourceSecondsSinceLastEventType"})
    assert backend.lock_state() is None
    assert backend.idle_ms()[0] is None


# -- windows ----------------------------------------------------------------------


def _three(fake_lib):
    fake_lib.windows = [
        window(11, "Safari", "Front", (100, 100, 300, 200)),
        window(12, "Notes", "Mid", (0, 0, 500, 400)),
        window(99, "Window Server", "bar", (0, 0, 1440, 24), layer=25),
        window(13, "Finder", None, (50, 50, 600, 500), pid=900),
    ]


def test_windows_order_gives_above(backend, fake_lib):
    """Front to back: above(third) is the first two rects; the menu bar layer is skipped."""
    _three(fake_lib)
    assert backend.above(13) == [(100, 100, 300, 200), (0, 0, 500, 400)]
    assert backend.above(11) == []
    assert backend.above(404) is None


def test_windows_reports_layer0_in_order_with_the_first_focused(backend, fake_lib):
    _three(fake_lib)
    listing = backend.windows(10)
    assert [w["id"] for w in listing] == [11, 12, 13]
    assert [w["focused"] for w in listing] == [True, False, False]
    assert listing[0] == {
        "id": 11, "title": "Front", "app": "Safari", "pid": 500,
        "x": 100, "y": 100, "w": 300, "h": 200, "focused": True,
    }
    assert listing[2]["title"] == "" and listing[2]["pid"] == 900  # no Screen Recording: no title
    assert [w["id"] for w in backend.windows(2)] == [11, 12]
    assert backend.focused()["id"] == 11


def test_windows_come_back_in_pixels_on_retina(backend, fake_lib):
    fake_lib.set_scale(2.0)
    _three(fake_lib)
    first = backend.windows(1)[0]
    assert (first["x"], first["y"], first["w"], first["h"]) == (200, 200, 600, 400)
    assert backend.above(12) == [(200, 200, 600, 400)]


def test_window_list_options_and_release(backend, fake_lib):
    _three(fake_lib)
    backend.windows(3)
    assert fake_lib.calls("CGWindowListCopyWindowInfo") == [(1 | 16, 0)]  # on screen, no desktop
    assert ("CoreFoundation", "CFRelease", (fake_lib.windows,)) in fake_lib.log


def test_no_windows_and_no_focus(backend, fake_lib):
    fake_lib.windows = None
    assert backend.windows(5) == []
    assert backend.focused() is None
    assert backend.above(1) is None
    assert backend.window_at(5, 5) is None


def test_window_at_finds_the_front_window_under_a_point(backend, fake_lib):
    """Two overlapping canned windows; the front one is returned, outside both gives None."""
    fake_lib.windows = [
        window(21, "Front", bounds=(100, 100, 200, 200)),
        window(22, "Back", bounds=(0, 0, 400, 400)),
    ]
    assert backend.window_at(150, 150) == 21  # in both: the front one
    assert backend.window_at(50, 50) == 22
    assert backend.window_at(300, 300) == 22  # the far edge is outside window 21
    assert backend.window_at(900, 900) is None


def test_window_at_takes_pixels_on_retina_and_skips_other_layers(backend, fake_lib):
    fake_lib.set_scale(2.0)
    fake_lib.windows = [
        window(30, "Bar", bounds=(0, 0, 1440, 24), layer=25),
        window(31, "App", bounds=(100, 100, 200, 200)),
    ]
    assert backend.window_at(300, 300) == 31  # (150, 150) points
    assert backend.window_at(100, 100) is None  # (50, 50) points
    assert backend.window_at(10, 10) is None  # inside the menu bar, which is not layer 0


# -- the contract with the C library -----------------------------------------------------


def test_every_foreign_call_declares_its_signature(backend, fake_lib):
    fake_lib.set_focus(subrole="AXSecureTextField")
    fake_lib.windows = [window(1, "A", bounds=(0, 0, 10, 10))]
    fake_lib.session = {"CGSSessionScreenIsLocked": Num(False)}
    fake_lib.get("AXUIElementCreateApplication").returns = "app"
    fake_lib.get("AXUIElementSetAttributeValue").returns = 0
    backend.idle_ms()
    backend.lock_state()
    backend.windows(3)
    backend.above(1)
    backend.window_at(1, 1)
    backend.secure_input()
    backend.permissions()
    backend.type_text("hi")
    backend.key("cmd+a")
    backend.click(1, 1, "left", 1)
    backend.drag(0, 0, 5, 5, "left", steps=2)
    backend.scroll(1, 1, 0, 1)
    backend.focus(1)
    assert len(fake_lib.funcs) > 20
    for (_, name), func in fake_lib.funcs.items():
        assert func.restype is not _UNSET, f"{name} has no restype"
        assert func.argtypes is not _UNSET, f"{name} has no argtypes"
    # A returned pointer must be a full 64-bit c_void_p, never the default c_int.
    for name in (
        "CFStringCreateWithCString", "CFArrayGetValueAtIndex", "CFDictionaryGetValue",
        "CGWindowListCopyWindowInfo", "CGSessionCopyCurrentDictionary", "CGEventCreateMouseEvent",
        "CGEventCreateKeyboardEvent", "CGEventCreateScrollWheelEvent2",
        "CGDisplayCopyDisplayMode", "AXUIElementCreateApplication", "AXUIElementCreateSystemWide",
    ):
        assert fake_lib.get(name).restype is VP, name
    # A pointer passed in must be declared c_void_p too.
    assert fake_lib.get("CFRelease").argtypes == [VP]
    assert fake_lib.get("CGEventPost").argtypes == [ctypes.c_uint32, VP]
    assert fake_lib.get("CFDictionaryGetValue").argtypes == [VP, VP]
    assert fake_lib.get("CGEventSetFlags").argtypes[0] is VP


def test_every_event_is_released_after_posting(backend, fake_lib):
    backend.click(1, 1, "left", 1)
    backend.key("a")
    backend.scroll(1, 1, 0, 1)
    posted = [args[1] for args in fake_lib.calls("CGEventPost")]
    released = [args[0] for args in fake_lib.calls("CFRelease")]
    assert len(posted) == 7
    assert all(any(r is event for r in released) for event in posted)


@pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS")
def test_real_idle_and_lock_read(monkeypatch):
    """On a real Mac, idle_ms()[0] is an int of at least 0, and lock_state() is True, False or None."""
    monkeypatch.delenv("FARADAY_NO_REAL_DESKTOP", raising=False)
    backend = mac.MacBackend()
    idle, _ = backend.idle_ms()
    assert idle is None or (isinstance(idle, int) and idle >= 0)
    assert backend.lock_state() in (True, False, None)
