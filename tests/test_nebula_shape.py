"""The Nebula is the Helix (NGC 7293) seen from far away, not a drawn eye.

These pin what a viewer sees: a round ring brighter than its centre, teal gas
inside and orange-red gas in the ring, a faint halo, a single white star in the
middle, soft edges with no saturated outline, real star glyphs, and a frame
cheap enough to animate.
"""

from __future__ import annotations

import colorsys
import importlib.util
import math
import re
import sys
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "ui" / "cli_hud" / "nebula_hud.py"


def load_module():
    spec = importlib.util.spec_from_file_location("nebula_hud_shape", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


nebula = load_module()


def make(**kwargs):
    options = {"width": 80, "height": 30, "seed": 3, "plain": True}
    options.update(kwargs)
    hud = nebula.NebulaHUD(**options)
    hud.update(0.6)
    return hud


def lum(rgb):
    return (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255.0


def radial_profile(hud, bins=30, reach=1.6):
    """Mean gas luminance per normalised radius, stars excluded."""
    image = hud.image()
    cx, cy, radius = hud.centre_px
    sums = [0.0] * bins
    counts = [0] * bins
    for y, row in enumerate(image):
        for x, rgb in enumerate(row):
            r = math.hypot(x - cx, y - cy) / radius
            if r >= reach:
                continue
            b = int(r / reach * bins)
            sums[b] += lum(rgb)
            counts[b] += 1
    return [s / c if c else 0.0 for s, c in zip(sums, counts, strict=True)], reach / bins


def test_the_ring_is_brighter_than_the_centre_and_the_halo():
    hud = make()
    profile, step = radial_profile(hud)
    # Bins 0-1 hold the white dwarf and its glow; the gas profile starts after.
    peak_bin = max(range(2, len(profile)), key=profile.__getitem__)
    peak_r = (peak_bin + 0.5) * step
    peak = profile[peak_bin]
    assert 0.55 <= peak_r <= 0.85, peak_r
    # Skip the first bin: the white dwarf lives there.
    centre = sum(profile[2:6]) / 4  # bins 0-1 hold the dwarf and its glow
    assert centre < 0.35 * peak, (centre, peak)
    halo = profile[int(1.2 / step)]
    assert halo < 0.15 * peak, (halo, peak)
    assert halo > 0.0, "the halo should be faint, not absent"


def test_the_ring_is_round_not_an_almond():
    """An eye tapers to its corners; the Helix keeps nearly the same radius."""
    hud = make(width=100, height=40)
    image = hud.image()
    cx, cy, radius = hud.centre_px

    def peak_along(dx, dy):
        best, at = -1.0, 0.0
        for step in range(3, int(radius * 1.5)):  # past the white dwarf
            x, y = round(cx + dx * step), round(cy + dy * step)
            value = lum(image[y][x])
            if value > best:
                best, at = value, step
        return at

    radii = [peak_along(math.cos(a), math.sin(a)) for a in (0, math.pi / 2, math.pi, 3 * math.pi / 2)]
    assert max(radii) / min(radii) < 1.4, radii


def test_the_centre_is_teal_and_the_ring_is_orange_red():
    hud = make()
    image = hud.image()
    cx, cy, radius = hud.centre_px

    def hue_at(r_lo, r_hi):
        rs = gs = bs = 0.0
        for y, row in enumerate(image):
            for x, rgb in enumerate(row):
                r = math.hypot(x - cx, y - cy) / radius
                if r_lo <= r < r_hi:
                    rs, gs, bs = rs + rgb[0], gs + rgb[1], bs + rgb[2]
        h, _, _ = colorsys.rgb_to_hsv(rs, gs, bs)
        return h * 360.0

    inner = hue_at(0.12, 0.38)
    ring = hue_at(0.60, 0.80)
    assert 160.0 <= inner <= 210.0, inner
    assert ring <= 40.0 or ring >= 345.0, ring


def test_a_white_star_sits_in_the_middle():
    hud = make()
    image = hud.image()
    cx, cy, _ = hud.centre_px
    star = image[round(cy)][round(cx)]
    assert min(star) > 180, star


def test_the_white_dwarf_is_a_star_mark():
    hud = make()
    cx, cy, _ = hud.centre_px
    assert hud.frame()[cy // 2][cx][0] == "*"


def test_plain_frames_have_no_saturated_outline():
    hud = make(width=100, height=30)
    top = nebula.RAMP[-1]
    for line in hud.render()[: hud.height]:
        assert top * 5 not in line, line


def test_plain_frames_are_ascii_density_not_letters():
    hud = make()
    lit = {c for line in hud.render()[: hud.height] for c in line if c != " "}
    assert lit <= set(nebula.RAMP) | set(nebula.STAR_GLYPHS), lit
    assert not any(c.isalpha() for c in lit), lit


def test_colour_frames_are_coloured_ascii_code_art():
    """The owner's call: the nebula is drawn in characters, not blocks."""
    hud = make(plain=False)
    art = hud.render()[: hud.height]
    text = "\n".join(art)
    assert "\x1b[38;2;" in text
    assert "\x1b[48;2;" not in text, "art cells carry no background fill"
    visible = re.sub(r"\x1b\[[0-9;]*m", "", text)
    assert all(32 <= ord(c) < 127 for c in visible if c != "\n"), set(visible)

def test_every_glyph_is_from_the_ramp_or_a_star():
    hud = make(plain=False)
    glyphs = {cell[0] for row in hud.frame() for cell in row}
    assert glyphs <= set(nebula.RAMP) | set(nebula.STAR_GLYPHS), glyphs

def test_the_nebula_is_far_away():
    """Most of the frame is sky: the ring's outer edge spans under 60% of the width."""
    hud = make(width=100, height=30)
    _, _, radius = hud.centre_px
    assert 2 * radius / hud.width < 0.6


def test_sleeping_dims_without_changing_the_shape():
    hud = make()
    awake, _ = radial_profile(hud)
    hud.set_state("sleeping")
    hud.update(0.5)
    asleep, _ = radial_profile(hud)
    assert sum(asleep) < 0.6 * sum(awake)
    # Same ring radius, to within one bin of drifting filaments.
    awake_peak = max(range(2, len(awake)), key=awake.__getitem__)
    asleep_peak = max(range(2, len(asleep)), key=asleep.__getitem__)
    assert abs(awake_peak - asleep_peak) <= 1, (awake_peak, asleep_peak)


def _frame_ms(width, height, frames=20):
    hud = nebula.NebulaHUD(width=width, height=height, seed=3, plain=False)
    hud.update(0.5)
    hud.frame()
    start = time.perf_counter()
    for _ in range(frames):
        hud.update(1 / 12)
        hud.frame()
    return (time.perf_counter() - start) * 1000.0 / frames


def test_a_console_column_frame_is_cheap():
    # The target is 8 ms on the hub; the assertion leaves 3x for a loaded CI box.
    assert _frame_ms(36, 30) < 24.0


def test_a_full_screen_frame_is_affordable():
    # The target is 25 ms on the hub; 3x headroom for CI.
    assert _frame_ms(120, 40) < 75.0
