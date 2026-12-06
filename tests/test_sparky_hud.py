"""Sparky's face: the mood is an expression, not only a caption.

Both faces are renderers with no I/O, so the tests pin what a viewer notices:
sleeping closes the eyes and drifts z's, thinking and coding knit the brows, and
the compact band uses the same expression set as the full scene.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "ui" / "cli_hud" / "sparky_hud.py"


def load_module():
    spec = importlib.util.spec_from_file_location("sparky_hud", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


sparky = load_module()


def scene(state: str, *, seconds: float = 1.2) -> sparky.SparkyScene:
    instance = sparky.SparkyScene(width=80, height=30, seed=4)
    instance.set_state(state)
    for _ in range(int(seconds * 12)):
        instance.update(1 / 12)
    return instance


def glyphs(rows) -> str:
    return "".join(cell[0] for row in rows for cell in row)


def test_every_mood_has_an_expression_and_a_caption():
    for name, mood in sparky.MOODS.items():
        assert mood.caption, name
        assert mood.eyes in ("open", "wide", "squint", "closed", "happy"), name
        assert mood.mouth in ("smile", "grin", "flat", "yawn", "grit"), name
        assert -1.0 <= mood.brow <= 1.0, name


def test_sleeping_closes_the_eyes_and_drifts_zs():
    asleep = glyphs(scene("sleeping").frame())
    awake = glyphs(scene("idle").frame())
    # The sun's own glyph ramp carries lowercase `z`, so the drifting sleep
    # marks are capital Z to stay unambiguous.
    assert asleep.count("Z") >= 2
    assert awake.count("Z") == 0


def test_thinking_and_coding_knit_the_brows_and_close_the_mouth():
    assert sparky.MOODS["thinking"].brow < 0
    assert sparky.MOODS["coding"].brow < 0
    assert sparky.MOODS["thinking"].mouth == "flat"
    # Coding presses its lips together: a different face from a thinking sun.
    assert sparky.MOODS["coding"].mouth == "grit"
    assert sparky.MOODS["listening"].brow > 0


def test_the_expressions_render_different_faces():
    faces = {
        name: glyphs(scene(name).frame())
        for name in ("idle", "thinking", "coding", "sleeping", "thermal_alert")
    }
    assert len(set(faces.values())) == len(faces)


def test_the_compact_band_shows_the_expression_too():
    hud = sparky.SparkyHUD(width=60, height=4)
    hud.set_state("sleeping")
    asleep = "\n".join(hud.render())
    hud.set_state("listening")
    awake = "\n".join(hud.render())
    assert asleep != awake
    assert sparky.STATES == tuple(sparky.MOODS)


def test_the_scene_keeps_letters_only():
    for state in sparky.STATES:
        text = glyphs(scene(state).frame())
        assert all(ord(character) < 128 for character in text), state
