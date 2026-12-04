"""On Linux the backdrop control changes the eye's background, not the side column."""
from __future__ import annotations

import asyncio

from faraday_ops import repl
from faraday_ops.eye.launch import EyeHandle
from faraday_ops.tui import app as app_mod
from faraday_ops.tui.app import FaradayConsole

CFG = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}, "eye": {"enabled": False}}


def _app(monkeypatch, *, backend="underlay", accept=True):
    sent: list[str] = []

    def publish(mood=None, *, persona=None, **kw):
        if persona:
            sent.append(persona)
        return accept

    monkeypatch.setattr(app_mod.nebula_state, "publish", publish)
    console = FaradayConsole(repl.ReplState(cfg=CFG))
    return console, sent, backend


def _run(console, backend, body):
    async def go():
        async with console.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            console._eye = EyeHandle(backend)
            await body(pilot)

    asyncio.run(go())


def test_ctrl_n_cycles_the_background_persona_and_keeps_the_side_column_hidden(monkeypatch):
    console, sent, backend = _app(monkeypatch)

    async def body(pilot):
        for _ in range(5):
            await pilot.press("ctrl+n")
            await pilot.pause()
            assert console._panel().display is False
            assert console._panel().scene.mode == "off"
        assert sent == ["nebula", "buddy", "vesper", "bare", "nebula"]
        assert console.wallpaper_mode == "nebula"
        assert console.screen.has_class("bare") is False

    _run(console, backend, body)


def test_the_slash_commands_pick_the_background_persona(monkeypatch):
    console, sent, backend = _app(monkeypatch)

    async def body(pilot):
        for line in ("/vesper", "/buddy", "/bare", "/nebula on", "/wallpaper vesper"):
            console.query_one("#composer").value = line
            await pilot.press("enter")
            await pilot.pause()
        assert sent == ["vesper", "buddy", "bare", "nebula", "vesper"]

    _run(console, backend, body)


def test_off_is_refused_with_a_plain_message_when_the_background_is_the_eye(monkeypatch):
    console, sent, backend = _app(monkeypatch)

    async def body(pilot):
        console.query_one("#composer").value = "/wallpaper off"
        await pilot.press("enter")
        await pilot.pause()
        assert sent == []
        assert "background" in console.query_one(app_mod.StatusLine).message.lower()

    _run(console, backend, body)


def test_without_an_underlay_the_side_column_still_works_and_nothing_is_sent(monkeypatch):
    console, sent, backend = _app(monkeypatch, backend="cells")

    async def body(pilot):
        await pilot.press("ctrl+n")
        await pilot.pause()
        assert console.wallpaper_mode == "nebula" and console._panel().scene.mode == "nebula"
        assert sent == []

    _run(console, backend, body)


def test_a_persona_the_eye_was_not_yet_listening_for_is_retried(monkeypatch):
    monkeypatch.setattr(app_mod, "PERSONA_RETRY_S", 0.02)
    attempts: list[str] = []

    def publish(mood=None, *, persona=None, **kw):
        if persona:
            attempts.append(persona)
        return len(attempts) >= 3

    monkeypatch.setattr(app_mod.nebula_state, "publish", publish)
    console = FaradayConsole(repl.ReplState(cfg=CFG))

    async def body(pilot):
        await pilot.press("ctrl+n")
        for _ in range(40):
            await pilot.pause(0.02)
            if len(attempts) >= 3:
                break
        assert attempts[:3] == ["nebula"] * 3

    _run(console, "underlay", body)


def test_a_saved_backdrop_preference_lands_on_the_background(monkeypatch):
    console, sent, backend = _app(monkeypatch)

    async def body(pilot):
        console._apply_preferences({"wallpaper": "buddy"})
        await pilot.pause()
        assert sent == ["buddy"] and console._panel().display is False

    _run(console, backend, body)


def test_an_eye_that_starts_after_the_panel_was_chosen_takes_over(monkeypatch):
    console, sent, _ = _app(monkeypatch, backend="cells")

    async def body(pilot):
        console._apply_wallpaper("vesper", announce=False, save=False)  # side column, no underlay yet
        await pilot.pause()
        console._eye = EyeHandle("underlay")
        console._adopt_underlay()
        await pilot.pause()
        assert sent == ["vesper"] and console._panel().display is False

    _run(console, "cells", body)
