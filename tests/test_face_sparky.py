import math
import warnings

import numpy as np
import pytest

from faraday_ops.face_palettes import DEFAULT_PALETTE_ID, resolve_avatar_theme
from faraday_ops.face_phases import PHASE_ORDER, PHASE_PARAMS

from faraday_ops import face_sparky as sparky
render = sparky.render

CLASSIC = resolve_avatar_theme(DEFAULT_PALETTE_ID)
AURORA = resolve_avatar_theme("aurora")


def frame(phase, t=4.2, cols=72, rows=30, speech_level=0.0, theme=CLASSIC, cell_aspect=0.5):
    return render(
        PHASE_PARAMS[phase],
        t=t,
        cols=cols,
        rows=rows,
        theme=theme,
        speech_level=speech_level,
        cell_aspect=cell_aspect,
    )


def capture_float_colours(monkeypatch, engine):
    arrays = []
    original_floor = np.floor

    def record(value):
        array = np.asarray(value)
        if array.ndim == 3 and array.shape[-1] == 3:
            arrays.append(array.copy())
        return original_floor(value)

    monkeypatch.setattr(engine.np, "floor", record)
    return arrays


def mean_brightness(colours):
    return float(np.mean(colours, dtype=np.float64))


def red_blue_difference(colours):
    values = colours.astype(np.float64)
    return float(np.mean(values[..., 0] - values[..., 2]))


def cells_in_region(glyphs, colours, x0, x1, y0, y1, cols, rows, cell_aspect=0.5):
    half_cols = cols / 2
    half_rows = rows / 2
    scale = min(half_cols * cell_aspect, half_rows) * 0.86
    for row in range(rows):
        ny = (row - half_rows) / scale
        if not y0 <= ny <= y1:
            continue
        for col in range(cols):
            nx = (col - half_cols) * cell_aspect / scale
            if x0 <= nx <= x1:
                yield str(glyphs[row, col]), colours[row, col].astype(int)


@pytest.mark.parametrize("cols,rows", [(1, 1), (2, 3), (56, 24), (120, 40), (200, 60)])
def test_contract_shapes_and_dtypes(monkeypatch, cols, rows):
    float_colours = capture_float_colours(monkeypatch, sparky)
    glyphs, colours = frame("idle", cols=cols, rows=rows)

    assert isinstance(glyphs, np.ndarray)
    assert isinstance(colours, np.ndarray)
    assert glyphs.shape == (rows, cols)
    assert glyphs.dtype == np.dtype("<U1")
    assert colours.shape == (rows, cols, 3)
    assert colours.dtype == np.dtype("uint8")
    assert float_colours
    assert np.isfinite(float_colours[-1]).all()
    assert (float_colours[-1] >= 0.5).all()
    assert (float_colours[-1] <= 255.5).all()


@pytest.mark.parametrize("aspect", [0.4, 0.5, 0.56, 1.0])
def test_contract_respects_cell_aspect(aspect):
    glyphs, colours = frame("thinking", cols=90, rows=34, cell_aspect=aspect)
    other = frame("thinking", cols=90, rows=34, cell_aspect=aspect * 1.1)

    assert glyphs.shape == (34, 90)
    assert colours.shape == (34, 90, 3)
    assert np.count_nonzero(glyphs != " ") > 100
    assert not np.array_equal(glyphs, other[0]) or not np.array_equal(colours, other[1])


@pytest.mark.parametrize("cols,rows", [(1, 1), (2, 1), (1, 2)])
@pytest.mark.parametrize("cell_aspect", [0.01, 10.0])
@pytest.mark.parametrize("speech_level", [0.0, 0.01, 1.0])
def test_render_stays_finite_at_edge_inputs(
    monkeypatch, cols, rows, cell_aspect, speech_level,
):
    float_colours = capture_float_colours(monkeypatch, sparky)
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        glyphs, colours = frame(
            "idle", cols=cols, rows=rows, cell_aspect=cell_aspect,
            speech_level=speech_level,
        )
    assert glyphs.shape == (rows, cols)
    assert colours.shape == (rows, cols, 3)
    assert float_colours
    assert np.isfinite(float_colours[-1]).all()


def test_speech_envelope_fields_scale_with_talk_blend():
    full = sparky._speech(1.3, "idle", 1.0)
    half = sparky._speech(1.3, "idle", 0.5)
    assert half[0] == pytest.approx(full[0] * 0.5)
    assert half[1] == pytest.approx(full[1] * 0.5)
    assert half[2] == pytest.approx(full[2] * 0.5)
    assert half[3] == pytest.approx(full[3])


def test_speech_envelope_respects_phrase_gate_and_blend():
    quiet = sparky._speech(2.3, "idle", 1.0)[0]
    active = sparky._speech(0.0, "idle", 1.0)[0]
    assert quiet < 0.1
    assert active > 0.1
    assert sparky._speech(0.0, "idle", 0.01)[0] < active * 0.05


def test_thinking_orb_drifts_match_the_typescript_geometry():
    assert sparky._THOUGHT_ORB_DRIFTS[1] == pytest.approx((0.03, 0.025))


@pytest.mark.parametrize("phase", PHASE_ORDER)
def test_determinism(phase):
    args = dict(t=3.7, cols=96, rows=36, speech_level=0.65)
    first = frame(phase, **args)
    second = frame(phase, **args)

    assert np.array_equal(first[0], second[0])
    assert np.array_equal(first[1], second[1])


@pytest.mark.parametrize("phase", PHASE_ORDER)
def test_all_phases_render(phase):
    glyphs, colours = frame(phase)

    assert np.any(glyphs != " ")
    assert np.any(colours != 0)


def test_sleeping_is_dimmer_than_excited():
    _, sleeping = frame("sleeping", t=2.0)
    _, excited = frame("excited", t=2.0)

    assert mean_brightness(sleeping) < mean_brightness(excited)


def test_overheating_is_redder_than_idle():
    _, overheating = frame("overheating", t=2.0)
    _, idle = frame("idle", t=2.0)

    assert red_blue_difference(overheating) > red_blue_difference(idle)


def test_at_least_six_phases_have_pairwise_distinct_frames():
    frames = {phase: frame(phase, t=2.2, cols=96, rows=36) for phase in PHASE_ORDER}
    distinct = 0
    for phase, (glyphs, colours) in frames.items():
        if all(
            not np.array_equal(glyphs, frames[other][0])
            or not np.array_equal(colours, frames[other][1])
            for other in PHASE_ORDER
            if other != phase
        ):
            distinct += 1

    assert distinct >= 6


@pytest.mark.parametrize("phase", PHASE_ORDER)
def test_speech_changes_frames_because_sparky_has_a_mouth(phase):
    silent = frame(phase, t=1.3, cols=72, rows=30, speech_level=0.0)
    talking = frame(phase, t=1.3, cols=72, rows=30, speech_level=0.8)

    assert not np.array_equal(silent[0], talking[0]) or not np.array_equal(silent[1], talking[1])
    assert np.array_equal(talking[0], frame(phase, t=1.3, cols=72, rows=30, speech_level=0.8)[0])


def test_excited_smile_glows_warm_orange():
    cols, rows = 160, 80
    glyphs, colours = frame("excited", cols=cols, rows=rows, t=4.2)

    warm = [
        colour
        for glyph, colour in cells_in_region(
            glyphs, colours, -0.08, 0.08, 0.35, 0.54, cols, rows
        )
        if colour[0] > 200 and colour[0] > colour[2] * 1.35
    ]
    assert warm, "Excited beaming smile should glow warm electric orange"


def test_overheating_renders_cyan_sweat_drops():
    cols, rows = 160, 80
    glyphs, colours = frame("overheating", cols=cols, rows=rows, t=0.7)

    cyan = [
        (glyph, colour)
        for glyph, colour in cells_in_region(
            glyphs, colours, -0.66, -0.42, -0.46, -0.18, cols, rows
        )
        if colour[2] > 220 and colour[1] > 180 and colour[2] > colour[0] * 1.4
    ]
    assert cyan, "Overheating should render dripping cyan-blue sweat droplets"
    assert any(glyph in {"*", "|", "0"} for glyph, _ in cyan)


def test_affection_renders_curved_smiling_squint_eyes():
    cols, rows = 160, 80
    glyphs, _ = frame("affection", cols=cols, rows=rows, t=2.0)

    arcs = [
        glyph
        for glyph, _ in cells_in_region(
            glyphs, np.zeros_like(glyphs, dtype="uint8"), 0.245, 0.305, -0.18, -0.06, cols, rows
        )
        if glyph == "^"
    ]
    assert arcs, "Affection should render warm curved smiling-squint eyes"


def test_melancholy_renders_shimmering_teardrops():
    cols, rows = 160, 80
    glyphs, colours = frame("melancholy", cols=cols, rows=rows, t=1.0)

    tears = [
        (glyph, colour)
        for glyph, colour in cells_in_region(
            glyphs, colours, 0.38, 0.44, 0.02, 0.4, cols, rows
        )
        if colour[2] > 210 and glyph in {"o", "*"}
    ]
    assert tears, "Melancholy should render shimmering silver-cyan stardust teardrops"


def test_theme_colours_tint_iris_and_ear_node():
    cols, rows = 160, 80
    glyphs, colours = frame("idle", cols=cols, rows=rows, t=4.2, theme=AURORA)
    assert np.any(glyphs != " ")

    iris = list(cells_in_region(glyphs, colours, 0.34, 0.38, -0.13, -0.07, cols, rows))
    ear = list(cells_in_region(glyphs, colours, 0.82, 0.86, -0.03, 0.03, cols, rows))

    assert any(colour[1] > colour[0] for _, colour in iris)
    assert any(colour[0] > colour[1] for _, colour in ear)


@pytest.mark.parametrize("phase", PHASE_ORDER)
def test_talking_animations_visibly_modulate_frames(phase):
    active_time = next(
        (
            t
            for t in (0.2 + 0.1 * step for step in range(58))
            if math.sin(t * 2.6) > 0.2
        ),
        0.6,
    )
    quiet = frame(phase, t=active_time, speech_level=0.0)
    talking = frame(phase, t=active_time, speech_level=1.0)

    assert not np.array_equal(quiet[0], talking[0]) or not np.array_equal(quiet[1], talking[1])
