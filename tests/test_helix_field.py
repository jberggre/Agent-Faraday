"""The Helix field renderer: shape, colour, mood and cost, measured on the cells."""

from __future__ import annotations

import time

import numpy as np
import pytest

from ui.cli_hud.helix import MOODS, RAMP, HelixField

COLS, ROWS = 160, 64


def _settled(mood: str = "idle", cols: int = COLS, rows: int = ROWS) -> HelixField:
    field = HelixField(cols, rows)
    field.set_mood(mood)
    for _ in range(200):
        field.step(0.016)
    return field


def _brightness(colours: np.ndarray) -> np.ndarray:
    return colours.astype(np.float64).sum(axis=2)


def _hue(colours: np.ndarray) -> np.ndarray:
    c = colours.astype(np.float64) / 255.0
    r, g, b = c[..., 0], c[..., 1], c[..., 2]
    mx, mn = c.max(axis=-1), c.min(axis=-1)
    span = np.where(mx - mn == 0, 1.0, mx - mn)
    h = np.where(
        mx == r,
        ((g - b) / span) % 6,
        np.where(mx == g, (b - r) / span + 2, (r - g) / span + 4),
    )
    return h * 60.0


def _circular_mean_deg(hues: np.ndarray) -> float:
    rad = np.radians(hues)
    return float(np.degrees(np.arctan2(np.sin(rad).mean(), np.cos(rad).mean())) % 360)


def _in_band(deg: float, lo: float, hi: float) -> bool:
    """Circular membership, so 340-20 includes 0."""
    return (deg - lo) % 360 <= (hi - lo) % 360


def test_ramp_is_the_prototypes():
    assert RAMP == " .`',:;-~=+<>*/{}%#@"
    assert set(MOODS) == {
        "idle", "listening", "thinking", "working", "speaking",
        "pleased", "concerned", "alert", "sleeping",
    }  # fmt: skip
    assert MOODS["alert"].hot == 0.6 and MOODS["sleeping"].lid == 0.7


def test_set_mood_rejects_unknown_names():
    with pytest.raises(KeyError):
        HelixField(40, 20).set_mood("ecstatic")


def test_cells_have_the_documented_shape_and_dtypes():
    glyphs, colours = _settled().cells()
    assert glyphs.shape == (ROWS, COLS) and glyphs.dtype == np.dtype("<U1")
    assert colours.shape == (ROWS, COLS, 3) and colours.dtype == np.uint8
    assert set(np.unique(glyphs)) <= set(RAMP)


def test_the_eye_is_wider_than_tall_and_tilted():
    field = _settled()
    glyphs, colours = field.cells()
    lit = (glyphs != " ") & (field.rho < 1.0)  # the eye itself, not the star field
    w = _brightness(colours)[lit]
    ys, xs = np.nonzero(lit)
    xs = xs.astype(np.float64)
    ys = ys * field.cell_aspect
    mx, my = np.average(xs, weights=w), np.average(ys, weights=w)
    cov = np.cov(np.vstack([xs - mx, ys - my]), aweights=w)
    vals, vecs = np.linalg.eigh(cov)
    ratio = float(np.sqrt(vals[1] / vals[0]))
    major = vecs[:, 1]
    angle = float(np.degrees(np.arctan2(major[1], major[0])))
    if angle > 90:
        angle -= 180
    if angle <= -90:
        angle += 180
    assert ratio >= 1.4, ratio
    assert -30 <= angle <= -15, angle  # rises to the right, enough to be seen


def test_blue_inside_gold_ring_red_outside():
    field = _settled()
    glyphs, colours = field.cells()
    lit = glyphs != " "
    rho = field.rho
    bands = {(0.30, 0.45): (200, 240), (0.60, 0.75): (20, 50), (1.0, 1.3): (340, 20)}
    for (lo, hi), (hlo, hhi) in bands.items():
        sel = lit & (rho >= lo) & (rho < hi)
        assert sel.sum() > 20, (lo, hi)
        mean = _circular_mean_deg(_hue(colours[sel]))
        assert _in_band(mean, hlo, hhi), ((lo, hi), mean)


def test_red_dust_reaches_every_quadrant():
    glyphs, colours = _settled().cells()
    half_r, half_c = ROWS // 2, COLS // 2
    for rs in (slice(0, half_r), slice(half_r, ROWS)):
        for cs in (slice(0, half_c), slice(half_c, COLS)):
            g, c = glyphs[rs, cs], colours[rs, cs].astype(np.float64)
            lit = g != " "
            assert lit.mean() >= 0.03
            assert c[lit][:, 0].mean() > c[lit][:, 2].mean()


def test_the_pupil_is_dark_and_the_dwarf_is_white():
    field = _settled()
    glyphs, colours = field.cells()
    cy, cx = field.centre
    assert glyphs[cy, cx] == "*"
    assert colours[cy, cx].min() >= 160  # the dwarf never dims below 70% of white
    bright = _brightness(colours)
    ring = (field.rho >= 0.6) & (field.rho < 0.85) & (glyphs != " ")
    pupil = field.rho < field.pupil
    pupil[cy, cx] = False
    assert pupil.sum() > 3
    assert bright[pupil].max() < bright[ring].mean()


def test_moods_change_light_not_place():
    idle, alert, sleeping = _settled("idle"), _settled("alert"), _settled("sleeping")
    gi, ci = idle.cells()
    ga, ca = alert.cells()
    gs, cs = sleeping.cells()
    assert ca[..., 0].astype(float).mean() > ci[..., 0].astype(float).mean()
    assert _brightness(cs).sum() < 0.6 * _brightness(ci).sum()

    def peak_cells(field, glyphs, colours):
        b = _brightness(colours) * (glyphs != " ")
        r = field.rho_in_cells()
        bins = np.round(r).astype(int)
        sums = np.bincount(bins.ravel(), weights=b.ravel())
        counts = np.maximum(np.bincount(bins.ravel()), 1)
        prof = sums / counts
        lo, hi = int(0.4 * field.radius), int(1.05 * field.radius)
        return lo + int(np.argmax(prof[lo:hi]))

    assert abs(peak_cells(idle, gi, ci) - peak_cells(alert, ga, ca)) <= 1


def test_a_frame_is_cheap():
    field = HelixField(240, 120)
    field.step(0.016)
    field.cells()
    start = time.perf_counter()
    for _ in range(20):
        field.step(0.016)
        field.cells()
    mean_ms = (time.perf_counter() - start) / 20 * 1000
    print(f"mean step+cells at 240x120: {mean_ms:.1f} ms")
    assert mean_ms < 90, mean_ms


def test_stars_never_land_inside_the_pupil():
    # A dense small field so some seeded stars fall inside the pupil.
    for mood in ("idle", "listening", "alert"):
        field = _settled(mood, 60, 24)
        field.cells()
        core = field.pupil * 1.6
        glyphs = np.full((field.rows, field.cols), "Z", dtype="<U1")
        colours = np.zeros((field.rows, field.cols, 3), dtype=np.float32)
        field._stars(glyphs, colours)
        inside = field.rho < core
        assert inside.any()
        assert (glyphs[inside] == "Z").all()
        assert (glyphs != "Z").any()  # the stars outside it are still drawn


def test_sleeping_dims_the_stars_gradually():
    def star_light(field):
        glyphs = np.full((field.rows, field.cols), " ", dtype="<U1")
        colours = np.zeros((field.rows, field.cols, 3), dtype=np.float32)
        field._stars(glyphs, colours)
        return float(colours.sum())

    field = _settled("idle", 80, 30)
    awake = star_light(field)
    field.set_mood("sleeping")
    # Switching the mood name alone changes nothing yet: the dimming eases.
    assert star_light(field) == pytest.approx(awake)
    seen = []
    for _ in range(300):
        field.step(0.016)
        seen.append(star_light(field))
    assert seen[-1] < awake * 0.9
    steps = np.abs(np.diff(seen))
    assert steps.max() < awake * 0.05  # no jump


def test_ripple_keeps_at_most_the_last_four():
    field = HelixField(40, 16)
    for _ in range(9):
        field.step(0.016)
        field.ripple()
    assert len(field._ripples) == 4
    assert field._ripples == sorted(field._ripples)
    field.cells()  # still draws


@pytest.mark.parametrize("size", [(0, 0), (0, 10), (10, 0), (-3, -3)])
def test_a_zero_size_window_does_not_raise(size):
    field = HelixField(*size)
    field.step(0.016)
    glyphs, colours = field.cells()
    assert glyphs.shape == (field.rows, field.cols) == colours.shape[:2]
    assert field.cols >= 1 and field.rows >= 1


def test_the_dust_drifts():
    field = _settled("idle", 160, 64)
    far = field.rho > 2.4  # well outside the halo: only dust (and stars) live here
    far[field._sy, field._sx] = False
    for off in (-1, 1):
        far[field._sy, np.clip(field._sx + off, 0, field.cols - 1)] = False
    before, _ = field.cells()
    # Two whole breaths later (breath is sin(0.7 t)), so only movement can differ.
    for _ in range(round(2 * 2 * np.pi / 0.7 / 0.016)):
        field.step(0.016)
    after, _ = field.cells()
    was, now = before[far] != " ", after[far] != " "
    assert was.sum() > 100
    assert (was != now).mean() > 0.1


def _at_rotation(field: HelixField, t: float) -> None:
    """Jump the field's clock (and, where it has one, its integrated swirl) to t."""
    field.t = t
    field._phase = t * field._cur["spin"]


def _churn(a: np.ndarray, b: np.ndarray) -> float:
    return float((a != b).mean())


def test_hours_of_alert_still_swirl_without_overflow():
    early = _settled("alert", 242, 93)
    _at_rotation(early, 10.0)
    early_glyphs, _ = early.cells()
    late = _settled("alert", 242, 93)
    _at_rotation(late, 40000.0)  # about 7.8 h of alert
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("error")  # an int32 overflow in the cast warns
        late_glyphs, _ = late.cells()
        late.step(0.016)
        moved, _ = late.cells()
    for glyphs in (early_glyphs, late_glyphs):
        assert (glyphs != " ").mean() > 0.2
    # Streaks still there: the brightest glyphs are about as common as early on.
    hot = set(RAMP[-6:])
    count = lambda g: sum(int((g == c).sum()) for c in hot)  # noqa: E731
    assert count(late_glyphs) > 0.6 * count(early_glyphs)
    # And it still moves smoothly, rather than standing still or jumping.
    early.step(0.016)
    early_moved, _ = early.cells()
    steady = _churn(early_glyphs, early_moved)
    assert 0 < _churn(late_glyphs, moved) < 3 * steady + 0.02


def test_a_mood_change_does_not_jump_the_filaments():
    field = _settled("idle", 242, 93)
    _at_rotation(field, 500.0)
    a, _ = field.cells()
    field.step(0.016)
    b, _ = field.cells()
    steady = _churn(a, b)
    field.set_mood("alert")
    field.step(0.016)
    c, _ = field.cells()
    assert _churn(b, c) < 3 * steady + 0.02, (steady, _churn(b, c))
