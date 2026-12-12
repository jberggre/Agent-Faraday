"""Desktop control: the grant gate, the safety rails, and the X calls.

These tests never touch the real pointer, keyboard or screen: `_display`,
`_xtest`, `lock_state`, `focused_window` and the capture path are replaced. What
they do prove is the part that matters — nothing happens without a grant, the
password and lock guards refuse, every attempt is journalled, and a click or a
key press is sent with the coordinates and ordering it claims.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from Xlib import XK, X

from faraday_ops import config, daemon, desktop, desktop_probe

MOMENT = datetime(2026, 11, 22, 9, 0, tzinfo=UTC)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(desktop, "lock_state", lambda _cfg: False)
    loaded = config.load()
    # The shipped public config has desktop driving switched off; these tests are
    # about what happens when it is on, so they turn it on themselves.
    loaded["desktop"]["enabled"] = True
    return loaded


def _granted(cfg, minutes: float = 10.0, at: datetime = MOMENT) -> dict:
    outcome = desktop.grant(cfg, minutes, "test: the invoice needs fixing", actor="test", now=at)
    assert outcome["ok"], outcome
    return outcome["grant"]


class FakeDisplay:
    """Enough of an X display to record what was asked of the pointer."""

    def __init__(self) -> None:
        self.forward: dict[int, int] = {}
        self.reverse: dict[tuple[int, int], int] = {}
        self.events: list[tuple[str, int]] = []

    def bind(self, name: str, code: int, plain: int, shifted: int | None = None) -> int:
        keysym = XK.string_to_keysym(name) or ord(name)
        self.forward[keysym] = code
        self.reverse[(code, 0)] = plain
        self.reverse[(code, 1)] = shifted if shifted is not None else plain
        return keysym

    def keysym_to_keycode(self, keysym: int) -> int:
        return self.forward.get(int(keysym), 0)

    def keycode_to_keysym(self, code: int, index: int) -> int:
        return self.reverse.get((int(code), int(index)), 0)

    def sync(self) -> None:
        return None


class FakeXtest:
    def __init__(self, display: FakeDisplay) -> None:
        self.display = display

    def fake_input(self, _display, event_type, detail: int = 0, **kwargs: int) -> None:
        if "x" in kwargs and event_type == X.MotionNotify:
            self.display.events.append(("motion", int(kwargs["x"])))
            return
        kind = {
            X.KeyPress: "press",
            X.KeyRelease: "release",
            X.ButtonPress: "button-press",
            X.ButtonRelease: "button-release",
        }.get(event_type, str(event_type))
        self.display.events.append((kind, int(detail)))


@pytest.fixture
def wired(monkeypatch):
    display = FakeDisplay()
    # H shifts to h, i is plain, Shift_L and Control_L are modifiers.
    display.bind("H", 38, ord("h"), ord("H"))
    display.bind("i", 24, ord("i"), ord("I"))
    display.bind("Shift_L", 50, XK.string_to_keysym("Shift_L"))
    display.bind("Control_L", 37, XK.string_to_keysym("Control_L"))
    display.bind("l", 46, ord("l"))

    @contextmanager
    def fake_display():
        yield display

    monkeypatch.setattr(desktop, "_display", fake_display)
    monkeypatch.setattr(desktop, "_xtest", lambda _display: FakeXtest(display))
    monkeypatch.setattr(desktop, "focused_window", lambda _cfg: None)
    monkeypatch.setattr(
        desktop,
        "_focused_window",
        lambda _cfg: ({"id": 77, "title": "Terminal", "class": "Terminal"}, ""),
    )
    monkeypatch.setattr(desktop, "_caps_lock_state", lambda: False)
    return display


# --------------------------------------------------------------------------
# The gate
# --------------------------------------------------------------------------
def test_without_a_grant_every_action_is_refused_and_journalled(cfg, wired):
    result = desktop.type_text(cfg, "hello", now=MOMENT)
    assert result["ok"] is False
    assert "no desktop grant" in result["reason"]
    assert wired.events == []
    lines = [
        json.loads(line)
        for line in (config.data_dir(cfg) / "autonomy.jsonl").read_text().splitlines()
    ]
    assert [line["event"] for line in lines] == ["desktop_refused"]
    assert lines[0]["action"] == "type"


def test_a_grant_needs_a_reason(cfg):
    result = desktop.grant(cfg, 5, "   ")
    assert result["ok"] is False
    assert "reason" in result["reason"]


def test_a_grant_is_capped_not_refused(cfg):
    result = desktop.grant(cfg, 999, "a long job")
    assert result["ok"] is True
    assert result["grant"]["minutes"] == desktop.max_minutes(cfg)
    assert result["capped"] is True


def test_an_expired_grant_refuses(cfg, wired):
    _granted(cfg, minutes=1)
    later = MOMENT + timedelta(minutes=2)
    result = desktop.click(cfg, 10, 20, now=later)
    assert result["ok"] is False
    assert "no desktop grant" in result["reason"]


def test_revoking_stops_the_very_next_action(cfg, wired):
    _granted(cfg)
    assert desktop.click(cfg, 10, 20, now=MOMENT)["ok"] is True
    desktop.revoke(cfg, actor="test", now=MOMENT)
    result = desktop.click(cfg, 10, 20, now=MOMENT)
    assert result["ok"] is False


def test_the_stop_file_refuses_everything(cfg, wired):
    _granted(cfg)
    (config.data_dir(cfg) / "STOP").write_text("stop", encoding="utf-8")
    result = desktop.click(cfg, 10, 20, now=MOMENT)
    assert result["ok"] is False
    assert "STOP" in result["reason"]


def test_a_locked_session_refuses_input_but_allows_looking(cfg, monkeypatch):
    _granted(cfg)
    monkeypatch.setattr(desktop, "lock_state", lambda _cfg: True)
    refused = desktop.type_text(cfg, "hello", now=MOMENT)
    assert refused["ok"] is False
    assert "locked" in refused["reason"]
    granted, why = desktop._authorize(cfg, "screenshot", now=MOMENT, input_action=False)
    assert granted is not None and why == ""


def test_an_unknown_lock_state_refuses_input(cfg, monkeypatch):
    _granted(cfg)
    monkeypatch.setattr(desktop, "lock_state", lambda _cfg: None)
    refused = desktop.key(cfg, "ctrl+l", now=MOMENT)
    assert refused["ok"] is False
    assert "cannot tell" in refused["reason"]


def test_a_password_window_refuses_typing(cfg, wired, monkeypatch):
    _granted(cfg)
    monkeypatch.setattr(
        desktop,
        "_focused_window",
        lambda _cfg: ({"id": 78, "title": "Unlock Login Keyring", "class": "Gnome-shell"}, ""),
    )
    refused = desktop.type_text(cfg, "hunter2", now=MOMENT)
    assert refused["ok"] is False
    assert "authentication" in refused["reason"]
    assert wired.events == []
    # A click is still allowed: the guard is about typing secrets, not the pointer.
    assert desktop.click(cfg, 5, 5, now=MOMENT)["ok"] is True


def test_typing_is_refused_when_the_focused_window_is_unknown(cfg, wired, monkeypatch):
    _granted(cfg)
    monkeypatch.setattr(
        desktop, "_focused_window", lambda _cfg: (None, "cannot tell which window has input focus")
    )
    result = desktop.type_text(cfg, "hi", now=MOMENT)
    assert result["ok"] is False
    assert "focus" in result["reason"]
    assert wired.events == []


def test_typing_is_refused_when_the_focused_window_has_no_title(cfg, wired, monkeypatch):
    _granted(cfg)
    monkeypatch.setattr(
        desktop, "_focused_window", lambda _cfg: ({"id": 79, "title": "", "class": ""}, "")
    )
    result = desktop.type_text(cfg, "hi", now=MOMENT)
    assert result["ok"] is False
    assert "no readable title" in result["reason"]
    assert wired.events == []


def test_a_password_title_outside_the_window_list_still_refuses_typing(cfg, wired, monkeypatch):
    """The guard used to trust `_NET_CLIENT_LIST`; a dialog missing from it bypassed it."""
    _granted(cfg)
    monkeypatch.setattr(desktop, "focused_window", lambda _cfg: None)
    monkeypatch.setattr(
        desktop,
        "_focused_window",
        lambda _cfg: ({"id": 80, "title": "Enter your passphrase", "class": "Gcr-prompter"}, ""),
    )
    result = desktop.type_text(cfg, "secret", now=MOMENT)
    assert result["ok"] is False
    assert "authentication" in result["reason"]
    assert wired.events == []


def test_the_password_guard_walks_up_from_the_focus_window():
    class Node:
        def __init__(self, name=None, parent=None) -> None:
            self.name, self.parent = name, parent

        def get_wm_name(self):
            return self.name

        def query_tree(self):
            return SimpleNamespace(parent=self.parent)

    parent = Node("Unlock Login Keyring")
    assert desktop._window_title(Node(None, parent)) == "Unlock Login Keyring"
    assert desktop._window_title(Node("")) == ""


def test_typing_is_refused_while_caps_lock_is_on(cfg, wired, monkeypatch):
    _granted(cfg)
    monkeypatch.setattr(desktop, "_caps_lock_state", lambda: True)
    result = desktop.type_text(cfg, "hello", now=MOMENT)
    assert result["ok"] is False
    assert "Caps Lock" in result["reason"]
    assert wired.events == []


def test_typing_is_refused_when_caps_lock_cannot_be_read(cfg, wired, monkeypatch):
    _granted(cfg)
    monkeypatch.setattr(desktop, "_caps_lock_state", lambda: None)
    result = desktop.type_text(cfg, "hello", now=MOMENT)
    assert result["ok"] is False
    assert "Caps Lock state" in result["reason"]
    assert wired.events == []


def test_the_rate_limit_stops_a_runaway_loop(cfg, wired, monkeypatch):
    monkeypatch.setitem(cfg.setdefault("desktop", {}), "max_actions_per_minute", 2)
    _granted(cfg)
    assert desktop.move(cfg, 1, 1, now=MOMENT)["ok"] is True
    assert desktop.move(cfg, 2, 2, now=MOMENT)["ok"] is True
    refused = desktop.move(cfg, 3, 3, now=MOMENT)
    assert refused["ok"] is False
    assert "limit 2" in refused["reason"]


# --------------------------------------------------------------------------
# Acting
# --------------------------------------------------------------------------
def test_a_click_sends_the_coordinates_it_was_given(cfg, wired):
    _granted(cfg)
    result = desktop.click(cfg, 640, 480, button=1, count=2, now=MOMENT)
    assert result["ok"] is True
    assert ("motion", 640) in wired.events
    assert wired.events.count(("button-press", 1)) == 2
    assert result["grant"]


def test_typing_uses_shift_for_capitals(cfg, wired):
    _granted(cfg)
    result = desktop.type_text(cfg, "Hi", now=MOMENT)
    assert result["ok"] is True
    assert result["typed"] == 2
    pressed = [detail for kind, detail in wired.events if kind == "press"]
    assert pressed == [50, 38, 24]  # shift, H, i


def test_a_chord_presses_the_modifier_around_the_key(cfg, wired):
    _granted(cfg)
    result = desktop.key(cfg, "ctrl+l", now=MOMENT)
    assert result["ok"] is True
    assert wired.events == [("press", 37), ("press", 46), ("release", 46), ("release", 37)]


def test_a_shifted_symbol_presses_shift_on_the_shared_key(cfg, wired):
    """`@` lives on the `2` key and needs shift — the same rule the live run proved."""
    wired.forward[XK.string_to_keysym("at")] = 11
    wired.reverse[(11, 0)] = ord("2")
    wired.reverse[(11, 1)] = ord("@")
    _granted(cfg)
    result = desktop.type_text(cfg, "@", now=MOMENT)
    assert result["ok"] is True
    assert wired.events == [("press", 50), ("press", 11), ("release", 11), ("release", 50)]


def test_scroll_direction_is_button_4_up_and_5_down(cfg, wired):
    _granted(cfg)
    desktop.scroll(cfg, 10, 20, clicks=3, now=MOMENT)
    assert [detail for kind, detail in wired.events if kind == "button-press"] == [4, 4, 4]
    wired.events.clear()
    desktop.scroll(cfg, 10, 20, clicks=-2, now=MOMENT)
    assert [detail for kind, detail in wired.events if kind == "button-press"] == [5, 5]


def test_a_keysym_this_layout_cannot_reach_is_skipped(cfg, wired):
    """@ at neither level must be reported, not typed as whatever is there."""
    wired.forward[XK.string_to_keysym("at")] = 11
    wired.reverse[(11, 0)] = ord("q")
    wired.reverse[(11, 1)] = ord("Q")
    _granted(cfg)
    result = desktop.type_text(cfg, "@", now=MOMENT)
    assert result["ok"] is False
    assert "no character could be mapped" in result["reason"]
    assert wired.events == []


def test_a_long_text_is_refused_rather_than_truncated(cfg, wired, monkeypatch):
    monkeypatch.setitem(cfg.setdefault("desktop", {}), "max_type_characters", 3)
    _granted(cfg)
    result = desktop.type_text(cfg, "hello", now=MOMENT)
    assert result["ok"] is False
    assert "more than desktop.max_type_characters" in result["reason"]
    assert wired.events == []


def test_stop_interrupts_a_long_typing_run(cfg, wired, monkeypatch):
    _granted(cfg)
    sent: list[int] = []

    def tap(display, keysym, *, shift=False):
        sent.append(keysym)
        if len(sent) == 2:
            (config.data_dir(cfg) / "STOP").write_text("stop", encoding="utf-8")
        return True

    monkeypatch.setattr(desktop, "_tap", tap)
    result = desktop.type_text(cfg, "hello", now=MOMENT)
    assert result["ok"] is False
    assert "STOP" in result["reason"]
    assert result["typed"] == 2
    assert len(sent) == 2


def test_an_x_error_mid_action_is_a_refusal_not_a_traceback(cfg, monkeypatch):
    from Xlib import error as xerror

    _granted(cfg)
    monkeypatch.delenv("FARADAY_NO_REAL_DESKTOP", raising=False)

    class DeadDisplay:
        def sync(self) -> None:
            raise xerror.DisplayError("the X server closed the connection")

        def close(self) -> None:
            return None

    monkeypatch.setattr(desktop, "_xlib", lambda: SimpleNamespace(Display=DeadDisplay))
    monkeypatch.setattr(
        desktop, "_xtest", lambda _display: SimpleNamespace(fake_input=lambda *a, **k: None)
    )
    monkeypatch.setenv("DISPLAY", ":99")
    result = desktop.move(cfg, 10, 20, now=MOMENT)
    assert result["ok"] is False
    assert "X server" in result["reason"]
    lines = [
        json.loads(line)
        for line in (config.data_dir(cfg) / "autonomy.jsonl").read_text().splitlines()
    ]
    assert lines[-1]["event"] == "desktop_refused"


def test_scroll_reports_what_it_actually_sent(cfg, wired):
    _granted(cfg)
    result = desktop.scroll(cfg, 10, 20, clicks=50, now=MOMENT)
    assert result["ok"] is True
    assert result["clicks"] == 30
    assert result["capped"] is True
    assert result["requested"] == 50
    assert len([event for event in wired.events if event[0] == "button-press"]) == 30


def test_a_key_this_keyboard_does_not_have_is_named(cfg, wired):
    _granted(cfg)
    result = desktop.key(cfg, "ctrl+F13", now=MOMENT)
    assert result["ok"] is False
    assert "cannot map" in result["reason"]


def test_a_capture_stays_on_this_disk(cfg, wired, monkeypatch):
    _granted(cfg)
    monkeypatch.delenv("FARADAY_NO_REAL_DESKTOP", raising=False)
    written: dict[str, bytes] = {}

    def fake_capture(target: Path, region) -> None:
        written["path"] = str(target)
        target.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)

    monkeypatch.setattr(desktop.shutil, "which", lambda name: None if name == "scrot" else "/bin/x")
    monkeypatch.setattr(desktop, "_capture_xlib", fake_capture)
    result = desktop.screenshot(cfg, now=MOMENT)
    assert result["ok"] is True
    assert Path(result["path"]).is_file()
    assert result["sha256"]
    assert "does not upload" in result["note"]
    assert Path(result["path"]).parent == desktop.capture_dir(cfg)


def test_windows_are_reported_with_geometry(cfg):
    listing = desktop.windows(cfg)  # the real server, if this test host has one
    if not listing["ok"]:
        pytest.skip(f"no X display here: {listing.get('reason')}")
    for item in listing["windows"]:
        assert item["w"] > 0 and item["h"] > 0
        assert isinstance(item["title"], str)
        assert item["id"] > 0


def test_windows_above_uses_stacking_order_and_later_override_redirect_children(monkeypatch):
    class FakeWindow:
        def __init__(self, window_id, rect, *, parent=None, override=False):
            self.id = window_id
            self.rect = rect
            self.parent = parent
            self.override_redirect = override

        def query_tree(self):
            return SimpleNamespace(parent=self.parent, children=[])

        def get_geometry(self):
            return SimpleNamespace(width=self.rect[2], height=self.rect[3])

        def get_attributes(self):
            return SimpleNamespace(map_state=X.IsViewable, override_redirect=self.override_redirect, _class=X.InputOutput)

        def get_wm_name(self):
            return ""

        def get_wm_class(self):
            return ("", "")

    root = FakeWindow(1, (0, 0, 800, 600))
    behind = FakeWindow(10, (0, 0, 50, 50), parent=root)
    frame = FakeWindow(40, (95, 95, 110, 110), parent=root)
    target = FakeWindow(41, (100, 100, 100, 100), parent=frame)
    stacked_above = FakeWindow(42, (110, 110, 20, 20), parent=root)
    override_below = FakeWindow(43, (120, 120, 10, 10), parent=root, override=True)
    override_above = FakeWindow(44, (130, 130, 10, 10), parent=root, override=True)
    children = [behind, override_below, frame, stacked_above, override_above]
    root.query_tree = lambda: SimpleNamespace(parent=None, children=children)
    root.get_full_property = lambda _atom, _kind: SimpleNamespace(value=[10, 41, 42])
    windows = {item.id: item for item in children}
    windows[target.id] = target

    class FakeDisplay:
        def screen(self):
            return SimpleNamespace(root=root)

        def intern_atom(self, name):
            return name

        def create_resource_object(self, _kind, window_id):
            return windows[window_id]

    @contextmanager
    def fake_display():
        yield FakeDisplay()

    monkeypatch.setattr(desktop, "_display", fake_display)
    monkeypatch.setattr(desktop, "absolute_origin", lambda window, _display: window.rect[:2])

    assert desktop.windows_above({}, 41) == [
        (110, 110, 20, 20),
        (130, 130, 10, 10),
    ]


def test_idle_time_comes_from_the_screensaver_extension(monkeypatch):
    root = SimpleNamespace()
    display = SimpleNamespace(screen=lambda: SimpleNamespace(root=root))
    from Xlib.ext import screensaver

    monkeypatch.setattr(screensaver, "query_info", lambda drawable: SimpleNamespace(idle=1234))
    assert desktop._screensaver_idle(display) == 1234


def test_absolute_origin_asks_the_root_for_the_window_corner():
    """`window.translate_coords(root)` is the negation of the answer we want.

    python-xlib's `translate_coords` treats the receiver as the destination, so
    calling it on the window returns the root's origin inside the window frame.
    The bug reported every window at mirrored coordinates; `xwininfo` is the
    authority this encodes.
    """

    class FakeWindow:
        def __init__(self) -> None:
            self.used = False

        def translate_coords(self, _root, _x, _y):  # the wrong direction
            self.used = True
            return SimpleNamespace(x=-100, y=-137)

    class FakeRoot:
        def __init__(self) -> None:
            self.calls: list[tuple[object, int, int]] = []

        def translate_coords(self, window, x, y):
            self.calls.append((window, x, y))
            return SimpleNamespace(x=100, y=137)

    root = FakeRoot()
    window = FakeWindow()
    display = SimpleNamespace(screen=lambda: SimpleNamespace(root=root))
    assert desktop.absolute_origin(window, display) == (100, 137)
    assert window.used is False, "the window was asked for the direction that returns negatives"
    assert root.calls == [(window, 0, 0)]


def test_a_control_keysym_has_a_name_and_no_character():
    from Xlib import XK

    assert "Control" in desktop_probe._keysym_name(XK.XK_Control_L)
    assert desktop_probe._char(int(XK.XK_Control_L)) == ""
    assert desktop_probe._char(ord("H")) == "H"


def test_the_selftest_refuses_without_a_grant(cfg):
    report = desktop_probe.run_selftest(cfg)
    assert report["ok"] is False
    assert "grant" in report["reason"]
    assert report["checks"] == []


def test_a_skipped_check_never_reads_as_a_pass():
    """A grant too narrow to run a check must report "not run", not "passed"."""
    checks = [
        desktop_probe._check("proved", True, "ok"),
        desktop_probe._skip("not run", "the owner's grant does not include pointer"),
    ]
    assert desktop_probe._all_ok(checks) is True
    assert checks[1]["ok"] is None
    assert checks[1]["skipped"] is True
    assert desktop_probe._all_ok([desktop_probe._check("failed", False, "no")]) is False


def test_status_reports_the_live_grant_and_its_remaining_time(cfg):
    _granted(cfg, minutes=10)
    report = desktop.status(cfg, now=MOMENT)
    assert report["grant"]["remaining_s"] == 600
    assert report["grant"]["reason"].startswith("test:")
    assert report["capabilities"]["available"] in (True, False)
    assert report["rate_limit_per_minute"] >= 1


# --------------------------------------------------------------------------
# Asking for it from Telegram
# --------------------------------------------------------------------------
class Recorder:
    delivers = True

    def __init__(self) -> None:
        self.texts: list[str] = []

    def send(self, text: str) -> None:
        self.texts.append(text)


def test_the_owner_can_grant_from_a_message(cfg, wired):
    notifier = Recorder()
    result = daemon.handle_command(
        cfg,
        {"command": "desktop", "argument": "5m the invoice is open", "user_id": 7},
        now=MOMENT,
        notifier=notifier,
    )
    assert result["ok"] is True
    grant = desktop.active_grant(cfg, now=MOMENT)
    assert grant is not None
    assert grant["actor"] == "telegram:7"
    assert "5 min" in result["reply"]
    assert notifier.texts and "Desktop granted" in notifier.texts[0]


def test_a_grant_without_a_reason_is_refused_over_telegram(cfg, wired):
    notifier = Recorder()
    result = daemon.handle_command(
        cfg,
        {"command": "desktop", "argument": "5m", "user_id": 7},
        now=MOMENT,
        notifier=notifier,
    )
    assert result["ok"] is False
    assert "reason" in result["reply"]
    assert desktop.active_grant(cfg, now=MOMENT) is None


def test_desktop_off_revokes_from_a_message(cfg, wired):
    _granted(cfg)
    result = daemon.handle_command(
        cfg, {"command": "desktop", "argument": "off", "user_id": 7}, now=MOMENT, notifier=Recorder()
    )
    assert result["ok"] is True
    assert desktop.active_grant(cfg, now=MOMENT) is None


def test_look_without_a_grant_says_so_and_writes_nothing(cfg, wired):
    notifier = Recorder()
    result = daemon.handle_command(
        cfg, {"command": "look", "argument": "", "user_id": 7}, now=MOMENT, notifier=notifier
    )
    assert result["ok"] is False
    assert "Not looking" in result["reply"]
    assert not any(desktop.capture_dir(cfg).glob("*.png")) if desktop.capture_dir(cfg).exists() else True


def test_click_and_type_over_telegram_need_a_grant_first(cfg, wired):
    refused = daemon.handle_command(
        cfg, {"command": "click", "argument": "10 20", "user_id": 7}, now=MOMENT, notifier=Recorder()
    )
    assert refused["ok"] is False
    assert "Not clicked" in refused["reply"]

    _granted(cfg)
    clicked = daemon.handle_command(
        cfg, {"command": "click", "argument": "10 20", "user_id": 7}, now=MOMENT, notifier=Recorder()
    )
    assert clicked["ok"] is True
    typed = daemon.handle_command(
        cfg, {"command": "type", "argument": "Hi", "user_id": 7}, now=MOMENT, notifier=Recorder()
    )
    assert typed["ok"] is True
    assert typed["typed"] == 2


def test_the_telegram_parser_accepts_the_desktop_commands():
    from daemons import telegram_control as control

    assert control.parse_command("/desktop@faraday_bot 10m invoice") == ("desktop", "10m invoice")
    for name in ("desktop", "look", "click", "type", "key"):
        assert name in control.COMMANDS


# --------------------------------------------------------------------------
# Scopes and window allowlists
# --------------------------------------------------------------------------
def test_an_unscoped_grant_is_the_default_and_allows_every_action(cfg, wired):
    grant = _granted(cfg)
    assert grant["scopes"] == []
    assert grant["windows"] == []
    assert desktop.click(cfg, 10, 20, now=MOMENT)["ok"] is True
    assert desktop.type_text(cfg, "Hi", now=MOMENT)["ok"] is True
    allowed, why = desktop._authorize(cfg, "screenshot", now=MOMENT, input_action=False)
    assert allowed is not None and why == ""


def test_a_scoped_grant_refuses_actions_outside_its_scope(cfg, wired):
    outcome = desktop.grant(cfg, 10, "test: answer one email", actor="test", scopes=["keyboard"], now=MOMENT)
    assert outcome["ok"] is True
    assert outcome["grant"]["scopes"] == ["keyboard"]
    assert desktop.type_text(cfg, "Hi", now=MOMENT)["ok"] is True
    sent = len(wired.events)
    refused = desktop.click(cfg, 10, 20, now=MOMENT)
    assert refused["ok"] is False
    assert "scoped to keyboard" in refused["reason"]
    assert "needs pointer" in refused["reason"]
    assert desktop.move(cfg, 30, 40, now=MOMENT)["ok"] is False
    assert desktop.scroll(cfg, 30, 40, now=MOMENT)["ok"] is False
    assert desktop.drag(cfg, (1, 1), (2, 2), now=MOMENT)["ok"] is False
    assert desktop._authorize(cfg, "focus_window", now=MOMENT)[0] is None
    assert len(wired.events) == sent, "a refused action sent nothing"
    lines = [
        json.loads(line)
        for line in (config.data_dir(cfg) / "autonomy.jsonl").read_text().splitlines()
    ]
    assert lines[-1]["event"] == "desktop_refused"
    assert "scoped to keyboard" in lines[-1]["reason"]


def test_a_see_only_grant_cannot_drive_the_pointer(cfg, wired):
    desktop.grant(cfg, 10, "test: look at the head", actor="test", scopes="see", now=MOMENT)
    assert desktop._authorize(cfg, "screenshot", now=MOMENT, input_action=False)[0] is not None
    assert desktop.click(cfg, 1, 1, now=MOMENT)["ok"] is False


def test_scopes_can_be_written_as_a_comma_separated_string(cfg, wired):
    outcome = desktop.grant(cfg, 10, "test", actor="test", scopes="keyboard, see", now=MOMENT)
    assert outcome["ok"] is True
    assert outcome["grant"]["scopes"] == ["keyboard", "see"]
    assert desktop._authorize(cfg, "screenshot", now=MOMENT, input_action=False)[0] is not None
    assert desktop.click(cfg, 1, 1, now=MOMENT)["ok"] is False


def test_an_unknown_scope_is_refused_when_the_grant_is_asked_for(cfg):
    outcome = desktop.grant(cfg, 10, "test", actor="test", scopes=["keybord"], now=MOMENT)
    assert outcome["ok"] is False
    assert "unknown scope" in outcome["reason"]
    assert "keyboard" in outcome["reason"]
    assert desktop.active_grant(cfg, now=MOMENT) is None


def test_a_window_allowlist_refuses_typing_into_another_window(cfg, wired):
    desktop.grant(cfg, 10, "test", actor="test", windows=["Calculator"], now=MOMENT)
    result = desktop.type_text(cfg, "Hi", now=MOMENT)  # the fixture's focus is Terminal
    assert result["ok"] is False
    assert "window allowlist" in result["reason"]
    assert wired.events == []


def test_a_window_allowlist_matches_a_title_or_class_substring(cfg, wired):
    desktop.grant(cfg, 10, "test", actor="test", windows=["termin"], now=MOMENT)
    assert desktop.type_text(cfg, "Hi", now=MOMENT)["ok"] is True
    assert wired.events


def test_a_window_allowlist_can_name_a_window_id(cfg, wired, monkeypatch):
    desktop.grant(cfg, 10, "test", actor="test", windows=["id:4242"], now=MOMENT)
    monkeypatch.setattr(
        desktop, "_focused_window", lambda _cfg: ({"id": 4242, "title": "xterm", "class": "XTerm"}, "")
    )
    assert desktop.type_text(cfg, "Hi", now=MOMENT)["ok"] is True
    monkeypatch.setattr(
        desktop, "_focused_window", lambda _cfg: ({"id": 9, "title": "xterm", "class": "XTerm"}, "")
    )
    assert desktop.type_text(cfg, "Hi", now=MOMENT)["ok"] is False


def test_a_window_allowlist_refuses_a_click_outside_it(cfg, wired, monkeypatch):
    desktop.grant(cfg, 10, "test", actor="test", windows=["Terminal"], now=MOMENT)
    monkeypatch.setattr(
        desktop, "_window_at", lambda _cfg, _x, _y: ({"id": 5, "title": "Bank", "class": "Firefox"}, "")
    )
    result = desktop.click(cfg, 10, 20, now=MOMENT)
    assert result["ok"] is False
    assert "outside this grant" in result["reason"]
    assert wired.events == []


def test_a_window_allowlist_permits_a_click_inside_it(cfg, wired, monkeypatch):
    desktop.grant(cfg, 10, "test", actor="test", windows=["Terminal"], now=MOMENT)
    monkeypatch.setattr(
        desktop,
        "_window_at",
        lambda _cfg, _x, _y: ({"id": 5, "title": "Terminal", "class": "Terminal"}, ""),
    )
    assert desktop.click(cfg, 10, 20, now=MOMENT)["ok"] is True


def test_a_window_allowlist_fails_closed_when_the_pointer_target_is_unknown(cfg, wired, monkeypatch):
    desktop.grant(cfg, 10, "test", actor="test", windows=["Terminal"], now=MOMENT)
    monkeypatch.setattr(
        desktop, "_window_at", lambda _cfg, _x, _y: (None, "nothing but the desktop is under that point")
    )
    result = desktop.click(cfg, 10, 20, now=MOMENT)
    assert result["ok"] is False
    assert "desktop" in result["reason"]
    assert wired.events == []


def test_a_drag_must_stay_inside_the_allowlist_at_both_ends(cfg, wired, monkeypatch):
    desktop.grant(cfg, 10, "test", actor="test", windows=["Terminal"], now=MOMENT)

    def window_at(_cfg, x, _y):
        return ({"id": 5, "title": "Terminal" if x < 100 else "Bank", "class": ""}, "")

    monkeypatch.setattr(desktop, "_window_at", window_at)
    result = desktop.drag(cfg, (10, 10), (400, 10), now=MOMENT)
    assert result["ok"] is False
    assert "outside this grant" in result["reason"]
    assert wired.events == []


def test_an_unscoped_grant_never_asks_which_window_is_under_the_pointer(cfg, wired, monkeypatch):
    desktop.grant(cfg, 10, "test", actor="test", now=MOMENT)

    def boom(*_args, **_kwargs):
        raise AssertionError("_window_at should not be consulted without window rules")

    monkeypatch.setattr(desktop, "_window_at", boom)
    assert desktop.click(cfg, 10, 20, now=MOMENT)["ok"] is True


def test_an_invalid_window_rule_is_refused_at_grant_time(cfg):
    outcome = desktop.grant(cfg, 10, "test", actor="test", windows=["id:abc"], now=MOMENT)
    assert outcome["ok"] is False
    assert "needs a number" in outcome["reason"]
    assert desktop.active_grant(cfg, now=MOMENT) is None


def test_too_many_window_rules_are_refused_rather_than_dropped(cfg):
    outcome = desktop.grant(
        cfg, 10, "test", actor="test", windows=[f"window-{index}" for index in range(25)], now=MOMENT
    )
    assert outcome["ok"] is False
    assert "more than" in outcome["reason"]


def test_the_window_under_a_point_comes_from_the_server_pointer(cfg, monkeypatch):
    frame = SimpleNamespace(id=7)
    frame.query_tree = lambda: SimpleNamespace(children=[SimpleNamespace(id=42)])
    root = SimpleNamespace(query_pointer=lambda: SimpleNamespace(child=frame))
    display = SimpleNamespace(screen=lambda: SimpleNamespace(root=root))

    @contextmanager
    def fake_display():
        yield display

    monkeypatch.setattr(desktop, "_display", fake_display)
    monkeypatch.setattr(
        desktop,
        "windows",
        lambda _cfg, limit=60: {
            "ok": True,
            "windows": [
                {
                    "id": 42,
                    "title": "Calculator",
                    "class": "Gnome-calculator",
                    "x": 0,
                    "y": 0,
                    "w": 100,
                    "h": 100,
                }
            ],
            "focused": None,
        },
    )
    info, why = desktop._window_at(cfg, 10, 10)
    assert why == ""
    assert info is not None and info["id"] == 42
    assert info["title"] == "Calculator"

    root.query_pointer = lambda: SimpleNamespace(child=None)
    info, why = desktop._window_at(cfg, 10, 10)
    assert info is None
    assert "desktop" in why


def test_the_pointer_frame_is_queried_while_the_display_is_open(cfg, monkeypatch):
    """`query_tree` is a round trip; reading it after the display closed found nothing.

    The live selftest caught this: every mutter frame resolved to "not listed",
    so an allowlisted click at a point over the allowed window was refused.
    """
    state = {"open": False}

    class Frame:
        id = 7

        def query_tree(self):
            assert state["open"], "the frame was queried after the display had closed"
            return SimpleNamespace(children=[SimpleNamespace(id=42)])

    frame = Frame()
    display = SimpleNamespace(
        screen=lambda: SimpleNamespace(
            root=SimpleNamespace(query_pointer=lambda: SimpleNamespace(child=frame))
        )
    )

    @contextmanager
    def fake_display():
        state["open"] = True
        try:
            yield display
        finally:
            state["open"] = False

    monkeypatch.setattr(desktop, "_display", fake_display)
    monkeypatch.setattr(
        desktop,
        "windows",
        lambda _cfg, limit=60: {
            "ok": True,
            "windows": [
                {
                    "id": 42,
                    "title": "Calculator",
                    "class": "Gnome-calculator",
                    "x": 0,
                    "y": 0,
                    "w": 100,
                    "h": 100,
                }
            ],
            "focused": None,
        },
    )
    info, why = desktop._window_at(cfg, 10, 10)
    assert why == ""
    assert info is not None and info["id"] == 42


def test_an_unlisted_window_under_the_pointer_is_refused_not_guessed(cfg, monkeypatch):
    """Geometry must not name a window: the click goes where the server delivers it."""
    unlisted = SimpleNamespace(id=99, query_tree=lambda: SimpleNamespace(children=[]))
    root = SimpleNamespace(query_pointer=lambda: SimpleNamespace(child=unlisted))
    display = SimpleNamespace(screen=lambda: SimpleNamespace(root=root))

    @contextmanager
    def fake_display():
        yield display

    monkeypatch.setattr(desktop, "_display", fake_display)
    monkeypatch.setattr(
        desktop,
        "windows",
        lambda _cfg, limit=60: {
            "ok": True,
            "windows": [
                {
                    "id": 42,
                    "title": "Calculator",
                    "class": "Gnome-calculator",
                    "x": 0,
                    "y": 0,
                    "w": 100,
                    "h": 100,
                }
            ],
            "focused": None,
        },
    )
    # The unlisted window sits on the same pixels as the listed one; guessing by
    # geometry would answer "Calculator" and allow a click aimed elsewhere.
    info, why = desktop._window_at(cfg, 10, 10)
    assert info is None
    assert "does not list" in why


def test_status_reports_the_grant_scopes_and_window_rules(cfg):
    desktop.grant(
        cfg, 10, "test", actor="test", scopes=["keyboard"], windows=["Calculator"], now=MOMENT
    )
    report = desktop.status(cfg, now=MOMENT)
    assert report["grant"]["scopes"] == ["keyboard"]
    assert report["grant"]["windows"] == ["Calculator"]
    assert report["recent_grants"][-1]["scopes"] == ["keyboard"]


def test_a_grant_written_before_scopes_existed_is_unscoped(cfg, wired):
    """The grants file is data on disk; an old record must not lose its meaning."""
    desktop.save_grants(
        cfg,
        {
            "version": 1,
            "grants": [
                {
                    "id": "dg-old",
                    "issued_at": MOMENT.isoformat(),
                    "expires_at": (MOMENT + timedelta(minutes=10)).isoformat(),
                    "minutes": 10.0,
                    "reason": "written by an older build",
                    "actor": "cli",
                    "revoked_at": None,
                    "actions": 0,
                    "recent": [],
                }
            ],
        },
    )
    assert desktop.active_grant(cfg, now=MOMENT) is not None
    assert desktop.click(cfg, 10, 20, now=MOMENT)["ok"] is True
    assert desktop.type_text(cfg, "Hi", now=MOMENT)["ok"] is True
