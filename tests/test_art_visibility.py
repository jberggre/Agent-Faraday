"""What the console really tells the terminal to draw, decoded and measured.

The escape stream is the contract: a colour the palette holds is worth nothing if
the console downgrades it, a terminal probe misreads the capability, or the paint
path dims it again. These tests run the real console in a pseudo-terminal, decode
truecolor / 256-colour / 16-colour SGR into the final grid, and measure the art
cells as the operator would see them.

Numbers are the decoded frame, not the palette. Text is checked from the same
frame, so "the art is visible" can never be bought by making the words dimmer.
"""

from __future__ import annotations

import pytest

from faraday_ops.tui import art_preview, theme

STATES = {
    "nebula": ("idle", "thinking", "sleeping"),
    "buddy": ("idle", "coding", "sleeping"),
}


def _capture(character: str, state: str, *, depth: str = "truecolor"):
    term, colorterm = {
        "truecolor": ("xterm-256color", "truecolor"),
        "256": ("xterm-256color", None),
        "16": ("xterm", None),
    }[depth]
    return art_preview.capture(character, state, term=term, colorterm=colorterm)


def _luminance(colour) -> float:
    return art_preview.relative_luminance(tuple(colour))


@pytest.mark.parametrize("state", STATES["nebula"])
def test_nebula_is_visible_in_the_decoded_frame(state):
    shot = _capture("nebula", state)
    measured = shot.measure()
    assert measured["cells"] > 100, measured
    assert 0.10 <= measured["mean"] <= 0.16, measured
    assert 0.45 <= measured["peak"] <= 0.60, measured
    assert measured["dim"] == 0, "the art must not be dimmed by an SGR attribute"
    # The frame really did arrive as 24-bit, not a downgraded approximation.
    assert shot.frame.depths()["truecolor"] > 100


@pytest.mark.parametrize("state", STATES["buddy"])
def test_buddy_is_visible_in_the_decoded_frame(state):
    shot = _capture("buddy", state)
    measured = shot.measure()
    assert measured["cells"] > 100, measured
    # Buddy's face is solid glyphs, so its mean sits above the nebula's by
    # design; the bar is that it is bright, and that its peak stays under the
    # text. Pushing the mean to 0.15 is what made the sun dark in the first
    # place.
    assert 0.20 <= measured["mean"] <= 0.45, measured
    assert 0.45 <= measured["peak"] <= 0.60, measured
    assert measured["dim"] == 0
    assert shot.frame.depths()["truecolor"] > 100


def test_the_256_colour_fallback_is_not_a_mud_puddle():
    """A terminal without truecolor still gets a visible picture."""
    for character, state in (("nebula", "idle"), ("nebula", "sleeping"), ("buddy", "coding")):
        shot = _capture(character, state, depth="256")
        measured = shot.measure()
        depths = shot.frame.depths()
        assert depths["256"] > 100, depths
        assert depths["truecolor"] == 0
        assert measured["mean"] >= 0.10, (character, state, measured)
        assert measured["peak"] >= 0.45, (character, state, measured)
        assert measured["peak"] <= 0.60, (character, state, measured)


def test_the_16_colour_fallback_still_shows_the_art():
    """ANSI-16 is coarse, not invisible: the ring and the sun still read."""
    for character in ("nebula", "buddy"):
        shot = _capture(character, "idle", depth="16")
        measured = shot.measure()
        assert shot.frame.depths()["16"] > 100
        # 0.15: the distant Helix is mostly faint gas; ANSI-16 rounds the faintest
        # glyphs down (2026-11-25 redesign). Buddy measures well above this.
        assert measured["mean"] >= 0.15, (character, measured)
        assert measured["peak"] >= 0.45, (character, measured)


def test_text_is_still_the_brightest_thing_on_screen():
    """The ceiling is real in the decoded frame: no art cell outshines body text."""
    brightest_art = 0.0
    brightest_text = 0.0
    for character, state in (("nebula", "thinking"), ("buddy", "coding")):
        shot = _capture(character, state)
        region = (
            int(shot.meta["x"]),
            int(shot.meta["y"]),
            int(shot.meta["width"]),
            int(shot.meta["height"]),
        )
        brightest_art = max(brightest_art, float(shot.measure()["peak"]))
        for (col, row), cell in shot.frame.cells.items():
            inside = region[0] <= col < region[0] + region[2] and region[1] <= row < region[1] + region[3]
            if not inside and cell.glyph.strip() and cell.rgb is not None:
                brightest_text = max(brightest_text, _luminance(cell.rgb))
    body_text = _luminance(theme.rgb(theme.TEXT))
    assert body_text >= 0.85, body_text
    assert brightest_text >= 0.85, brightest_text
    assert brightest_art < brightest_text, (brightest_art, brightest_text)
    assert brightest_art <= 0.60


def test_a_terminal_that_advertises_truecolor_is_not_downgraded():
    """`TERM=xterm-direct` used to fall through Rich's table to 16 colours."""
    shot = art_preview.capture("nebula", "idle", term="xterm-direct")
    depths = shot.frame.depths()
    assert shot.meta.get("color_system") == "truecolor", shot.meta
    assert depths["truecolor"] > 100, depths
    measured = shot.measure()
    assert measured["mean"] >= 0.10, measured
