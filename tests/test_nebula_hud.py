"""The terminal avatar: a frame is a pure function of (clock, state, seed).

The Helix shape itself is pinned in tests/test_nebula_shape.py.

The renderer is the only place the field is computed, so these tests pin the
properties a viewer would notice: the shadow is dark, a mood changes the picture,
the same seed and time give the same frame, and a headless run exits 0.
"""

from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "ui" / "cli_hud" / "nebula_hud.py"


def load_module():
    spec = importlib.util.spec_from_file_location("nebula_hud", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    # dataclasses resolves type hints through sys.modules, so register first.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


nebula = load_module()


def make(**kwargs):
    options = {"width": 60, "height": 18, "seed": 3, "plain": True}
    options.update(kwargs)
    return nebula.NebulaHUD(**options)


def test_frame_has_art_plus_caption_rows():
    hud = make()
    lines = hud.render()
    assert len(lines) == hud.height + 4
    assert all(len(line) == hud.width for line in lines[: hud.height])



def test_same_time_and_seed_render_the_same_frame():
    a, b = make(), make()
    for hud in (a, b):
        hud.speak("stepping the clock")
        for _ in range(12):
            hud.update(1.0 / 24.0)
    assert a.render() == b.render()


def test_moods_change_the_picture():
    hud = make()
    hud.update(0.5)
    hud.set_state("idle")
    idle = hud.render()
    hud.set_state("thinking")
    for _ in range(20):
        hud.update(1.0 / 24.0)
    thinking = hud.render()
    assert idle[: hud.height] != thinking[: hud.height]


def test_speaking_types_and_sends_ripples():
    hud = make()
    hud.speak("the gate is running")
    assert hud.state == "speaking"
    assert hud.spoken <= 1
    for _ in range(30):
        hud.update(1.0 / 24.0)
    assert hud.spoken > 5
    assert hud.ripples
    assert "gate" in hud.render()[-2]


def test_every_mood_has_a_caption():
    hud = make()
    for name in nebula.MOODS:
        hud.set_state(name)
        hud.update(0.3)
        caption = hud.render()[-2]
        assert caption.strip()


def test_streamed_chunks_keep_the_galaxy_responding():
    hud = make()
    hud.update(0.5)
    hud.stream("first token")
    assert hud._attention > 0
    assert hud.ripples
    before = len(hud.ripples)
    for _ in range(4):
        hud.update(1.0 / 24.0)
    hud.stream("first token and more")
    assert len(hud.ripples) > before




def test_the_dust_fades_towards_the_frame_edge():
    hud = make(width=90, height=30)
    hud.update(0.5)
    grid = hud.frame()

    def glow(rows):
        return sum(max(cell[1]) for row in rows for cell in row) / (
            len(rows) * hud.width
        )

    edge = glow(grid[:2])
    near = glow(grid[2:4])
    body = glow(grid[13:16])
    assert edge < near < body, (edge, near, body)
    assert edge < body * 0.35, (edge, body)


def test_plain_frames_stay_letters_and_numbers():
    hud = make()
    hud.update(0.5)
    text = "\n".join(hud.render())
    assert all(ord(character) < 128 for character in text)


def test_plain_frames_carry_no_escape_codes():
    hud = make()
    assert "\x1b" not in "".join(hud.render())


def test_colour_frames_are_truecolor():
    hud = make(plain=False)
    assert "\x1b[38;2;" in "\n".join(hud.render())


def test_unknown_state_is_refused():
    hud = make()
    with pytest.raises(KeyError):
        hud.set_state("smouldering")


def test_follow_takes_the_mood_from_the_agent_socket(tmp_path):
    from faraday_ops import state

    hud = make()
    path = tmp_path / "pulse.sock"
    assert hud.attach_state_socket(str(path)) is True
    try:
        assert state.publish("thermal_alert", path=path) is True
        for _ in range(20):
            hud._follow()
            if hud.state == "thermal_alert":
                break
        assert hud.state == "thermal_alert"
    finally:
        hud.close()
    assert not path.exists()


def test_headless_cli_prints_a_frame(capsys):
    code = nebula.main(
        [
            "--state",
            "thinking",
            "--frames",
            "2",
            "--plain",
            "--width",
            "48",
            "--height",
            "12",
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "GOD'S EYE NEBULA" in out
    # The bar names the avatar and nothing else; the state shows in its caption.
    assert "thinking" not in out
    assert "weighing it." in out


def test_sleeping_narrows_and_darkens_the_eye():
    hud = make(width=80, height=30)
    hud.set_state("idle")
    hud.update(0.6)
    idle = hud.frame()
    hud.set_state("sleeping")
    hud.update(0.6)
    asleep = hud.frame()

    def lit(rows):
        return sum(1 for row in rows for cell in row if cell[0] != " ")

    def glow(rows):
        return sum(max(cell[1]) for row in rows for cell in row)

    assert lit(asleep) < lit(idle)
    assert glow(asleep) < glow(idle)


def test_every_mood_declares_an_expression_in_range():
    for name, mood in nebula.MOODS.items():
        assert 0.0 <= mood.lid <= 1.0, name
        assert mood.lines, name


def test_coding_and_sleeping_are_real_moods_with_captions():
    hud = make()
    for name in ("coding", "sleeping"):
        assert name in nebula.MOODS
        hud.set_state(name)
        hud.update(0.3)
        assert hud.render()[-2].strip()


def test_dust_spreads_well_beyond_the_ring():
    hud = make(width=100, height=30)
    hud.update(0.6)
    grid = hud.frame()
    cx, cy = (hud.width - 1) / 2.0, (hud.height - 1) / 2.0
    radius = hud._radius
    far = 0
    for row, cells in enumerate(grid):
        for col, cell in enumerate(cells):
            if cell[0] == " ":
                continue
            r = math.hypot((col - cx) / radius, (row - cy) * 2.0 / radius * 0.96)
            if r > 1.0:
                far += 1
    assert far > 120, far


def _luminance(rgb):
    def channel(value):
        srgb = value / 255
        return srgb / 12.92 if srgb <= 0.03928 else ((srgb + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(rgb[0]) + 0.7152 * channel(rgb[1]) + 0.0722 * channel(rgb[2])


def test_the_art_stays_below_the_text_and_still_has_orange_in_it():
    from faraday_ops.tui.widgets import wallpaper

    hud = make(width=80, height=30)
    hud.update(0.6)
    grid = hud.frame()
    shaded = max(
        wallpaper._luminance(wallpaper._dim(cell[1], *wallpaper.NEBULA_SHADE))
        for row in grid
        for cell in row
    )
    # 0.62 is the ceiling the console paints the art through; body text is ~0.90.
    assert shaded <= 0.62, shaded
    ring = [cell[1] for row in grid for cell in row if cell[0] != " "]
    assert any(rgb[0] > rgb[2] for rgb in ring)



def test_the_gas_swirls_inside_the_eye():
    """Interior filaments move between frames; the silhouette stays put."""
    hud = make(width=80, height=30)
    hud.update(1.0)
    before = {(row, col): cell[1] for row, cells in enumerate(hud.frame()) for col, cell in enumerate(cells)}
    for _ in range(24):
        hud.update(1.0 / 12.0)
    after = {(row, col): cell[1] for row, cells in enumerate(hud.frame()) for col, cell in enumerate(cells)}
    changed = sum(1 for key, rgb in before.items() if after.get(key) != rgb)
    assert changed > 200, changed


def test_stars_shimmer():
    """Each star has its own pulse, so the field twinkles."""
    hud = make(width=80, height=30)
    hud.update(1.0)
    stars = []
    for idx, roll in enumerate(hud._stars):
        if not roll:
            continue
        row, col = idx // hud.width, idx % hud.width
        cell = hud.frame()[row][col]
        if cell[0] in ".in":
            stars.append((row, col))
    assert len(stars) > 20, len(stars)
    before = [hud.frame()[row][col][1] for row, col in stars]
    for _ in range(18):
        hud.update(1.0 / 12.0)
    after = [hud.frame()[row][col][1] for row, col in stars]
    changed = sum(1 for a, b in zip(before, after, strict=True) if a != b)
    assert changed > len(stars) // 3, (changed, len(stars))
