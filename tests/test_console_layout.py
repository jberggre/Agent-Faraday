"""Task 9 layout: minimal at 120x40, one column at 80x24."""

from __future__ import annotations

import asyncio
import time

import pytest
from rich.text import Text

from faraday_ops import repl
from faraday_ops.face_field import FaceField
from faraday_ops.tui.app import FaradayConsole, InspectorOverlay, NavOverlay
from faraday_ops.tui.views.editor import EditorView
from faraday_ops.tui.widgets.command_palette import CommandPalette
from faraday_ops.tui.widgets.header import ConsoleHeader
from faraday_ops.tui.widgets.status import status_text, system_text
from faraday_ops.tui.widgets.wallpaper import (
    MODES,
    PANEL_MID,
    PANEL_WIDE,
    WallpaperPanel,
    WallpaperScene,
)

CFG = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}}


class _FakeClient:
    """A tiny control stand-in so layout tests never touch the live socket."""

    def __init__(self, wallpaper: str = "off") -> None:
        self.stored = wallpaper
        self.posts: list[tuple[str, dict]] = []

    def get(self, path):
        if path.endswith("/preferences"):
            return {
                "ok": True,
                "preferences": {
                    "wallpaper": self.stored,
                    "sidebar": ["home", "runs", "agents"],
                },
            }
        return {"ok": True, "rows": [], "recent_runs": []}

    def post(self, path, body):
        self.posts.append((path, dict(body)))
        return {"ok": True, "path": path}


def _app(*, client=None, **kwargs):
    return FaradayConsole(repl.ReplState(cfg=CFG), client=client or _FakeClient(), **kwargs)


def test_default_shell_has_no_permanent_rail_or_inspector_and_a_composer():
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert app.size.width == 120
            assert app.query_one("#composer").display is True
            assert not app.query("#rail")
            assert not app.query("#nav-list")
            assert not app.query("#inspector-body")
            assert app.query_one("#view-chat").display is True
            assert app.query_one("#view-runs").display is False
            # Off by default: no art column, no timer, no extra widget.
            assert app.wallpaper_mode == "off"
            assert app.query_one("#art-panel", WallpaperPanel).display is False
            assert app._wallpaper_timer is None

    asyncio.run(exercise())


def test_narrow_layout_is_one_column_and_does_not_overflow():
    app = _app()

    async def exercise():
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            assert app.size.width == 80
            assert app.query_one("#composer").display is True
            assert app.query_one("#transcript").size.width <= 80
            assert app.query_one("#status").size.width <= 80
            assert app.query_one("#status").size.height == 1
            assert app.query_one("#empty-state").size.width <= 80

    asyncio.run(exercise())


def test_empty_transcript_is_an_invitation_and_the_status_line_stays_quiet():
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert app.query_one("#empty-state").display is True
            assert app.query_one("#transcript").display is False

            payload = {
                "host": {"vram_used_mb": 1024, "vram_total_mb": 16384, "temp_c": 32},
                "route": "builder",
                "daemons": [{"state": "running"}],
            }
            ambient = status_text(payload)
            assert "builder" not in ambient.plain
            assert "daemons" not in ambient.plain
            assert "no route" not in ambient.plain
            system = system_text(payload)
            assert "builder" in system.plain
            assert "daemons  1/1" in system.plain

            app._write(Text("hello"))
            assert app.query_one("#empty-state").display is False
            assert app.query_one("#transcript").display is True

    asyncio.run(exercise())


def test_header_keeps_only_a_short_session_suffix():
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            header = app.query_one(ConsoleHeader)
            header.update_context(session="fs-abcdef123456")
            rendered = str(header.render())
            assert "fs-abcdef123456" not in rendered
            assert "123456" in rendered

    asyncio.run(exercise())


def test_navigation_and_inspector_are_overlays_that_toggle_and_escape_home():
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.press("ctrl+b")
            await pilot.pause()
            assert isinstance(app.screen, NavOverlay)
            await pilot.press("ctrl+b")
            await pilot.pause()
            assert not isinstance(app.screen, NavOverlay)

            await pilot.press("ctrl+r")
            await pilot.pause()
            assert isinstance(app.screen, InspectorOverlay)
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, InspectorOverlay)

            await pilot.press("ctrl+e")
            await pilot.pause()
            assert isinstance(app.screen, EditorView)
            await pilot.press("escape")
            await pilot.pause()
            assert app.active_view == "chat"
            assert not isinstance(app.screen, EditorView)

            await pilot.press("ctrl+k")
            await pilot.pause()
            assert isinstance(app.screen, CommandPalette)
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, CommandPalette)

    asyncio.run(exercise())


def test_the_art_column_paints_coloured_ascii():
    scene = WallpaperScene("nebula")
    scene.resize(34, 37)
    assert isinstance(scene.field, FaceField)
    assert (scene.field.cols, scene.field.rows) == (34, 37)
    scene.advance()
    segments = [
        segment for y in range(37) for segment in scene.strip(y, 34) if segment.style
    ]
    assert segments, "the art column must paint colour"
    text = "".join(segment.text for segment in segments)
    assert all(ord(character) < 128 for character in text)
    assert len(set(text)) > 8, "a nebula is a field of glyphs, not a flat block"


def test_the_scene_draws_the_face_field_persona_for_each_mode():
    scene = WallpaperScene("nebula")
    scene.resize(36, 40)
    field = scene.field
    assert field.atlas_safe is False
    assert field.persona == "nebula"
    for mode in ("buddy", "vesper", "nebula", "off", "nebula"):
        assert scene.set_mode(mode) == mode
        if mode == "off":
            assert not scene.active
            assert scene.strip(0, 36).text.strip() == ""
        else:
            assert scene.field.persona == mode
            assert scene.active


def test_the_scene_maps_console_moods_onto_the_eye_moods():
    scene = WallpaperScene("nebula")
    scene.resize(36, 40)
    field = scene.field
    for console, eye in (
        ("idle", "idle"),
        ("listening", "listening"),
        ("thinking", "thinking"),
        ("coding", "working"),
        ("verifying_code", "working"),
        ("print_complete", "pleased"),
        ("speaking", "speaking"),
        ("thermal_alert", "alert"),
        ("sleeping", "sleeping"),
        ("smouldering", "idle"),
    ):
        scene.set_mood(console)
        assert scene.mood == console
        assert field.mood == eye
    scene.set_mood("sleeping")
    assert field.phase == "sleeping"


def test_the_tui_lists_vesper_as_a_backdrop_mode():
    import inspect

    from faraday_ops.tui.views.settings import SettingsView
    from faraday_ops.tui.widgets.command_palette import DEFAULT_COMMANDS

    hints = [command.hint for command in DEFAULT_COMMANDS if command.key == "wallpaper"]
    assert hints and "vesper" in hints[0]
    assert "off, nebula, buddy, vesper" in inspect.getsource(SettingsView.refresh_data)


def test_resize_rebuilds_the_field_at_the_new_panel_size():
    scene = WallpaperScene("buddy")
    scene.resize(36, 40)
    first = scene.field
    scene.resize(30, 30)
    second = scene.field
    assert second is not first
    assert scene.size == (30, 30)
    assert (second.cols, second.rows) == (30, 30)
    scene.resize(30, 30)
    assert scene.field is second


@pytest.mark.parametrize("persona", ("nebula", "buddy", "vesper"))
def test_advance_and_a_full_strip_set_stay_under_20_ms(persona):
    scene = WallpaperScene(persona)
    scene.resize(36, 40)
    costs = []
    for _ in range(50):
        started = time.perf_counter()
        scene.advance()
        for y in range(40):
            scene.strip(y, 36)
        costs.append(time.perf_counter() - started)
    mean_ms = 1000.0 * sum(costs) / len(costs)
    assert mean_ms < 20.0, (persona, round(mean_ms, 2))


def test_the_art_column_cycles_off_nebula_buddy_vesper():
    assert MODES == ("off", "nebula", "buddy", "vesper")
    for size in ((120, 40), (160, 40)):
        app = _app()

        async def exercise(instance=app, terminal=size):
            async with instance.run_test(size=terminal) as pilot:
                await pilot.pause()
                panel = instance.query_one("#art-panel", WallpaperPanel)
                assert panel.mode == "off"
                assert panel.display is False

                await pilot.press("ctrl+n")
                await pilot.pause()
                await pilot.pause(0.2)
                assert panel.mode == "nebula"
                assert panel.display is True
                assert instance._wallpaper_timer is not None
                assert panel.scene.size == (panel.size.width, panel.size.height)
                painted = "".join(
                    panel.render_line(y).text for y in range(panel.size.height)
                )
                assert painted.strip()

                await pilot.press("ctrl+n")
                await pilot.pause()
                assert panel.mode == "buddy"
                assert panel.scene.field.persona == "buddy"
                assert instance._wallpaper_timer is not None

                await pilot.press("ctrl+n")
                await pilot.pause()
                assert panel.mode == "vesper"
                assert panel.scene.field.persona == "vesper"
                assert panel.display is True
                assert instance._wallpaper_timer is not None

                await pilot.press("ctrl+n")
                await pilot.pause()
                assert panel.mode == "off"
                assert panel.display is False
                assert instance._wallpaper_timer is None

        asyncio.run(exercise())


def test_the_column_gives_up_width_before_the_conversation_does():
    wide = _app(wallpaper="nebula")

    async def wide_exercise():
        async with wide.run_test(size=(160, 40)) as pilot:
            await pilot.pause()
            panel = wide.query_one("#art-panel", WallpaperPanel)
            assert panel.display is True
            assert panel.outer_size.width == PANEL_WIDE
            assert wide.query_one("#composer").size.width <= 160 - PANEL_WIDE

    asyncio.run(wide_exercise())

    narrow = _app(wallpaper="nebula")

    async def narrow_exercise():
        async with narrow.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            panel = narrow.query_one("#art-panel", WallpaperPanel)
            # A small terminal keeps every column for the conversation, but the
            # mode is still remembered.
            assert panel.display is False
            assert panel.scene.active is True
            assert narrow.query_one("#composer").display is True

    asyncio.run(narrow_exercise())


def test_a_mid_width_terminal_gets_the_narrower_column():
    app = _app(wallpaper="nebula")

    async def exercise():
        async with app.run_test(size=(125, 40)) as pilot:
            await pilot.pause()
            panel = app.query_one("#art-panel", WallpaperPanel)
            assert panel.outer_size.width == PANEL_MID

    asyncio.run(exercise())


def test_the_art_column_tracks_the_terminal_size():
    app = _app(wallpaper="nebula")

    async def exercise():
        async with app.run_test(size=(160, 40)) as pilot:
            await pilot.pause()
            panel = app.query_one("#art-panel", WallpaperPanel)
            timer = app._wallpaper_timer
            assert panel.outer_size.width == PANEL_WIDE
            assert panel.scene.size == (panel.size.width, panel.size.height)
            await pilot.resize_terminal(125, 30)
            await pilot.pause()
            assert panel.outer_size.width == PANEL_MID
            assert panel.scene.size == (panel.size.width, panel.size.height)
            assert app._wallpaper_timer is timer

    asyncio.run(exercise())


def test_the_backdrop_choice_is_saved_through_the_workbench():
    client = _FakeClient()
    app = _app(client=client)

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.press("ctrl+n")
            await pilot.pause()
            assert client.posts[-1] == (
                "/v1/workbench/preferences",
                {"wallpaper": "nebula"},
            )

    asyncio.run(exercise())


def test_a_stored_preference_applies_unless_the_command_line_pins_one():
    stored = _app(client=_FakeClient(wallpaper="buddy"))
    pinned = _app(client=_FakeClient(wallpaper="buddy"), backdrop="off")

    async def exercise():
        async with stored.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert stored.wallpaper_mode == "buddy"
            assert stored.query_one("#art-panel", WallpaperPanel).display is True
        async with pinned.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert pinned.wallpaper_mode == "off"
            assert pinned.query_one("#art-panel", WallpaperPanel).display is False

    asyncio.run(exercise())


def test_transparent_mode_paints_no_background_at_all():
    """Textual paints `transparent` as its own grey and a terminal paints any cell
    with a background opaque, so see-through means the terminal's default."""
    app = _app(transparent=True)

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert app.screen.has_class("transparent") is True
            assert app.screen.has_class("see-through") is True
            assert app.ansi_color is True
            # The composer keeps its own box so the caret is findable.
            assert app.query_one("#composer").styles.background.a == 1.0

    asyncio.run(exercise())


def test_reduced_motion_holds_one_frame_and_starts_no_timer():
    app = _app(wallpaper="nebula", reduced_motion=True)

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            panel = app.query_one("#art-panel", WallpaperPanel)
            assert panel.mode == "nebula"
            assert panel.display is True
            assert app._wallpaper_timer is None
            before = panel.frames
            field = panel.scene.field
            clock = field.t
            panel.advance()
            await pilot.pause(0.2)
            assert panel.frames == before
            assert panel.scene.field.t == clock

    asyncio.run(exercise())


def test_an_underlay_eye_makes_the_console_see_through_on_its_own(monkeypatch):
    """The underlay is a window beneath the terminal. An opaque console hides it,
    so choosing the underlay backend must lift the console's own paint (measured
    2026-11-26: status said "underlay" and the screen was solid ink)."""
    from faraday_ops.eye import launch as eye_launch

    def check(backend):
        monkeypatch.setattr(eye_launch, "start", lambda cfg: eye_launch.EyeHandle(backend, "", ""))
        app = _app()

        async def exercise():
            async with app.run_test(size=(120, 40)) as pilot:
                await pilot.pause()
                return app.screen.has_class("transparent")

        return asyncio.run(exercise())

    assert check("underlay") is True
    assert check("cells") is False
    assert check("off") is False


def test_apply_preferences_enables_reduced_motion_and_clear_removes_tool_cards():
    from faraday_ops.tui.views.chat import ChatView

    app = _app(wallpaper="nebula")

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app._apply_preferences({"wallpaper": "nebula", "reduced_motion": True})
            await pilot.pause()
            panel = app.query_one("#art-panel", WallpaperPanel)
            assert app._reduced_motion is True
            assert panel.scene.reduced_motion is True
            assert app._wallpaper_timer is None

            chat = app.query_one(ChatView)
            chat.add_tool_card("fs_read", target="README.md")
            await pilot.pause()
            assert len(chat.tool_cards()) == 1
            chat.clear()
            await pilot.pause()
            assert len(chat.tool_cards()) == 0

    asyncio.run(exercise())


def test_run_approval_queues_while_modal_open_and_opens_after_dismiss():
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app.action_open_palette()
            await pilot.pause()
            assert app._modal_kind == "palette"
            app._active_run_id = "run-1"
            app._show_run_approval("run-1", {"approval_id": "ap-1", "tool": "fs_write", "target": "x.txt"})
            assert len(app._pending_run_approvals) == 1
            app.action_open_palette()
            await pilot.pause()
            assert app._modal_kind == "approval"
            assert app._pending_run_approvals == []

    asyncio.run(exercise())


def test_a_queued_approval_from_a_finished_run_is_dropped_not_shown() -> None:
    from faraday_ops.tui.app import FaradayConsole

    console = object.__new__(FaradayConsole)
    shown: list[str] = []
    console._modal_kind = None
    console._active_run_id = "run-now"
    console._pending_run_approvals = [("run-old", {"approval_id": "a1"}), ("run-now", {"approval_id": "a2"})]
    console._show_run_approval = lambda run_id, data: shown.append(data["approval_id"])  # type: ignore[method-assign]
    console._drain_pending_run_approvals()
    assert shown == ["a2"] and console._pending_run_approvals == []


def test_editor_restores_previous_view_and_dead_underlay_clears_see_through(monkeypatch):
    from faraday_ops.eye import launch as eye_launch

    class DeadProc:
        def poll(self):
            return 1

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 1

    monkeypatch.setattr(eye_launch, "start", lambda cfg: eye_launch.EyeHandle("underlay", "", "", proc=DeadProc()))
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app._set_view("runs", refresh=False)
            app.action_toggle_editor()
            await pilot.pause()
            assert app.screen.__class__.__name__ == "EditorView"
            sidebar = app.screen.query_one("#editor-sidebar")
            assert sidebar.size.width <= 32
            app.action_toggle_editor()
            await pilot.pause()
            assert app.active_view == "runs"
            app._apply_status({})
            await pilot.pause()
            assert app._underlay_live() is False
            assert app.screen.has_class("see-through") is False

    asyncio.run(exercise())
