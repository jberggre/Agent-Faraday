"""The console header: Faraday text on a solid black backdrop, plus a small emblem.

Replaces the full-screen art backdrops (art column, eye underlay, backdrop modes)
with one small ASCII emblem beside the header that cycles through God's Eye
(the Nebula persona), the little guy (Buddy) and the owl (Vesper).
"""

from __future__ import annotations

import asyncio

import pytest

from faraday_ops import repl
from faraday_ops.eye import launch as eye_launch
from faraday_ops.tui.app import FaradayConsole
from faraday_ops.tui.widgets.emblem import EMBLEMS, EmblemWidget, emblem_frame

CFG = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}}


class _Client:
    def get(self, path):
        if path.endswith("/preferences"):
            # A stored web wallpaper must not bring a backdrop back.
            return {"ok": True, "preferences": {"wallpaper": "nebula"}}
        return {"ok": True, "rows": [], "recent_runs": []}

    def post(self, path, body):
        return {"ok": True}


def _app(**kwargs):
    return FaradayConsole(repl.ReplState(cfg=CFG), client=_Client(), **kwargs)


def test_the_emblems_are_the_three_personas_in_a_fixed_order():
    assert EMBLEMS == ("nebula", "buddy", "vesper")


@pytest.mark.parametrize("name", EMBLEMS)
def test_each_emblem_is_small_plain_ascii(name):
    lines = emblem_frame(name)
    assert 3 <= len(lines) <= 5
    assert max(len(line) for line in lines) <= 12
    assert all(ch == " " or 32 < ord(ch) < 127 for line in lines for ch in line)
    assert any(ch != " " for line in lines for ch in line)


def test_the_three_emblems_look_different():
    assert len({tuple(emblem_frame(name)) for name in EMBLEMS}) == 3


def test_an_unknown_emblem_falls_back_to_the_first():
    assert emblem_frame("nope") == emblem_frame("nebula")


def test_the_widget_cycles_in_order_and_wraps():
    widget = EmblemWidget(id="emblem")
    seen = [widget.current]
    for _ in range(3):
        widget.advance()
        seen.append(widget.current)
    assert seen == ["nebula", "buddy", "vesper", "nebula"]


def test_reduced_motion_holds_one_still_emblem():
    widget = EmblemWidget(id="emblem", reduced_motion=True)
    widget.advance()
    widget.advance()
    assert widget.current == "nebula"


def test_the_console_has_the_header_text_an_emblem_and_no_art_column(monkeypatch):
    started = []
    monkeypatch.setattr(eye_launch, "start", lambda cfg: started.append(cfg) or eye_launch.EyeHandle())
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.pause()
            assert not app.query("#art-panel")
            emblem = app.query_one("#emblem", EmblemWidget)
            assert emblem.region.height <= 5
            header = app.query_one("#header")
            assert "FARADAY" in str(header.render())
            # the conversation and composer keep the screen
            assert app.query_one("#composer").display is True

    asyncio.run(exercise())
    assert started == [], "the console must no longer start the eye underlay"


@pytest.mark.parametrize("size", [(120, 40), (80, 24)])
def test_the_backdrop_is_solid_black(size):
    app = _app()

    async def exercise():
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await pilot.pause()
            for selector in ("#header", "#shell", "#frame", "#views", "#empty-state"):
                node = app.query(selector).first() if app.query(selector) else None
                assert node is not None, selector
                assert node.styles.background.hex.lower() == "#000000", selector
            assert not app.screen.has_class("transparent")
            assert not app.screen.has_class("see-through")
            assert app.query_one("#composer").display is True

    asyncio.run(exercise())


def test_a_stored_web_wallpaper_does_not_bring_a_backdrop_back():
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.pause()
            assert not app.query("#art-panel")
            assert app.wallpaper_mode in ("off", "bare")

    asyncio.run(exercise())


def test_ctrl_n_no_longer_cycles_a_backdrop():
    keys = {binding.key for binding in FaradayConsole.BINDINGS}
    assert "ctrl+n" not in keys


def test_the_tui_never_writes_the_shared_wallpaper_preference():
    client = _Client()
    posts = []
    client.post = lambda path, body: posts.append((path, dict(body))) or {"ok": True}
    app = FaradayConsole(repl.ReplState(cfg=CFG), client=client)

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.press("ctrl+n")
            await pilot.pause()

    asyncio.run(exercise())
    assert not [body for _path, body in posts if "wallpaper" in body]


def test_the_emblem_timer_is_slow_and_absent_in_reduced_motion():
    app = _app(reduced_motion=True)

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            emblem = app.query_one("#emblem", EmblemWidget)
            assert emblem.timer_running is False

    asyncio.run(exercise())

    moving = _app(reduced_motion=False)

    async def exercise_moving():
        async with moving.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            emblem = moving.query_one("#emblem", EmblemWidget)
            assert emblem.timer_running is True
            assert emblem.INTERVAL >= 4.0

    asyncio.run(exercise_moving())
