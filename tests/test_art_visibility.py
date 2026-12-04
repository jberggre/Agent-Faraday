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
from rich.color import Color, ColorSystem

from faraday_ops.tui import art_preview, theme
from faraday_ops.tui.widgets import wallpaper

STATES = {
    "nebula": ("idle", "thinking", "sleeping"),
    "buddy": ("idle", "coding", "sleeping"),
    "vesper": ("idle", "thinking", "sleeping"),
}
PERSONAS = tuple(STATES)
MOODS = ("idle", "thinking", "working", "speaking", "sleeping")
PANEL_SIZES = ((36, 40), (30, 30))
NEAR_BLACK = 0.02
TEXT_LUMINANCE = art_preview.relative_luminance(theme.rgb(theme.TEXT))
PANEL_LUMINANCE = art_preview.relative_luminance(theme.rgb(theme.PANEL))


def _capture(character: str, state: str, *, depth: str = "truecolor"):
    term, colorterm = {
        "truecolor": ("xterm-256color", "truecolor"),
        "256": ("xterm-256color", None),
        "16": ("xterm", None),
    }[depth]
    return art_preview.capture(character, state, term=term, colorterm=colorterm)


def _luminance(colour) -> float:
    return art_preview.relative_luminance(tuple(colour))


def _terminal_rgb(rgb) -> tuple[int, int, int]:
    """The colour a 256-colour terminal shows for one styled cell."""
    index = (
        Color.from_rgb(*(int(value) for value in rgb))
        .downgrade(ColorSystem.EIGHT_BIT)
        .number
    )
    assert index is not None
    return art_preview.ansi256_rgb(index)


def _painted_luminances(
    scene: wallpaper.WallpaperScene, cols: int, rows: int
) -> list[float]:
    values = []
    for y in range(rows):
        for segment in scene.strip(y, cols):
            if segment.style is None or not segment.text.strip():
                continue
            colour = segment.style.color
            assert colour is not None
            values.append(_luminance(_terminal_rgb(colour.get_truecolor())))
    return values


def _panel_measure(persona: str, mood: str, size: tuple[int, int]) -> dict[str, float]:
    cols, rows = size
    scene = wallpaper.WallpaperScene(persona)
    scene.resize(cols, rows)
    scene.set_mood(mood)
    for _ in range(12):
        scene.advance(0.1)
    values = _painted_luminances(scene, cols, rows)
    assert values, (persona, mood, size)
    return {
        "cells": len(values),
        "mean": sum(values) / len(values),
        "peak": max(values),
        "visible": sum(value > NEAR_BLACK for value in values) / (cols * rows),
    }


@pytest.mark.parametrize("persona", PERSONAS)
@pytest.mark.parametrize("mood", MOODS)
@pytest.mark.parametrize("size", PANEL_SIZES)
def test_every_persona_and_mood_is_visible_but_never_outshines_text(
    persona, mood, size
):
    """Measured at panel size, through the same 256-colour rounding as a terminal."""
    assert getattr(wallpaper, f"{persona.upper()}_SHADE", None) is not None
    measured = _panel_measure(persona, mood, size)
    assert PANEL_LUMINANCE < NEAR_BLACK < TEXT_LUMINANCE
    assert measured["peak"] < TEXT_LUMINANCE, (persona, mood, size, measured)
    assert measured["visible"] >= 0.04, (persona, mood, size, measured)


@pytest.mark.parametrize("state", STATES["nebula"])
def test_nebula_is_visible_in_the_decoded_frame(state):
    shot = _capture("nebula", state)
    measured = shot.measure()
    assert measured["cells"] > 100, measured
    assert 0.14 <= measured["mean"] <= 0.34, measured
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
    # text. Pushing the mean too low is what made the sun dark in the first place.
    assert 0.30 <= measured["mean"] <= 0.40, measured
    assert 0.45 <= measured["peak"] <= 0.60, measured
    assert measured["dim"] == 0
    assert shot.frame.depths()["truecolor"] > 100


@pytest.mark.parametrize("state", STATES["vesper"])
def test_vesper_is_visible_in_the_decoded_frame(state):
    shot = _capture("vesper", state)
    measured = shot.measure()
    assert measured["cells"] > 100, measured
    assert 0.28 <= measured["mean"] <= 0.40, measured
    assert 0.45 <= measured["peak"] <= 0.60, measured
    assert measured["dim"] == 0
    assert shot.frame.depths()["truecolor"] > 100


def test_the_256_colour_fallback_is_not_a_mud_puddle():
    """A terminal without truecolor still gets a visible picture."""
    cases = (
        ("nebula", "idle"),
        ("nebula", "sleeping"),
        ("buddy", "coding"),
        ("vesper", "idle"),
        ("vesper", "sleeping"),
    )
    for character, state in cases:
        shot = _capture(character, state, depth="256")
        measured = shot.measure()
        depths = shot.frame.depths()
        assert depths["256"] > 100, depths
        assert depths["truecolor"] == 0
        assert measured["mean"] >= 0.10, (character, state, measured)
        assert measured["peak"] >= 0.45, (character, state, measured)
        assert measured["peak"] <= 0.60, (character, state, measured)


def test_the_16_colour_fallback_still_shows_the_art():
    """ANSI-16 is coarse, not invisible: the faces still read."""
    for character in PERSONAS:
        shot = _capture(character, "idle", depth="16")
        measured = shot.measure()
        assert shot.frame.depths()["16"] > 100
        assert measured["mean"] >= 0.15, (character, measured)
        assert measured["peak"] >= 0.45, (character, measured)


def test_text_is_still_the_brightest_thing_on_screen():
    """The ceiling is real in the decoded frame: no art cell outshines body text."""
    brightest_art = 0.0
    brightest_text = 0.0
    for character, state in (
        ("nebula", "thinking"),
        ("buddy", "coding"),
        ("vesper", "thinking"),
    ):
        shot = _capture(character, state)
        region = (
            int(shot.meta["x"]),
            int(shot.meta["y"]),
            int(shot.meta["width"]),
            int(shot.meta["height"]),
        )
        brightest_art = max(brightest_art, float(shot.measure()["peak"]))
        for (col, row), cell in shot.frame.cells.items():
            inside = (
                region[0] <= col < region[0] + region[2]
                and region[1] <= row < region[1] + region[3]
            )
            if not inside and cell.glyph.strip() and cell.rgb is not None:
                brightest_text = max(brightest_text, _luminance(cell.rgb))
    body_text = _luminance(theme.rgb(theme.TEXT))
    assert body_text >= 0.85, body_text
    assert brightest_text >= 0.85, brightest_text
    assert brightest_art < brightest_text, (brightest_art, brightest_text)
    assert brightest_art <= 0.60


@pytest.mark.parametrize("character", PERSONAS)
def test_a_terminal_that_advertises_truecolor_is_not_downgraded(character):
    """`TERM=xterm-direct` used to fall through Rich's table to 16 colours."""
    shot = art_preview.capture(character, "idle", term="xterm-direct")
    depths = shot.frame.depths()
    assert shot.meta.get("color_system") == "truecolor", shot.meta
    assert depths["truecolor"] > 100, depths
    measured = shot.measure()
    assert measured["mean"] >= 0.10, measured


def test_capture_waits_for_a_slow_console_start(monkeypatch) -> None:
    """A loaded machine can take longer than a few seconds to import and start the console.

    The capture used to give up on a fixed six-second window and decode an empty frame, so the
    whole file failed under `pytest -n auto`. It must wait for the child to finish instead.
    """
    slow_child = (
        "import json, time\n"
        "time.sleep(12)\n"
        "json.dump({{'x': 1, 'y': 1, 'width': 2, 'height': 2}}, open({meta_path!r}, 'w'))\n"
        "# {root} {character} {state}\n"
    )
    monkeypatch.setattr(art_preview, "_CHILD", slow_child)
    captured = art_preview.capture("nebula", "idle")
    assert captured.meta.get("width") == 2


@pytest.mark.parametrize("name", ["HOME", "FARADAY_HOME", "FARADAY_DATA_DIR", "FARADAY_CONFIG"])
def test_capture_ignores_environment_a_neighbouring_test_may_have_left_behind(monkeypatch, name) -> None:
    """A HOME or FARADAY_* variable pointing nowhere crashed the console child before it painted.

    The capture now gives the child a private home of its own.
    """
    monkeypatch.setenv(name, "/proc/faraday-missing/home")  # a path nothing can create
    captured = art_preview.capture("nebula", "idle", term="xterm-256color", colorterm="truecolor")
    assert captured.meta.get("width"), "the console did not start"
    assert captured.measure()["cells"] > 100


def test_capture_uses_the_pseudo_terminal_size_not_a_COLUMNS_and_LINES_left_in_the_environment(monkeypatch) -> None:
    """pytest-xdist workers run with COLUMNS=80 and LINES=24; the child inherited them and drew an 80x24
    console, so the art panel (which starts at column 90) was off the frame and fourteen tests failed,
    only under `-n auto`."""
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("LINES", "24")
    captured = art_preview.capture("nebula", "idle", term="xterm-256color", colorterm="truecolor")
    assert captured.meta.get("width"), "the console did not start"
    assert captured.measure()["cells"] > 100
