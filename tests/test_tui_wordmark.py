"""Tests for the FARADAY block-letter wordmark widget and top-bar layout."""

from __future__ import annotations

import asyncio


from faraday_ops import repl
from faraday_ops.tui.app import FaradayConsole
from faraday_ops.tui.widgets.wordmark import (
    WORDMARK,
    WORDMARK_COLORS,
)

CFG = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}}


class _Client:
    def get(self, path):
        if path.endswith("/preferences"):
            return {"ok": True, "preferences": {"wallpaper": "nebula"}}
        return {"ok": True, "rows": [], "recent_runs": []}

    def post(self, path, body):
        return {"ok": True}


def _app(**kwargs):
    return FaradayConsole(repl.ReplState(cfg=CFG), client=_Client(), **kwargs)


# ---------------------------------------------------------------------------
# test_the_wordmark_is_the_original_block_letters
# ---------------------------------------------------------------------------

def test_the_wordmark_is_the_original_block_letters():
    """WORDMARK equals the four lines from 0aa5706 and WORDMARK_COLORS has four entries."""
    expected_lines = (
        r" ___   _   ___    _   ___    _  __   __",
        r"| __| /_\ | _ \  /_\ |   \  /_\ \ \ / /",
        r"| _| / _ \|   / / _ \| |) |/ _ \ \ V / ",
        r"|_| /_/ \_\_|_\/_/ \_\___//_/ \_\ |_|  ",
    )
    assert WORDMARK == expected_lines
    assert len(WORDMARK_COLORS) == 4


# ---------------------------------------------------------------------------
# test_wide_console_shows_the_wordmark_beside_the_emblem
# ---------------------------------------------------------------------------

def test_wide_console_shows_the_wordmark_beside_the_emblem():
    """At 120×40 the wordmark is displayed, to the right of #emblem, and the header does not contain 'FARADAY'."""
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.pause()
            wordmark = app.query_one("#wordmark")
            assert wordmark.display is True
            header = app.query_one("#header")
            header_text = str(header.render())
            assert "FARADAY" not in header_text

    asyncio.run(exercise())


# ---------------------------------------------------------------------------
# test_narrow_console_hides_the_wordmark
# ---------------------------------------------------------------------------

def test_narrow_console_hides_the_wordmark():
    """At 72×24 the wordmark is hidden and the header text contains 'FARADAY'."""
    app = _app()

    async def exercise():
        async with app.run_test(size=(72, 24)) as pilot:
            await pilot.pause()
            await pilot.pause()
            wordmark = app.query_one("#wordmark")
            assert wordmark.display is False

            header = app.query_one("#header")
            header_text = str(header.render())
            assert "FARADAY" in header_text

    asyncio.run(exercise())


# ---------------------------------------------------------------------------
# test_80x24_keeps_rows_for_the_conversation
# ---------------------------------------------------------------------------

def test_80x24_keeps_rows_for_the_conversation():
    """At 80×24 the top bar is at most 5 rows, leaving room for the conversation."""
    app = _app()

    async def exercise():
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            await pilot.pause()
            topbar = app.query_one("#topbar")
            # The top bar height must be <= 5 so the conversation still fits.
            assert topbar.size.height <= 5

    asyncio.run(exercise())


def test_the_wordmark_draws_beside_the_emblem_and_keeps_the_header():
    """The wordmark actually renders, sits right of the emblem, and the header still shows CHAT."""
    app = _app()

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            emblem = app.query_one("#emblem")
            wordmark = app.query_one("#wordmark")
            header = app.query_one("#header")
            drawn = str(wordmark.render())
            assert WORDMARK[1] in drawn
            assert wordmark.region.x >= emblem.region.right
            assert wordmark.region.width >= len(WORDMARK[0])
            assert wordmark.region.right <= app.size.width
            assert header.region.width > 10 and header.region.right <= app.size.width
            assert "CHAT" in str(header.render())
            screen_text = app.export_screenshot()
            assert "| __| /_" in screen_text.replace("&#160;", " ")

    asyncio.run(exercise())
