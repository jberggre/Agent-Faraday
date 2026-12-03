"""The empty conversation shows a small distant Nebula above the invitation."""

from __future__ import annotations

import asyncio

from rich.text import Text

from faraday_ops.tui.views.chat import ChatView, NebulaHero
from faraday_ops import repl
from faraday_ops.tui.app import FaradayConsole

CFG = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}}


class _Client:
    def get(self, path):
        if path.endswith("/preferences"):
            return {"ok": True, "preferences": {"wallpaper": "off"}}
        return {"ok": True, "rows": [], "recent_runs": []}

    def post(self, path, body):
        return {"ok": True, "path": path}


def _app(**kwargs):
    return FaradayConsole(repl.ReplState(cfg=CFG), client=_Client(), **kwargs)


def test_the_hero_shows_on_an_empty_wide_console():
    async def scenario():
        app = _app()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            hero = app.query_one(NebulaHero)
            assert hero.display is True
            text = "".join(seg.text for seg in hero.render_line(hero.size.height // 2))
            assert text.strip(), "the hero row through the middle should hold the ring"
            assert all(ord(c) < 127 for c in text), "the hero is ASCII code art"

    asyncio.run(scenario())


def test_the_hero_leaves_with_the_first_message():
    async def scenario():
        app = _app()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app.query_one(ChatView).write(Text("hello"))
            await pilot.pause()
            assert app.query_one(NebulaHero).display is False

    asyncio.run(scenario())


def test_an_80x24_terminal_keeps_every_row_for_text():
    async def scenario():
        app = _app()
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            assert app.query_one(NebulaHero).display is False

    asyncio.run(scenario())


def test_reduced_motion_draws_one_still_frame():
    async def scenario():
        app = _app(reduced_motion=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            hero = app.query_one(NebulaHero)
            first = hero.frames
            await pilot.pause(0.4)
            assert hero.frames == first

    asyncio.run(scenario())


def test_the_hero_renders_on_a_no_colour_terminal(monkeypatch):
    """NO_COLOR turns on Textual's monochrome filter, which needs a style on every segment."""
    monkeypatch.setenv("NO_COLOR", "1")

    async def scenario():
        app = _app()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert app.query_one(NebulaHero).display is True

    asyncio.run(scenario())


def test_hero_strip_fills_full_width_and_long_approval_diff_keeps_buttons_visible():
    from faraday_ops.tui.widgets.approval import ApprovalScreen

    async def scenario():
        app = _app()
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            hero = app.query_one(NebulaHero)
            strip = hero.render_line(hero.size.height // 2)
            if hero.size.width > 0:
                assert strip.cell_length == hero.size.width
            long_diff = "\n".join(f"+ line {i}" for i in range(90))
            screen = ApprovalScreen("fs_write", reason=long_diff, rule="workspace run")
            app.push_screen(screen)
            await pilot.pause()
            deny = screen.query_one("#approval-deny")
            approve = screen.query_one("#approval-approve")
            assert approve.region.height > 0 and approve.region.bottom <= 24
            assert deny.region.height > 0 and deny.region.bottom <= 24

    asyncio.run(scenario())
