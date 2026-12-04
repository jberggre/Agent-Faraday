"""The console keeps a solid black backdrop and header emblem instead of an eye underlay or side column.

Replaces the earlier eye-underlay / Ctrl+N backdrop-cycle assertions: full-screen TUI
art backdrops are retired, so legacy backdrop commands and stored web wallpaper
preferences must stay harmless and never launch the underlay or mutate web preferences.
"""

from __future__ import annotations

import asyncio

from faraday_ops import repl
from faraday_ops.eye import launch as eye_launch
from faraday_ops.tui import app as app_mod
from faraday_ops.tui.app import FaradayConsole
from faraday_ops.tui.widgets.emblem import EmblemWidget

CFG = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}, "eye": {"enabled": True}}


def _app(monkeypatch):
    sent: list[str] = []
    started: list[dict] = []

    def publish(mood=None, *, persona=None, **kw):
        if persona:
            sent.append(persona)
        return True

    monkeypatch.setattr(app_mod.nebula_state, "publish", publish)
    monkeypatch.setattr(eye_launch, "start", lambda cfg: started.append(cfg) or eye_launch.EyeHandle())
    console = FaradayConsole(repl.ReplState(cfg=CFG))
    return console, sent, started


def test_console_never_starts_eye_underlay_or_mounts_art_column(monkeypatch):
    console, sent, started = _app(monkeypatch)

    async def go():
        async with console.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            assert not console.query("#art-panel")
            assert console.query_one("#emblem", EmblemWidget) is not None
            assert console.wallpaper_mode == "off"
            assert console.screen.has_class("see-through") is False
            assert console.screen.has_class("transparent") is False

    asyncio.run(go())
    assert started == []
    assert sent == []


def test_legacy_backdrop_slash_commands_stay_solid_black_and_never_publish_persona(monkeypatch):
    console, sent, _started = _app(monkeypatch)

    async def go():
        async with console.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            for line in ("/vesper", "/buddy", "/bare", "/nebula on", "/wallpaper vesper", "/wallpaper off"):
                console.query_one("#composer").value = line
                await pilot.press("enter")
                await pilot.pause()
                assert console.wallpaper_mode == "off"
                assert not console.query("#art-panel")
            assert "solid black" in console.query_one(app_mod.StatusLine).message.lower()

    asyncio.run(go())
    assert sent == []


def test_saved_web_wallpaper_preference_does_not_bring_back_backdrop_or_underlay(monkeypatch):
    console, sent, _started = _app(monkeypatch)

    async def go():
        async with console.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            console._apply_preferences({"wallpaper": "buddy"})
            await pilot.pause()
            assert console.wallpaper_mode == "off"
            assert not console.query("#art-panel")
            assert console.screen.has_class("see-through") is False

    asyncio.run(go())
    assert sent == []
