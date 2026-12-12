from __future__ import annotations

import base64
import contextlib
import json
import stat
import threading
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest

from faraday_ops.workbench import screen_tools
from faraday_ops.workbench.driver import drive
from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.runtime import AgentRuntime
from faraday_ops.workbench.service import WorkbenchService
from faraday_ops.workbench.tools import ToolPreview


@pytest.fixture(autouse=True)
def fake_accessibility(monkeypatch):
    monkeypatch.setattr(screen_tools.a11y, "controls", lambda _window: [])


def desktop(grant_path, *, available: bool = True):
    def active_grant(_cfg):
        try:
            return json.loads(grant_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None

    return SimpleNamespace(
        active_grant=active_grant,
        capabilities=lambda _cfg: {"available": available},
    )


def test_screen_tools_need_private_local_vision_x11_and_a_scoped_grant(tmp_path):
    cfg = {"data_dir": str(tmp_path)}
    grant_path = tmp_path / "fake-grants.json"
    grant = {"id": "test-grant", "scopes": ["see", "pointer", "keyboard", "window"], "windows": ["id:41"]}
    grant_path.write_text(json.dumps(grant), encoding="utf-8")
    fake_desktop = desktop(grant_path)

    assert screen_tools.availability(
        cfg,
        private=True,
        local_provider=True,
        vision=True,
        desktop_module=fake_desktop,
    ) == (True, "")
    for conditions in (
        {"private": False},
        {"local_provider": False},
        {"vision": False},
        {"owner_run": False},
    ):
        args = {
            "private": True,
            "local_provider": True,
            "vision": True,
            "desktop_module": fake_desktop,
            **conditions,
        }
        available, reason = screen_tools.availability(cfg, **args)
        assert not available and reason
    available, reason = screen_tools.availability(
        cfg,
        private=True,
        local_provider=True,
        vision=True,
        desktop_module=desktop(grant_path, available=False),
    )
    assert not available and "Desktop control" in reason
    for bad_grant in (
        None,
        {"id": "missing-scope", "scopes": [], "windows": ["id:41"]},
        {"id": "missing-window", "scopes": grant["scopes"], "windows": []},
        {"id": "malformed-scope", "scopes": "see,keyboard", "windows": ["id:41"]},
        {"id": "malformed-windows", "scopes": grant["scopes"], "windows": "id:41"},
    ):
        grant_path.write_text(json.dumps(bad_grant), encoding="utf-8")
        available, reason = screen_tools.availability(
            cfg,
            private=True,
            local_provider=True,
            vision=True,
            desktop_module=desktop(grant_path),
        )
        assert not available and reason


def test_screen_text_is_bounded_and_removes_controls_and_bidi(tmp_path):
    del tmp_path
    text = "  Send\u202e\u0007\u200b now  "
    assert screen_tools.clean_screen_text(text) == "Send now"
    assert len(screen_tools.clean_screen_text("x" * 1000, limit=20)) == 20


def test_consequential_names_are_folded_before_matching(tmp_path):
    del tmp_path
    assert screen_tools.consequential("  RÉPONDRE \n maintenant ")
    assert screen_tools.consequential("PAY")
    assert screen_tools.consequential("送信")
    assert screen_tools.consequential("Отправить")
    assert not screen_tools.consequential("compose message")


def test_screen_previews_are_unavailable_without_a_recent_look(tmp_path):
    state = screen_tools.ScreenState("run-a")
    assert state.looks == {}
    assert not (tmp_path / "fake-grants.json").exists()


class FakeDesktop:
    def __init__(self, grant_path, windows=None):
        self.grant_path = grant_path
        self.window_rows = windows or [
            {"id": 41, "title": 'Owner "window"', "class": "Browser", "x": 20, "y": 30, "w": 100, "h": 80, "focused": True}
        ]
        self.focused = self.window_rows[0]
        self.clicks = []
        self.scrolls = []
        self.capture_calls = 0
        self.locked = False
        self.idle = 1200
        self.idle_values = []
        self.image_color = (30, 60, 90)
        self.typed = []
        self.above = []
        self.focus_calls = []
        self.focus_fails = False

    def active_grant(self, _cfg):
        return json.loads(self.grant_path.read_text(encoding="utf-8"))

    def capabilities(self, _cfg):
        return {"available": True, "session": "x11"}

    def windows(self, _cfg, *, limit):
        return {"ok": True, "windows": self.window_rows[:limit]}

    def focused_window(self, _cfg):
        return self.focused

    def screenshot(self, _cfg, *, path):
        self.capture_calls += 1
        Image.new("RGB", (200, 160), self.image_color).save(path, format="PNG")
        return {"ok": True}

    def focus(self, _cfg, window_id):
        self.focus_calls.append(window_id)
        if self.focus_fails:
            return {"ok": False, "reason": "focus refused"}
        self.focused = next(row for row in self.window_rows if row["id"] == window_id)
        return {"ok": True}

    def windows_above(self, _cfg, _window_id):
        return self.above

    def scroll(self, _cfg, x, y, *, clicks):
        self.scrolls.append((x, y, clicks))
        return {"ok": True}

    def click(self, _cfg, x, y):
        self.clicks.append((x, y))
        return {"ok": True}

    def key(self, *_args, **_kwargs):
        return {"ok": True}

    def type_text(self, _cfg, text):
        self.typed.append(text)
        return {"ok": True}

    def lock_state(self, _cfg):
        return self.locked

    def idle_ms(self):
        if self.idle_values:
            return self.idle_values.pop(0), ""
        return self.idle, ""


def _screen_context(tmp_path, *, windows=None):
    grants = tmp_path / "fake-grants.json"
    grants.write_text(
        json.dumps(
            {
                "id": "fake-active",
                "scopes": ["see", "pointer", "keyboard", "window"],
                "windows": ["id:41"],
            }
        ),
        encoding="utf-8",
    )
    fake = FakeDesktop(grants, windows)
    state = screen_tools.ScreenState(
        "run-a",
        cfg={"data_dir": str(tmp_path)},
        desktop_module=fake,
        private=True,
        local_provider=True,
        vision=True,
        owner_run=True,
        capture_dir=tmp_path / "private" / "run-a",
    )
    ctx = SimpleNamespace(screen_state=state)
    return ctx, state, fake


def test_look_returns_only_the_allowed_crop_and_keeps_it_private(tmp_path):
    ctx, state, _fake = _screen_context(tmp_path)
    result = screen_tools.screen_look(ctx, {"window": "id:41"})

    assert result.ok
    assert result.data["title"] == '"Owner \\"window\\""'
    assert "path" not in result.data
    image = Image.open(__import__("io").BytesIO(base64.b64decode(result.image["b64"])))
    assert image.size == (100, 80)
    capture = next(state.capture_dir.glob("look-*.png"))
    assert stat.S_IMODE(capture.stat().st_mode) == 0o600
    assert stat.S_IMODE(state.capture_dir.stat().st_mode) == 0o700


def test_focus_and_scroll_use_only_the_named_granted_window(tmp_path):
    ctx, _state, fake = _screen_context(tmp_path)

    assert screen_tools.screen_focus(ctx, {"window": "id:41"}).ok
    assert fake.focused["id"] == 41
    assert screen_tools.screen_scroll(ctx, {"window": "id:41", "dx": 0, "dy": 1}).ok
    assert fake.scrolls == [(70, 70, 1)]
    assert not screen_tools.screen_scroll(
        ctx, {"window": "id:41", "dx": 1, "dy": 1}
    ).ok


def test_overlapped_window_is_never_returned(tmp_path):
    target = {"id": 41, "title": "Allowed", "class": "Browser", "x": 20, "y": 30, "w": 100, "h": 80}
    overlay = {"id": 42, "title": "Overlay", "class": "Dialog", "x": 50, "y": 50, "w": 20, "h": 20}
    ctx, _state, fake = _screen_context(tmp_path, windows=[target, overlay])
    fake.above = [(50, 50, 20, 20)]

    result = screen_tools.screen_look(ctx, {"window": "id:41"})
    assert not result.ok and "overlaps" in result.error
    assert fake.capture_calls == 1
    assert result.image is None


def test_windows_behind_target_do_not_cover_it(tmp_path):
    target = {"id": 41, "title": "Allowed", "class": "Browser", "x": 20, "y": 30, "w": 100, "h": 80}
    behind = {"id": 42, "title": "Behind", "class": "Browser", "x": 50, "y": 50, "w": 20, "h": 20}
    ctx, _state, fake = _screen_context(tmp_path, windows=[behind, target])
    fake.above = []

    fake.focused = next(row for row in fake.window_rows if row["id"] == 41)
    assert screen_tools.screen_look(ctx, {"window": "id:41"}).ok
    assert fake.capture_calls == 1


def test_look_crops_to_the_visible_screen_intersection(tmp_path):
    target = {"id": 41, "title": "Allowed", "class": "Browser", "x": -20, "y": 30, "w": 100, "h": 80}
    ctx, state, _fake = _screen_context(tmp_path, windows=[target])

    result = screen_tools.screen_look(ctx, {"window": "id:41"})
    assert result.ok
    image = Image.open(__import__("io").BytesIO(base64.b64decode(result.image["b64"])))
    assert image.size == (80, 80)
    assert state.looks[41].geometry == (0, 30, 80, 80)


def test_click_preview_marks_consequential_target_and_never_acts_without_fresh_guards(
    tmp_path, monkeypatch
):
    ctx, state, fake = _screen_context(tmp_path)
    monkeypatch.setattr(
        screen_tools.a11y,
        "controls",
        lambda _window: [
            screen_tools.a11y.Element("button", "RÉPONDRE", False, False, (25, 35, 40, 20))
        ],
    )
    assert screen_tools.screen_look(ctx, {"window": "id:41"}).ok
    args = {"window": "id:41", "control": 1, "why": "Owner asked"}
    preview = screen_tools.prepare_approval(ctx, "screen_click", args)

    assert preview["whole_window"] is True
    assert '"RÉPONDRE"' in preview["target"]
    assert screen_tools.owner_picture(state, preview["picture_path"]).startswith("data:image/png;base64,")
    assert stat.S_IMODE(Path(preview["picture_path"]).stat().st_mode) == 0o600
    screen_tools.authorize_action(ctx)
    fake.locked = True
    result = screen_tools.screen_click(ctx, args)
    assert not result.ok and "locked" in result.error
    assert fake.clicks == []


def test_approved_click_rechecks_live_grant_focus_geometry_and_owner_idle(tmp_path, monkeypatch):
    for scenario in ("grant", "geometry", "idle"):
        case_root = tmp_path / scenario
        case_root.mkdir()
        ctx, _state, fake = _screen_context(case_root)
        monkeypatch.setattr(
            screen_tools.a11y,
            "controls",
            lambda *_args: [
                screen_tools.a11y.Element("button", "Continue", False, False, (25, 35, 40, 20))
            ],
        )
        assert screen_tools.screen_look(ctx, {"window": "id:41"}).ok
        args = {"window": "id:41", "control": 1, "why": "Continue"}
        screen_tools.prepare_approval(ctx, "screen_click", args)
        screen_tools.authorize_action(ctx)
        if scenario == "grant":
            fake.grant_path.write_text(
                json.dumps({"scopes": ["see"], "windows": ["id:41"]}),
                encoding="utf-8",
            )
        elif scenario == "geometry":
            fake.window_rows[0]["x"] += 1
        else:
            fake.idle_values = [1200, 0]
        result = screen_tools.screen_click(ctx, args)
        assert not result.ok, scenario
        assert fake.clicks == [], scenario


def test_approved_click_refocuses_target_and_uses_accessible_control_center(tmp_path, monkeypatch):
    ctx, _state, fake = _screen_context(tmp_path)
    element = screen_tools.a11y.Element("button", "Open", False, False, (25, 35, 40, 20))
    monkeypatch.setattr(screen_tools.a11y, "controls", lambda _window: [element])
    assert screen_tools.screen_look(ctx, {"window": "id:41"}).ok
    args = {"window": "id:41", "control": 1, "why": "Open"}
    screen_tools.prepare_approval(ctx, "screen_click", args)
    screen_tools.authorize_action(ctx)

    other = {"id": 42, "title": "Faraday", "class": "Browser", "x": 140, "y": 30, "w": 40, "h": 40}
    fake.window_rows.append(other)
    fake.focused = other
    result = screen_tools.screen_click(ctx, args)

    assert result.ok
    assert fake.focus_calls == [41]
    assert fake.clicks == [(45, 45)]


def test_accessibility_control_change_after_approval_cancels(tmp_path, monkeypatch):
    ctx, _state, fake = _screen_context(tmp_path)
    element = screen_tools.a11y.Element("button", "Open", False, False, (25, 35, 40, 20))
    current = [element]
    monkeypatch.setattr(screen_tools.a11y, "controls", lambda _window: current)
    assert screen_tools.screen_look(ctx, {"window": "id:41"}).ok
    args = {"window": "id:41", "control": 1, "why": "Open"}
    screen_tools.prepare_approval(ctx, "screen_click", args)
    screen_tools.authorize_action(ctx)
    current[:] = [screen_tools.a11y.Element("button", "Close", False, False, (25, 35, 40, 20))]

    result = screen_tools.screen_click(ctx, args)
    assert not result.ok
    assert fake.clicks == []


def test_missing_accessibility_controls_prevent_clicking(tmp_path, monkeypatch):
    ctx, _state, fake = _screen_context(tmp_path)
    monkeypatch.setattr(screen_tools.a11y, "controls", lambda _window: [])
    look = screen_tools.screen_look(ctx, {"window": "id:41"})
    assert look.ok
    assert "does not describe its controls" in look.output
    assert "--force-renderer-accessibility" in look.output

    with pytest.raises(ValueError, match="does not describe its controls"):
        screen_tools.prepare_approval(
            ctx, "screen_click", {"window": "id:41", "control": 1, "why": "Open"}
        )
    assert fake.clicks == []


def test_duplicate_controls_require_whole_window_and_name_the_duplicate_count(tmp_path, monkeypatch):
    ctx, state, _fake = _screen_context(tmp_path)
    controls = [
        screen_tools.a11y.Element("button", "Save", False, False, (25, 35, 40, 20)),
        screen_tools.a11y.Element("button", "Save", False, False, (80, 35, 40, 20)),
    ]
    monkeypatch.setattr(screen_tools.a11y, "controls", lambda _window: controls)
    assert screen_tools.screen_look(ctx, {"window": "id:41"}).ok

    preview = screen_tools.prepare_approval(
        ctx, "screen_click", {"window": "id:41", "control": 1, "why": "Save"}
    )

    assert preview["whole_window"] is True
    assert "2 controls have this role and name" in preview["target"]
    with Image.open(preview["picture_path"]) as image:
        assert image.size == (100, 80)


def test_control_bounds_may_shift_by_two_pixels_but_not_more(tmp_path, monkeypatch):
    ctx, _state, fake = _screen_context(tmp_path)
    current = [screen_tools.a11y.Element("button", "Open", False, False, (25, 35, 40, 20))]
    monkeypatch.setattr(screen_tools.a11y, "controls", lambda _window: current)
    assert screen_tools.screen_look(ctx, {"window": "id:41"}).ok
    current[:] = [screen_tools.a11y.Element("button", "Open", False, False, (27, 35, 40, 20))]
    args = {"window": "id:41", "control": 1, "why": "Open"}
    screen_tools.prepare_approval(ctx, "screen_click", args)
    screen_tools.authorize_action(ctx)
    current[:] = [screen_tools.a11y.Element("button", "Open", False, False, (29, 35, 40, 20))]

    result = screen_tools.screen_click(ctx, args)

    assert result.ok
    assert fake.clicks == [(49, 45)]


def test_unsettled_or_failed_focus_cancels_approved_screen_action(tmp_path, monkeypatch):
    ctx, _state, fake = _screen_context(tmp_path)
    monkeypatch.setattr(
        screen_tools.a11y,
        "controls",
        lambda _window: [
            screen_tools.a11y.Element("button", "Open", False, False, (25, 35, 40, 20))
        ],
    )
    assert screen_tools.screen_look(ctx, {"window": "id:41"}).ok
    args = {"window": "id:41", "control": 1, "why": "Open"}
    screen_tools.prepare_approval(ctx, "screen_click", args)
    screen_tools.authorize_action(ctx)
    fake.focus_fails = True

    result = screen_tools.screen_click(ctx, args)
    assert not result.ok and "focus" in result.error.lower()
    assert fake.clicks == []


def test_click_and_key_always_need_approval_and_key_preview_marks_enter(tmp_path, monkeypatch):
    ctx, state, _fake = _screen_context(tmp_path)
    assert screen_tools.screen_look(ctx, {"window": "id:41"}).ok
    monkeypatch.setattr(
        screen_tools.a11y,
        "focused",
        lambda _window: screen_tools.a11y.Element(
            "text", "Compose", True, False, (30, 40, 50, 20)
        ),
    )
    assert screen_tools.requires_approval(
        ctx, "screen_click", {"window": "id:41", "control": 1, "why": "Open"}
    )
    assert screen_tools.requires_approval(
        ctx, "screen_key", {"window": "id:41", "combo": "ctrl+Enter", "why": "Submit"}
    )
    assert not screen_tools.requires_approval(ctx, "screen_focus", {"window": "id:41"})
    assert not screen_tools.requires_approval(
        ctx, "screen_scroll", {"window": "id:41", "dx": 0, "dy": 1}
    )

    state.text_so_far.append('"draft text"')
    preview = screen_tools.prepare_approval(
        ctx, "screen_key", {"window": "id:41", "combo": "ctrl+Enter", "why": "Submit"}
    )
    assert preview["whole_window"] is True
    assert preview["text_so_far"] == '["\\"draft text\\""]'
    assert screen_tools.owner_picture(state, preview["picture_path"]).startswith(
        "data:image/png;base64,"
    )


def test_approval_preview_quotes_text_and_owner_picture_rejects_other_files(tmp_path, monkeypatch):
    ctx, state, _fake = _screen_context(tmp_path)
    assert screen_tools.screen_look(ctx, {"window": "id:41"}).ok
    monkeypatch.setattr(
        screen_tools.a11y,
        "focused",
        lambda _window: screen_tools.a11y.Element(
            "text", "Message", True, False, (30, 40, 50, 20)
        ),
    )
    args = {"window": "id:41", "text": "hello\u202e world\n", "why": "Owner asked"}
    preview = screen_tools.prepare_approval(ctx, "screen_type", args)

    assert preview["screen_text"] == '"hello world"'
    assert not screen_tools.owner_picture(state, str(tmp_path / "outside.png"))
    assert not screen_tools.owner_picture(state, str(tmp_path / "private" / "look.png"))


def test_plain_type_is_free_only_for_clear_text_field(tmp_path, monkeypatch):
    ctx, _state, fake = _screen_context(tmp_path)
    field = screen_tools.a11y.Element("text", "Search", True, False, (20, 40, 80, 20))
    monkeypatch.setattr(screen_tools.a11y, "focused", lambda _window: field)
    args = {"window": "id:41", "text": "plain words"}
    assert screen_tools.requires_approval(ctx, "screen_type", args) is False
    result = screen_tools.screen_type(ctx, args)
    assert result.ok
    assert fake.typed == ["plain words"]
    assert screen_tools.requires_approval(ctx, "screen_type", {**args, "text": "line\nbreak"})
    assert not screen_tools.screen_type(ctx, {**args, "text": "line\nbreak"}).ok
    monkeypatch.setattr(
        screen_tools.a11y,
        "focused",
        lambda _window: screen_tools.a11y.Element("password text", "Secret", False, True, None),
    )
    assert screen_tools.requires_approval(ctx, "screen_type", args)
    assert not screen_tools.screen_type(ctx, args).ok
    assert fake.typed == ["plain words"]


def test_changed_target_after_owner_approval_cancels_without_click(tmp_path, monkeypatch):
    ctx, _state, fake = _screen_context(tmp_path)
    monkeypatch.setattr(
        screen_tools.a11y,
        "controls",
        lambda *_args: [
            screen_tools.a11y.Element("button", "Continue", False, False, (25, 35, 40, 20))
        ],
    )
    assert screen_tools.screen_look(ctx, {"window": "id:41"}).ok
    args = {"window": "id:41", "control": 1, "why": "Continue"}
    screen_tools.prepare_approval(ctx, "screen_click", args)
    screen_tools.authorize_action(ctx)
    fake.image_color = (120, 10, 10)

    result = screen_tools.screen_click(ctx, args)
    assert not result.ok and "target changed" in result.error
    assert fake.clicks == []


def test_screen_tools_fail_plainly_when_grant_or_run_budget_is_lost(tmp_path):
    ctx, state, fake = _screen_context(tmp_path)
    state.actions = screen_tools.MAX_ACTIONS
    result = screen_tools.screen_look(ctx, {"window": "id:41"})
    assert not result.ok and "action limit" in result.error
    state.actions = 0
    state.started -= screen_tools.MAX_RUN_SECONDS + 1
    result = screen_tools.screen_look(ctx, {"window": "id:41"})
    assert not result.ok and "time limit" in result.error
    state.started = __import__("time").monotonic()
    (tmp_path / "fake-grants.json").write_text("{}", encoding="utf-8")
    result = screen_tools.screen_look(ctx, {"window": "id:41"})
    assert not result.ok and "grant" in result.error
    assert fake.capture_calls == 0


def test_registry_offers_screen_tools_only_when_run_gate_is_open(tmp_path):
    del tmp_path
    from faraday_ops.workbench.tools import ToolRegistry

    tools = ToolRegistry()
    absent = {
        item["function"]["name"]
        for item in tools.tool_definitions(private=True, screen_available=False)
    }
    offered = {
        item["function"]["name"]
        for item in tools.tool_definitions(private=True, screen_available=True)
    }
    assert not any(name.startswith("screen_") for name in absent)
    assert {"screen_look", "screen_focus", "screen_scroll", "screen_type", "screen_click", "screen_key"} <= offered
    assert not any(
        item["function"]["name"].startswith("screen_")
        for item in tools.tool_definitions(private=False, screen_available=True)
    )


def test_screen_pictures_are_not_serialized_and_cleanup_removes_private_files(tmp_path):
    ctx, state, _fake = _screen_context(tmp_path)
    result = screen_tools.screen_look(ctx, {"window": "id:41"})

    assert result.ok
    assert result.image is not None
    assert "image" not in result.as_dict()
    capture_dir = state.capture_dir
    assert capture_dir is not None and capture_dir.is_dir()
    screen_tools.cleanup(state)
    assert not capture_dir.exists()


def _approval_runtime():
    runtime = object.__new__(AgentRuntime)
    control = SimpleNamespace(
        screen_approval_paths={},
        approval_decision=None,
        approval_event=threading.Event(),
    )
    row = {"kind": "screen", "target": "allowed window", "status": "pending"}
    runtime._pending = lambda *_args: (row, control)
    statuses = []
    runtime._set_approval = lambda _approval, status: statuses.append(status)
    runtime._set_status = lambda *_args: None
    runtime.bus = SimpleNamespace(publish=lambda *_args: None)
    return runtime, row, control, statuses


def test_non_owner_approval_routes_cannot_answer_screen_actions(tmp_path):
    del tmp_path
    runtime, _row, _control, statuses = _approval_runtime()
    for decision, remember in ((True, False), (False, False), ("skip", False)):
        try:
            runtime.approve("run-a", "ap-a", decision, remember=remember)
        except WorkbenchError as error:
            assert error.code == "owner_press_required"
        else:
            raise AssertionError("an automated path answered a screen approval")
    assert statuses == []


def test_remember_alone_cannot_authorize_screen_approval(tmp_path):
    del tmp_path
    runtime, _row, _control, statuses = _approval_runtime()
    try:
        runtime.approve("run-a", "ap-a", True, remember=True)
    except WorkbenchError as error:
        assert error.code == "owner_press_required"
    else:
        raise AssertionError("remember=True was mistaken for a screen owner press")
    assert statuses == []


def test_owner_route_approves_only_one_screen_action_without_saved_consent(tmp_path):
    del tmp_path
    runtime, _row, control, statuses = _approval_runtime()
    service = object.__new__(WorkbenchService)
    service.runtime = runtime
    response = WorkbenchService.approve(service, "run-a", "ap-a", True)

    assert response["approved"] is True
    assert statuses == ["approved"]
    assert control.approval_decision is True
    assert control.approval_event.is_set()





def test_screen_tools_refuse_subagent_context_even_with_attached_state(tmp_path):
    ctx, _state, _fake = _screen_context(tmp_path)
    ctx.subagent = True
    assert not screen_tools.screen_look(ctx, {"window": "id:41"}).ok


def test_unknown_focused_element_redacts_typed_text_from_tool_events(tmp_path, monkeypatch):
    del tmp_path
    runtime = object.__new__(AgentRuntime)
    events = []
    runtime.bus = SimpleNamespace(publish=lambda *_args: events.append(_args))
    monkeypatch.setattr(screen_tools.a11y, "focused", lambda _window: None)
    control = SimpleNamespace(activity=[], run_id="run-a", screen_state=None)
    runtime._publish_tool(
        control,
        "screen_type",
        {"window": "id:41", "text": "secret words"},
        screen_tools._result(True),
        None,
    )

    arguments = events[-1][2]["arguments"]
    assert "secret words" not in str(arguments)
    assert arguments["text"] == {"redacted": "unknown target", "length": 12}


def test_password_like_target_is_marked_and_typed_text_is_redacted(tmp_path, monkeypatch):
    _ctx, state, _fake = _screen_context(tmp_path)
    runtime = object.__new__(AgentRuntime)
    events = []
    runtime.bus = SimpleNamespace(publish=lambda *_args: events.append(_args))
    control = SimpleNamespace(
        activity=[],
        run_id="run-a",
        screen_state=state,
    )
    monkeypatch.setattr(
        screen_tools.a11y,
        "focused",
        lambda _window: screen_tools.a11y.Element(
            "password text", "Account password", False, True, (30, 40, 50, 20)
        ),
    )
    runtime._publish_tool(
        control,
        "screen_type",
        {"window": "id:41", "text": "secret words"},
        screen_tools._result(True),
        None,
    )

    data = events[-1][2]
    assert data["target_type"] == "password-like target"
    assert data["arguments"]["text"] == {
        "redacted": "password-like target",
        "length": 12,
    }


def test_denied_screen_approval_clears_state_and_preview_immediately(tmp_path):
    runtime, _row, control, _statuses = _approval_runtime()
    state = screen_tools.ScreenState("run-a")
    preview_path = tmp_path / "approval.png"
    preview_path.write_bytes(b"preview")
    state.pending = {"preview_path": preview_path}
    state.approved = True
    control.screen_state = state
    control.screen_approval_paths["ap-a"] = str(preview_path)

    runtime.approve("run-a", "ap-a", False, owner_press=True)

    assert state.pending is None
    assert state.approved is False
    assert not preview_path.exists()
    assert "ap-a" not in control.screen_approval_paths


def test_cancelled_screen_approval_clears_state_and_preview_immediately(tmp_path):
    runtime = object.__new__(AgentRuntime)
    state = screen_tools.ScreenState("run-a")
    preview_path = tmp_path / "approval.png"
    preview_path.write_bytes(b"preview")
    state.pending = {"preview_path": preview_path}
    state.approved = True
    control = SimpleNamespace(
        cancel=threading.Event(),
        approval_id="ap-a",
        approval_decision=None,
        approval_event=threading.Event(),
        screen_approval_paths={"ap-a": str(preview_path)},
        screen_state=state,
        thread=None,
    )
    runtime._lock = threading.Lock()
    runtime._controls = {"run-a": control}
    runtime._set_approval = lambda *_args: None
    runtime.store = SimpleNamespace(run=lambda _run_id: {"status": "cancelled"})

    runtime.cancel("run-a")

    assert state.pending is None
    assert state.approved is False
    assert not preview_path.exists()


def test_expired_screen_approval_clears_state_and_preview_immediately(tmp_path, monkeypatch):
    runtime = object.__new__(AgentRuntime)
    state = screen_tools.ScreenState("run-a")
    preview_path = tmp_path / "approval.png"
    preview_path.write_bytes(b"preview")
    state.pending = {"preview_path": preview_path}
    state.approved = True
    control = SimpleNamespace(
        run_id="run-a",
        screen_approval_paths={},
        screen_state=state,
        sandbox_note="",
        approval_id="",
        approval_decision=None,
        approval_event=threading.Event(),
        runtime_s=1000,
        started=0,
        budget_blocked="",
        cancel=threading.Event(),
        budget_wait=False,
    )
    runtime.approval_timeout_s = 1
    runtime.runtime_s = 1000
    runtime._lock = threading.Lock()
    runtime.store = SimpleNamespace(
        transaction=lambda: contextlib.nullcontext(SimpleNamespace(execute=lambda *_args: None))
    )
    runtime._set_status = lambda *_args: None
    runtime._set_approval = lambda *_args: None
    runtime._finish = lambda *_args: None
    runtime.bus = SimpleNamespace(publish=lambda *_args: None)
    monkeypatch.setattr(AgentRuntime, "_mood", staticmethod(lambda *_args: None))
    # The clock is shared with any runtime thread an earlier test left running, so it must
    # never run out: first reading 0.0, every later one 2.0 (past the 1 s expiry).
    readings = [0.0]
    monkeypatch.setattr(
        "faraday_ops.workbench.runtime.time.monotonic",
        lambda: readings.pop() if readings else 2.0,
    )
    runtime._clear_screen_approval = AgentRuntime._clear_screen_approval

    outcome = runtime._request_approval(
        control,
        "screen_click",
        {"window": "id:41", "control": 1, "why": "Open"},
        ToolPreview("screen", "Window", "Open"),
        kind="screen",
        screen_preview={"picture_path": str(preview_path)},
    )

    assert outcome == "expired"
    assert state.pending is None
    assert state.approved is False
    assert not preview_path.exists()


def test_all_screen_tools_are_excluded_from_read_only_subagents(tmp_path):
    del tmp_path
    from faraday_ops.workbench.agentdefs import NOT_FOR_SUBAGENTS

    assert {
        "screen_look", "screen_focus", "screen_scroll",
        "screen_type", "screen_click", "screen_key",
    } <= NOT_FOR_SUBAGENTS


def test_screen_click_schema_accepts_control_numbers_not_model_pixels(tmp_path):
    del tmp_path
    from faraday_ops.workbench.tools import ToolRegistry

    schema = ToolRegistry().spec("screen_click").schema
    assert set(schema["properties"]) == {"window", "control", "why"}
    assert schema["required"] == ["window", "control", "why"]


def test_driver_never_answers_a_screen_approval(tmp_path):
    del tmp_path

    class FakeRuntime:
        answered = False
        status = "running"

        def inspect(self, _run_id):
            return {
                "run": {"status": self.status, "workspace": ""},
                "approvals": [{"id": "ap-a", "kind": "screen", "tool": "screen_click", "status": "pending"}],
            }

        def approve(self, *_args, **_kwargs):
            self.answered = True

        def cancel(self, _run_id, reason=""):
            self.status = "cancelled"

    fake = FakeRuntime()
    result = drive(fake, "run-a", timeout_s=0.01)
    assert fake.answered is False
    assert result["run"]["status"] == "cancelled"


def _approved_click(tmp_path, monkeypatch):
    ctx, state, fake = _screen_context(tmp_path)
    monkeypatch.setattr(screen_tools, "PICTURE_SECONDS", 0.6)
    monkeypatch.setattr(
        screen_tools.a11y,
        "controls",
        lambda *_args: [screen_tools.a11y.Element("button", "Send", False, False, (25, 35, 40, 20))],
    )
    assert screen_tools.screen_look(ctx, {"window": "id:41"}).ok
    args = {"window": "id:41", "control": 1, "why": "Send it"}
    screen_tools.prepare_approval(ctx, "screen_click", args)
    screen_tools.authorize_action(ctx)
    return ctx, state, fake, args


def test_a_blinking_cursor_does_not_cancel(tmp_path, monkeypatch):
    ctx, _state, fake, args = _approved_click(tmp_path, monkeypatch)
    calm, take, shown = fake.image_color, fake.screenshot, []

    def blink(cfg, *, path):
        shown.append(1)
        fake.image_color = (1, 2, 3) if len(shown) == 1 else calm
        return take(cfg, path=path)

    fake.screenshot = blink
    assert screen_tools.screen_click(ctx, args).ok
    assert fake.clicks == [(45, 45)] and len(shown) == 2


def test_a_lasting_change_still_cancels(tmp_path, monkeypatch):
    ctx, state, fake, args = _approved_click(tmp_path, monkeypatch)
    fake.image_color = (1, 2, 3)
    assert not screen_tools.screen_click(ctx, args).ok
    assert fake.clicks == [] and state.pending is None


def test_a_window_without_the_focus_is_not_looked_at(tmp_path):
    ctx, state, fake = _screen_context(tmp_path)
    fake.focused = {"id": 99, "title": "Other", "class": "x", "x": 0, "y": 0, "w": 5, "h": 5}
    assert not screen_tools.screen_look(ctx, {"window": "id:41"}).ok
    assert state.looks == {} and fake.capture_calls == 0
