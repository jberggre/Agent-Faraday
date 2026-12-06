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
from faraday_ops.tui.widgets.emblem import EmblemWidget
from faraday_ops.tui.widgets.header import ConsoleHeader
from faraday_ops.tui.widgets.status import status_text, system_text
from faraday_ops.tui.widgets.wallpaper import (
    MODES,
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
            # No art column; the compact header emblem sits beside the header on solid black.
            assert app.wallpaper_mode == "off"
            assert not app.query("#art-panel")
            assert app.query_one("#emblem", EmblemWidget).region.height <= 5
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
    for mode in ("sparky", "vesper", "nebula", "off", "nebula"):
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
    assert hints and "Vesper" in hints[0]
    assert "Ctrl+N cycles eye, Sparky, Vesper" in inspect.getsource(SettingsView.refresh_data)


def test_resize_rebuilds_the_field_at_the_new_panel_size():
    scene = WallpaperScene("sparky")
    scene.resize(36, 40)
    first = scene.field
    scene.resize(30, 30)
    second = scene.field
    assert second is not first
    assert scene.size == (30, 30)
    assert (second.cols, second.rows) == (30, 30)
    scene.resize(30, 30)
    assert scene.field is second


@pytest.mark.parametrize("persona", ("nebula", "sparky", "vesper"))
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


def test_the_emblem_cycles_and_conversation_keeps_full_width():
    assert MODES == ("off", "nebula", "sparky", "vesper")
    for size in ((160, 40), (120, 40), (80, 24)):
        app = _app()

        async def exercise(instance=app, terminal=size):
            async with instance.run_test(size=terminal) as pilot:
                await pilot.pause()
                assert not instance.query("#art-panel")
                emblem = instance.query_one("#emblem", EmblemWidget)
                assert emblem.region.height <= 5
                assert emblem.current == "nebula"
                emblem.advance()
                assert emblem.current == "sparky"
                emblem.advance()
                assert emblem.current == "vesper"
                emblem.advance()
                assert emblem.current == "nebula"
                assert instance.query_one("#composer").display is True
                assert instance.query_one("#composer").outer_size.width >= terminal[0] - 2

        asyncio.run(exercise())


def test_stored_wallpaper_preference_and_flags_keep_solid_black_backdrop():
    client = _FakeClient(wallpaper="sparky")
    for kwargs in ({"client": client}, {"backdrop": "bare"}, {"transparent": True}):
        app = _app(**kwargs)

        async def exercise(instance=app):
            async with instance.run_test(size=(120, 40)) as pilot:
                await pilot.pause()
                assert instance.wallpaper_mode == "off"
                assert not instance.query("#art-panel")
                assert instance.screen.has_class("transparent") is False
                assert instance.screen.has_class("see-through") is False
                assert instance.screen.styles.background.hex.lower() == "#000000"

        asyncio.run(exercise())
    assert not [body for _path, body in client.posts if "wallpaper" in body]


def test_reduced_motion_still_cycles_on_request():
    app = _app(reduced_motion=True)

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            emblem = app.query_one("#emblem", EmblemWidget)
            assert emblem.timer_running is False
            assert emblem.current == "nebula"
            # advance still works under reduced motion (user action)
            emblem.advance()
            assert emblem.current == "sparky"

    asyncio.run(exercise())


def test_apply_preferences_enables_reduced_motion_and_clear_removes_tool_cards():
    from faraday_ops.tui.views.chat import ChatView

    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app._apply_preferences({"wallpaper": "nebula", "reduced_motion": True})
            await pilot.pause()
            emblem = app.query_one("#emblem", EmblemWidget)
            assert app._reduced_motion is True
            assert emblem.timer_running is False
            assert not app.query("#art-panel")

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


def test_chat_transcript_bare_helper_renders_clean_banner_when_called_directly():
    """Unit check on ChatView.set_bare() banner helper, without the retired console bare mode."""
    from faraday_ops.tui.views.chat import ChatView, TranscriptLog

    app = _app(reduced_motion=True)

    async def exercise():
        async with app.run_test(size=(100, 18)) as pilot:
            await pilot.pause()
            chat = app.query_one(ChatView)
            transcript = chat.query_one("#transcript", TranscriptLog)
            compact_strips = transcript._bare_strips(60)
            assert len(compact_strips) == 7
            assert "faraday" in compact_strips[0].text
            assert app.screen.styles.background.hex.lower() == "#000000"
            assert transcript.styles.background.hex.lower() == "#000000"

    asyncio.run(exercise())
