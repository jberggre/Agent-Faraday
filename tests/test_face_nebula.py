import math
import warnings
from dataclasses import replace

import numpy as np
import pytest

from faraday_ops import face_nebula
from faraday_ops.face_palettes import DEFAULT_PALETTE_ID, resolve_avatar_theme
from faraday_ops.face_phases import PHASE_META, PHASE_ORDER, PHASE_PARAMS

THEME = resolve_avatar_theme(DEFAULT_PALETTE_ID)


engine = face_nebula
render = engine.render


def render_phase(phase, *, t=4.2, cols=56, rows=24, speech_level=0.0, params=None):
    return render(
        PHASE_PARAMS[phase] if params is None else params,
        t=t,
        cols=cols,
        rows=rows,
        theme=THEME,
        speech_level=speech_level,
    )


def grid_index(nx, ny, cols, rows, cell_aspect=0.5):
    scale = min(cols / 2 * cell_aspect, rows / 2) * 0.86
    col = int(round(cols / 2 + nx * scale / cell_aspect))
    row = int(round(rows / 2 + ny * scale))
    return min(max(col, 0), cols - 1), min(max(row, 0), rows - 1)


def capture_float_colours(monkeypatch, target):
    arrays = []
    original_floor = np.floor

    def record(value):
        array = np.asarray(value)
        if array.ndim == 3 and array.shape[-1] == 3:
            arrays.append(array.copy())
        return original_floor(value)

    monkeypatch.setattr(target.np, "floor", record)
    return arrays


@pytest.mark.parametrize("cols,rows", [(1, 1), (9, 7), (56, 24), (200, 60)])
def test_contract_dtypes_and_shapes(cols, rows):
    glyphs, colours = render_phase("idle", cols=cols, rows=rows)
    assert isinstance(glyphs, np.ndarray)
    assert isinstance(colours, np.ndarray)
    assert glyphs.dtype == np.dtype("<U1")
    assert colours.dtype == np.dtype(np.uint8)
    assert glyphs.shape == (rows, cols)
    assert colours.shape == (rows, cols, 3)


def test_deterministic_and_independent_of_global_random_state():
    state = np.random.get_state()
    try:
        expected = render_phase("wonder", t=2.75, cols=64, rows=28)
        np.random.seed(1)
        first = render_phase("wonder", t=2.75, cols=64, rows=28)
        np.random.seed(9876)
        second = render_phase("wonder", t=2.75, cols=64, rows=28)
    finally:
        np.random.set_state(state)
    for glyphs, colours in (first, second):
        np.testing.assert_array_equal(glyphs, expected[0])
        np.testing.assert_array_equal(colours, expected[1])


@pytest.mark.parametrize("phase", PHASE_ORDER)
def test_all_eight_phases_render_nonempty(monkeypatch, phase):
    float_colours = capture_float_colours(monkeypatch, engine)
    glyphs, colours = render_phase(phase, cols=72, rows=30)
    assert np.any(glyphs != " ")
    assert colours.max() > 0
    assert float_colours
    assert np.isfinite(float_colours[-1]).all()
    assert (float_colours[-1] >= 0.5).all()
    assert (float_colours[-1] <= 255.5).all()


def test_sleeping_is_dimmer_than_excited():
    _, sleeping = render_phase("sleeping", cols=80, rows=32)
    _, excited = render_phase("excited", cols=80, rows=32)
    assert sleeping.mean() < excited.mean()


def test_overheating_is_redder_than_idle():
    _, overheating = render_phase("overheating", cols=80, rows=32)
    _, idle = render_phase("idle", cols=80, rows=32)
    def redness(frame):
        return frame[..., 0].mean() - frame[..., 2].mean()

    assert redness(overheating) > redness(idle)


def test_at_least_six_phases_produce_distinct_frames():
    frames = set()
    for phase in PHASE_ORDER:
        glyphs, colours = render_phase(phase, cols=64, rows=28)
        frames.add((glyphs.tobytes(), colours.tobytes()))
    assert len(frames) >= 6


def active_speech_time(phase):
    for step in range(2, 61):
        t = step / 10
        if engine._speech_envelope(t, phase, 1.0).level > 0.28:
            return t
    raise AssertionError(f"no active speech time for {phase}")


@pytest.mark.parametrize("phase", PHASE_ORDER)
def test_speech_level_modulates_phase_frames(phase):
    t = active_speech_time(phase)
    silent = render_phase(phase, t=t, cols=56, rows=24)
    talking = render_phase(phase, t=t, cols=56, rows=24, speech_level=0.8)
    assert not np.array_equal(silent[0], talking[0]) or not np.array_equal(silent[1], talking[1])


def test_speech_level_reaches_the_envelope_as_talk_blend(monkeypatch):
    blends = []
    original = engine._speech_envelope

    def spy(time, phase, talk_blend):
        blends.append(talk_blend)
        return original(time, phase, talk_blend)

    monkeypatch.setattr(engine, "_speech_envelope", spy)
    render_phase("idle", t=3.7, cols=56, rows=24, speech_level=0.01)
    assert blends == [0.01]


def test_speech_envelope_fields_scale_with_talk_blend():
    full = engine._speech_envelope(1.3, "idle", 1.0)
    half = engine._speech_envelope(1.3, "idle", 0.5)
    assert half.level == pytest.approx(full.level * 0.5)
    assert half.syllable == pytest.approx(full.syllable * 0.5)
    assert half.vowel_width == pytest.approx(full.vowel_width * 0.5)
    assert half.cadence_phase == pytest.approx(full.cadence_phase)


def test_render_uses_the_envelope_level_instead_of_the_raw_argument(monkeypatch):
    t = active_speech_time("idle")

    def silent_envelope(time, phase, talk_blend):
        return face_nebula.SpeechState(0.0, 0.0, 0.0, 0.0)

    monkeypatch.setattr(engine, "_speech_envelope", silent_envelope)
    talking = render_phase("idle", t=t, cols=56, rows=24, speech_level=1.0)
    silent = render_phase("idle", t=t, cols=56, rows=24)
    np.testing.assert_array_equal(talking[0], silent[0])
    np.testing.assert_array_equal(talking[1], silent[1])


def test_mouth_and_cheek_knobs_do_not_affect_nebula():
    base = PHASE_PARAMS["affection"]
    altered = replace(base, mouth_openness=0.9, cheek_glow=1.0)
    original = render_phase("affection", t=2.0, params=base)
    changed = render_phase("affection", t=2.0, params=altered)
    np.testing.assert_array_equal(original[0], changed[0])
    np.testing.assert_array_equal(original[1], changed[1])


def test_default_speech_level_matches_silent_frame():
    silent = render_phase("idle", t=3.1, cols=56, rows=24)
    default = render(
        PHASE_PARAMS["idle"], t=3.1, cols=56, rows=24, theme=THEME,
    )
    np.testing.assert_array_equal(silent[0], default[0])
    np.testing.assert_array_equal(silent[1], default[1])


def test_reference_zones_match_gods_eye_palette():
    cols, rows = 72, 32
    glyphs, colours = render_phase("idle", cols=cols, rows=rows)

    def sample(nx, ny):
        col, row = grid_index(nx, ny, cols, rows)
        return glyphs[row, col], colours[row, col]

    outer = sample(0.95, 0.0)[1]
    middle = sample(0.55, 0.0)[1]
    inner = sample(0.24, 0.0)[1]
    star = sample(0.0, 0.0)[1]
    assert outer[2] > outer[0] * 1.4
    assert middle[0] > middle[2] * 1.4
    assert inner[2] > inner[0] * 1.15
    assert star[0] > 220 and star[1] > 220 and star[2] > 200


def test_stars_do_not_appear_inside_the_central_cavity():
    params = replace(PHASE_PARAMS["idle"], luminance=0.0)
    glyphs, _ = render(params, t=0.7, cols=120, rows=48, theme=THEME)
    assert glyphs[19, 70] == " "


def test_nonpositive_cell_aspect_has_no_invalid_arithmetic():
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        zero = render_phase("idle", t=1.0, cols=40, rows=16, params=None)
        zero_aspect = render(
            PHASE_PARAMS["idle"], t=1.0, cols=40, rows=16,
            theme=THEME, cell_aspect=0.0,
        )
        negative_aspect = render(
            PHASE_PARAMS["idle"], t=1.0, cols=40, rows=16,
            theme=THEME, cell_aspect=-1.0,
        )
    assert zero_aspect[0].shape == zero[0].shape
    np.testing.assert_array_equal(zero_aspect[0], negative_aspect[0])
    np.testing.assert_array_equal(zero_aspect[1], negative_aspect[1])


def test_zero_breath_scale_has_no_invalid_arithmetic():
    params = replace(PHASE_PARAMS["idle"], breath_rate=1.0, breath_amp=1.0)
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        render(params, t=3.0 * math.pi / 2.0, cols=40, rows=16, theme=THEME)


def test_zero_pupil_radius_during_speech_has_no_invalid_arithmetic():
    params = replace(PHASE_PARAMS["idle"], pupil_radius=0.0)
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        render(params, t=5.17, cols=72, rows=30, theme=THEME, speech_level=1.0)


@pytest.mark.parametrize("phase", PHASE_ORDER)
@pytest.mark.parametrize("cols,rows", [(1, 1), (2, 1), (1, 2)])
@pytest.mark.parametrize("cell_aspect", [0.01, 10.0])
@pytest.mark.parametrize("speech_level", [0.0, 0.01, 1.0])
def test_render_stays_finite_at_edge_inputs(
    monkeypatch, phase, cols, rows, cell_aspect, speech_level,
):
    float_colours = capture_float_colours(monkeypatch, engine)
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        glyphs, colours = render(
            PHASE_PARAMS[phase], t=4.2, cols=cols, rows=rows, theme=THEME,
            speech_level=speech_level, cell_aspect=cell_aspect,
        )
    assert glyphs.shape == (rows, cols)
    assert glyphs.dtype == np.dtype("<U1")
    assert colours.shape == (rows, cols, 3)
    assert colours.dtype == np.dtype(np.uint8)
    assert float_colours
    assert np.isfinite(float_colours[-1]).all()


def test_former_star_locations_render_warm_gas():
    cols, rows = 72, 32
    glyphs, colours = render_phase("idle", cols=cols, rows=rows)
    for nx, ny in ((0.44, -0.16), (-0.62, 0.04)):
        col, row = grid_index(nx, ny, cols, rows)
        assert glyphs[row, col] != "+"
        assert colours[row, col, 0] > colours[row, col, 2]


def test_cooling_mist_beats_voice_wave_for_glyph():
    params = replace(PHASE_PARAMS["overheating"], gaze_wander_amp=1.0)
    glyphs, _ = render(
        params, t=0.55, cols=120, rows=48, theme=THEME, speech_level=1.0,
    )
    assert glyphs[26, 92] == "o"


def test_background_star_beats_feature_glyph_in_faint_field():
    params = replace(PHASE_PARAMS["wonder"], luminance=0.0)
    glyphs, _ = render(params, t=0.7, cols=120, rows=48, theme=THEME, speech_level=1.0)
    assert glyphs[31, 29] == "."


def test_eyelid_geometry_separates_sleeping_excited_and_overheating():
    bounds = engine._eyelid_bounds
    sleep = bounds(0.0, PHASE_PARAMS["sleeping"].eyelid_openness, PHASE_PARAMS["sleeping"].brow_furrow, 0.0)
    excited = bounds(0.0, PHASE_PARAMS["excited"].eyelid_openness, PHASE_PARAMS["excited"].brow_furrow, 0.0)
    hot_center = bounds(0.0, PHASE_PARAMS["overheating"].eyelid_openness, PHASE_PARAMS["overheating"].brow_furrow, 0.0)
    hot_outer = bounds(0.55, PHASE_PARAMS["overheating"].eyelid_openness, PHASE_PARAMS["overheating"].brow_furrow, 0.0)
    assert excited[1] - excited[0] > (sleep[1] - sleep[0]) * 3
    assert hot_center[0] < hot_outer[0]


def test_speech_envelope_is_bounded_and_mood_appropriate():
    assert engine._speech_envelope(1.0, "idle", 0.0).level == 0
    sleep_peak = 0.0
    excited_peak = 0.0
    for t in np.arange(0.0, 8.0, 0.08):
        sleep = engine._speech_envelope(float(t), "sleeping", 1.0)
        excited = engine._speech_envelope(float(t), "excited", 1.0)
        assert 0 <= sleep.level <= 1 and 0 <= excited.level <= 1
        sleep_peak = max(sleep_peak, sleep.level)
        excited_peak = max(excited_peak, excited.level)
    assert excited_peak > sleep_peak * 1.6


def test_autonomous_gaze_and_blink_are_bounded():
    for phase in PHASE_ORDER:
        for t in np.arange(0.0, 12.0, 0.37):
            gaze_x, gaze_y = engine._autonomous_gaze(float(t), PHASE_PARAMS[phase])
            blink = engine._blink_factor(float(t), phase)
            assert abs(gaze_x) < 0.3 and abs(gaze_y) < 0.3
            assert 0.0 <= blink <= 1.0


def test_phase_parameters_keep_distinct_signatures():
    assert (
        PHASE_PARAMS["excited"].eyelid_openness
        > PHASE_PARAMS["idle"].eyelid_openness
        > PHASE_PARAMS["thinking"].eyelid_openness
    )
    assert PHASE_PARAMS["thinking"].ring_resonance > 0.8
    assert PHASE_PARAMS["idle"].ring_resonance == 0
    assert PHASE_PARAMS["excited"].smile_curve > 0.9
    assert 0 < PHASE_PARAMS["idle"].smile_curve < 0.25
    assert PHASE_PARAMS["thinking"].smile_curve < 0.05
    assert PHASE_PARAMS["idle"].swirl_speed < PHASE_PARAMS["thinking"].swirl_speed * 0.4
    assert PHASE_PARAMS["idle"].swirl_twist < PHASE_PARAMS["thinking"].swirl_twist * 0.25

    frames = {
        phase: render_phase(phase, t=3.3, cols=64, rows=28)
        for phase in ("idle", "thinking", "excited")
    }
    signatures = {
        (glyphs.tobytes(), colours.tobytes()) for glyphs, colours in frames.values()
    }
    assert len(signatures) == 3


@pytest.mark.parametrize("phase", PHASE_ORDER)
def test_glyphs_use_the_phase_ramp(phase):
    glyphs, _ = render_phase(phase, cols=64, rows=28)
    allowed = set(PHASE_META[phase].glyph_ramp) | set(" @-+|:*o0~.=·")
    assert set(np.unique(glyphs)) <= allowed
