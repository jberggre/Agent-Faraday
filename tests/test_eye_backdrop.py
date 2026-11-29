"""A dark layer under the art, so it reads clearly and looks like space on any desktop."""
from __future__ import annotations

import numpy as np
import pytest

from faraday_ops.eye import run as eye_run
from faraday_ops.eye import x11

needs_cairo = pytest.mark.skipif(not x11.gtk_available(), reason="pycairo is not importable here")

GLYPHS = np.array([["@", " "]], dtype="<U1")
COLOURS = np.array([[(255, 120, 0), (0, 0, 0)]], dtype=np.uint8)


def _blank(frame):
    return frame[:, x11.CELL_W:]


@needs_cairo
def test_a_backdrop_fills_the_blank_cells_with_the_dark_space_colour_at_that_opacity():
    frame = x11.FramePainter(rgba=False, transparent=True, backdrop=0.9).paint(GLYPHS, COLOURS)
    blank = _blank(frame)
    assert abs(int(blank[..., 3].mean()) - round(0.9 * 255)) <= 1
    straight = x11.straight_alpha(blank)
    r, g, b = (int(straight[..., i].mean()) for i in range(3))
    # dark, not the desktop's colour (premultiplying at 0.9 rounds each channel by a step or two)
    assert all(abs(got - want) <= 2 for got, want in zip((r, g, b), x11.BACKGROUND, strict=True))
    assert max(r, g, b) < 20


@needs_cairo
def test_the_art_keeps_its_colour_where_it_is_brightest():
    frame = x11.FramePainter(rgba=False, transparent=True, backdrop=0.9).paint(GLYPHS, COLOURS)
    lit = x11.straight_alpha(frame)[:, : x11.CELL_W]
    assert lit[..., 3].max() > 200  # the glyph is opaque
    # Its soft edges now blend with the dark layer (that is the point), but the core stays orange.
    core = lit[lit[..., 0] == lit[..., 0].max()][0]
    assert core[0] >= 150 and 0.3 < core[1] / core[0] < 0.7 and core[2] < 30
    assert lit[..., 0].max() > x11.straight_alpha(frame)[:, x11.CELL_W :][..., 0].max() * 8  # far above the dark


@needs_cairo
def test_no_backdrop_keeps_todays_fully_clear_field():
    frame = x11.FramePainter(rgba=False, transparent=True).paint(GLYPHS, COLOURS)
    assert (_blank(frame) == 0).all()
    assert (_blank(x11.FramePainter(rgba=False, transparent=True, backdrop=0.0).paint(GLYPHS, COLOURS)) == 0).all()


@needs_cairo
@pytest.mark.parametrize("given,alpha", [(5.0, 255), (-1.0, 0), (1.0, 255)])
def test_the_opacity_is_clamped(given, alpha):
    frame = x11.FramePainter(rgba=False, transparent=True, backdrop=given).paint(GLYPHS, COLOURS)
    assert int(_blank(frame)[..., 3].mean()) == alpha


@needs_cairo
def test_the_underlay_hands_its_backdrop_to_the_painter_it_builds():
    underlay = object.__new__(x11.X11Underlay)
    underlay._argb = True
    underlay._blitter = None
    underlay.set_backdrop(0.7)
    painter = underlay._choose_output()
    assert painter._transparent and abs(painter._backdrop - 0.7) < 1e-9
    underlay.set_backdrop(0.3)  # changed while running: the live painter follows
    underlay._painter = painter
    underlay.set_backdrop(0.3)
    assert abs(painter._backdrop - 0.3) < 1e-9


def test_the_settings_default_to_a_backdrop_and_are_clamped():
    on = eye_run.eye_settings({})
    assert on["backdrop"] is True and 0.0 < on["backdrop_opacity"] <= 1.0
    assert eye_run.backdrop_alpha(on) == on["backdrop_opacity"]
    assert eye_run.backdrop_alpha(eye_run.eye_settings({"eye": {"backdrop": False}})) == 0.0
    assert eye_run.backdrop_alpha(eye_run.eye_settings({"eye": {"backdrop_opacity": 7}})) == 1.0
    assert eye_run.backdrop_alpha(eye_run.eye_settings({"eye": {"backdrop_opacity": "dark"}})) == eye_run.DEFAULTS["backdrop_opacity"]


def test_a_backend_that_takes_a_backdrop_gets_it_and_one_that_does_not_is_left_alone(monkeypatch):
    class Takes:
        def __init__(self):
            self.alpha = None

        def set_backdrop(self, alpha):
            self.alpha = alpha

        def start(self, cols, rows):
            return True

    class Plain:
        def start(self, cols, rows):
            return True

    choice = type("Choice", (), {"backend": "underlay", "reason": ""})()
    taker = Takes()
    monkeypatch.setattr(eye_run, "factory_for", lambda name: (lambda: taker))
    backend, _ = eye_run._open_backend(choice, 80, 24, 0.8)
    assert backend is taker and taker.alpha == 0.8
    plain = Plain()
    monkeypatch.setattr(eye_run, "factory_for", lambda name: (lambda: plain))
    backend, _ = eye_run._open_backend(choice, 80, 24, 0.8)
    assert backend is plain
