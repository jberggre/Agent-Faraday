"""Tests for the Vesper owl face engine (port of .nebula-src vesper.ts)."""
from __future__ import annotations

import hashlib
import math
import warnings
from dataclasses import replace

import numpy as np
import pytest

from faraday_ops import face_vesper
from faraday_ops.face_palettes import DEFAULT_PALETTE_ID, resolve_avatar_theme
from faraday_ops.face_phases import PHASE_META, PHASE_ORDER, PHASE_PARAMS

render = face_vesper.render

THEME = resolve_avatar_theme(DEFAULT_PALETTE_ID)


def _draw(
    phase: str = "idle",
    *,
    t: float = 4.2,
    cols: int = 64,
    rows: int = 24,
    speech_level: float = 0.0,
    params=None,
    cell_aspect: float = 0.5,
):
    return render(
        PHASE_PARAMS[phase] if params is None else params,
        t=t,
        cols=cols,
        rows=rows,
        theme=THEME,
        speech_level=speech_level,
        cell_aspect=cell_aspect,
    )


def _digest(glyphs: np.ndarray, colours: np.ndarray) -> str:
    return hashlib.sha256(glyphs.tobytes() + colours.tobytes()).hexdigest()


def _grid_index(x: float, y: float, cols: int, rows: int, aspect: float = 0.5) -> tuple[int, int]:
    scale = min(cols * aspect / 2, rows / 2) * 0.86
    col = int(round(cols / 2 + x * scale / aspect))
    row = int(round(rows / 2 + y * scale))
    return row, col


def _capture_float_colours(monkeypatch):
    arrays = []
    original_floor = np.floor

    def record(value):
        array = np.asarray(value)
        if array.ndim == 3 and array.shape[-1] == 3:
            arrays.append(array.copy())
        return original_floor(value)

    monkeypatch.setattr(face_vesper.np, "floor", record)
    return arrays


class TestContract:
    @pytest.mark.parametrize("cols,rows", [(1, 1), (3, 2), (40, 20), (120, 40), (200, 60)])
    def test_types_dtypes_and_shapes(self, cols, rows):
        glyphs, colours = _draw(cols=cols, rows=rows)

        assert isinstance(glyphs, np.ndarray)
        assert isinstance(colours, np.ndarray)
        assert glyphs.dtype == np.dtype("<U1")
        assert colours.dtype == np.dtype("uint8")
        assert glyphs.shape == (rows, cols)
        assert colours.shape == (rows, cols, 3)

    def test_colours_are_bounded_and_glyphs_are_single_chars(self, monkeypatch):
        float_colours = _capture_float_colours(monkeypatch)
        glyphs, colours = _draw(cols=80, rows=30)
        assert colours.dtype == np.dtype(np.uint8)
        assert float_colours
        assert np.isfinite(float_colours[-1]).all()
        assert (float_colours[-1] >= 0.5).all()
        assert (float_colours[-1] <= 255.5).all()
        assert all(len(str(ch)) == 1 for ch in glyphs.ravel())

    def test_default_speech_level_matches_explicit_zero(self):
        assert _digest(*_draw()) == _digest(*_draw(speech_level=0.0))


def test_weak_cheek_glow_does_not_tint_plumage():
    base = PHASE_PARAMS["idle"]
    weak = _draw("idle", t=4.2, cols=120, rows=48, params=base)
    absent = _draw(
        "idle", t=4.2, cols=120, rows=48,
        params=replace(base, cheek_glow=0.0),
    )
    np.testing.assert_array_equal(weak[1][27, 40], absent[1][27, 40])


def test_sleeping_uses_sleeping_oscillators_without_thinking_leak():
    params = PHASE_PARAMS["sleeping"]
    t = 2.7
    state = face_vesper._derived_state(params, t, 1.0)
    gaze = face_vesper._gaze_for_phase(t, params, "sleeping")
    assert state[0] == "sleeping"
    assert state[1:3] == gaze
    assert state[3] == face_vesper._blink_for_phase(t, "sleeping")
    assert state[7] == t * (2.6 + face_vesper._SPEECH_RATES["sleeping"] * 0.32)


def test_speech_envelope_fields_scale_with_talk_blend():
    full = face_vesper._speech_envelope(1.3, "idle", 1.0)
    half = face_vesper._speech_envelope(1.3, "idle", 0.5)
    assert half[0] == pytest.approx(full[0] * 0.5)
    assert half[1] == pytest.approx(full[1] * 0.5)
    assert half[2] == pytest.approx(full[2] * 0.5)
    assert half[3] == pytest.approx(full[3])


def test_speech_envelope_phrase_gate_damps_level():
    params = PHASE_PARAMS["idle"]
    quiet = face_vesper._derived_state(params, 2.3, 1.0)[4]
    active = face_vesper._derived_state(params, 0.0, 1.0)[4]
    assert quiet < 0.1
    assert active > 0.1
    assert face_vesper._derived_state(params, 0.0, 0.01)[4] < active * 0.05


class TestDeterminism:
    def test_same_inputs_give_identical_arrays(self):
        first = _draw("excited", t=3.7, cols=90, rows=32, speech_level=0.6)
        second = _draw("excited", t=3.7, cols=90, rows=32, speech_level=0.6)
        assert np.array_equal(first[0], second[0])
        assert np.array_equal(first[1], second[1])

    def test_different_times_change_the_frame(self):
        assert _digest(*_draw(t=1.0)) != _digest(*_draw(t=2.0))


class TestPhaseExpressions:
    def test_all_eight_phases_render(self):
        for phase in PHASE_ORDER:
            glyphs, colours = _draw(phase, cols=80, rows=30)
            assert glyphs.shape == (30, 80)
            assert colours.shape == (30, 80, 3)
            assert int(np.count_nonzero(glyphs != " ")) > 10, phase

    def test_sleeping_is_dimmer_than_excited(self):
        _, sleeping = _draw("sleeping", cols=100, rows=36)
        _, excited = _draw("excited", cols=100, rows=36)
        assert float(sleeping.mean()) < float(excited.mean())

    def test_overheating_is_redder_than_idle(self):
        _, idle = _draw("idle", cols=100, rows=36)
        _, overheating = _draw("overheating", cols=100, rows=36)
        red_blue_idle = float(idle[:, :, 0].mean() - idle[:, :, 2].mean())
        red_blue_hot = float(overheating[:, :, 0].mean() - overheating[:, :, 2].mean())
        assert red_blue_hot > red_blue_idle

    def test_at_least_six_phases_are_pairwise_distinct(self):
        frames = {phase: _digest(*_draw(phase, cols=80, rows=30)) for phase in PHASE_ORDER}
        assert len(set(frames.values())) >= 6

    def test_speech_changes_frames_only_for_a_beaked_face(self):
        for phase in PHASE_ORDER:
            params = PHASE_PARAMS[phase]
            assert params.mouth_openness > 0, phase
            quiet = _draw(phase, params=params, t=1.3, speech_level=0.0)
            talking = _draw(phase, params=params, t=1.3, speech_level=0.85)
            assert _digest(*quiet) != _digest(*talking), phase

    def test_happy_eye_white_blend_is_per_cell(self, monkeypatch):
        original = face_vesper._blend
        amounts = []

        def spy(first, second, amount):
            if np.array_equal(np.asarray(second), face_vesper._STAR_WHITE):
                value = np.asarray(amount)
                if value.ndim == 0 and float(value) in (0.16, 0.32):
                    amounts.append(value)
                elif value.ndim in (1, 2) and set(np.unique(value)) <= {0.16, 0.32}:
                    amounts.append(value.copy())
            return original(first, second, amount)

        monkeypatch.setattr(face_vesper, "_blend", spy)
        _draw("affection", t=2.0, cols=80, rows=30)
        assert any(
            value.ndim >= 1 and 0.16 in value and 0.32 in value
            for value in amounts
        )

    def test_star_tint_is_per_cell(self, monkeypatch):
        original = face_vesper._blend
        tints = []

        def spy(first, second, amount):
            if np.ndim(amount) == 0 and float(amount) == 0.58:
                tints.append(np.asarray(first))
            return original(first, second, amount)

        monkeypatch.setattr(face_vesper, "_blend", spy)
        params = replace(
            PHASE_PARAMS["idle"], wonder_weight=1.0,
            smile_curve=0.95, idle_calm=0.0,
        )
        _draw("idle", params=params, t=2.2, cols=80, rows=30)
        assert any(
            tint.shape == (30, 80, 3)
            and np.any(tint[..., 2] > tint[..., 0])
            and np.any(tint[..., 0] > tint[..., 2])
            for tint in tints
        )

    def test_nonpositive_cell_aspect_has_no_invalid_arithmetic(self):
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            zero = _draw(t=1.0, cols=40, rows=16, cell_aspect=0.0)
            negative = _draw(t=1.0, cols=40, rows=16, cell_aspect=-1.0)
        np.testing.assert_array_equal(zero[0], negative[0])
        np.testing.assert_array_equal(zero[1], negative[1])

    def test_zero_breath_scale_does_not_raise(self):
        params = replace(
            PHASE_PARAMS["idle"], breath_rate=1.0, breath_amp=1.0,
        )
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            glyphs, colours = render(
                params, t=3.0 * math.pi / 2.0, cols=40, rows=16, theme=THEME,
            )
        assert glyphs.shape == (16, 40)
        assert colours.shape == (16, 40, 3)

    @pytest.mark.parametrize("phase", PHASE_ORDER)
    @pytest.mark.parametrize("cols,rows", [(1, 1), (2, 1), (1, 2)])
    @pytest.mark.parametrize("cell_aspect", [0.01, 10.0])
    @pytest.mark.parametrize("speech_level", [0.0, 0.01, 1.0])
    def test_render_stays_finite_at_edge_inputs(
        self, monkeypatch, phase, cols, rows, cell_aspect, speech_level,
    ):
        float_colours = _capture_float_colours(monkeypatch)
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            glyphs, colours = _draw(
                phase, t=4.2, cols=cols, rows=rows, cell_aspect=cell_aspect,
                speech_level=speech_level,
            )
        assert glyphs.shape == (rows, cols)
        assert glyphs.dtype == np.dtype("<U1")
        assert colours.shape == (rows, cols, 3)
        assert colours.dtype == np.dtype(np.uint8)
        assert float_colours
        assert np.isfinite(float_colours[-1]).all()

    def test_cell_aspect_changes_the_framing(self):
        assert _digest(*_draw(cell_aspect=0.5)) != _digest(*_draw(cell_aspect=0.8))


class TestTranslatedTypeScriptAssertions:
    def test_phase_definitions_translated(self):
        assert PHASE_ORDER == [
            "idle", "thinking", "wonder", "affection",
            "excited", "melancholy", "overheating", "sleeping",
        ]
        for phase in PHASE_ORDER:
            assert len(PHASE_META[phase].glyph_ramp) >= 8
            params = PHASE_PARAMS[phase]
            assert 0 < params.eyelid_openness <= 1
            assert 0.05 < params.pupil_radius < 0.4
            assert params.swirl_speed > 0

    def test_golden_diamond_beak_translated(self):
        glyphs, colours = _draw("idle", cols=64, rows=24)
        found = False
        for y in (0.08, 0.10, 0.12, 0.14, 0.16, 0.18, 0.20, 0.22, 0.25):
            row, col = _grid_index(0.0, y, 64, 24)
            r, g, b = (int(v) for v in colours[row, col])
            if r > 200 and g > 130 and r > b * 1.4 and glyphs[row, col] != " ":
                found = True
                break
        assert found, "Vesper should render a luminous golden diamond beak"

    def test_feathered_ear_tufts_translated(self):
        glyphs, colours = _draw("idle", cols=64, rows=24)
        found = False
        for x in (0.5, 0.54, 0.58, 0.62, 0.66, 0.7, 0.74, 0.8):
            row, col = _grid_index(x, -0.68, 64, 24)
            if glyphs[row, col] != " " and float(colours[row, col].mean()) > 20:
                found = True
                break
        assert found, "Vesper should render feathered ear tufts above the crown"

    def test_expanded_emotions_are_distinct_translated(self):
        wonder = _digest(*_draw("wonder", t=2.2, cols=60, rows=24))
        affection = _digest(*_draw("affection", t=2.2, cols=60, rows=24))
        melancholy = _digest(*_draw("melancholy", t=2.2, cols=60, rows=24))
        assert wonder != affection
        assert affection != melancholy
        assert wonder != melancholy

    def test_talking_differs_from_silent_translated(self):
        for phase in PHASE_ORDER:
            silent = _draw(phase, t=0.9, speech_level=0.0)
            talking = _draw(phase, t=0.9, speech_level=0.9)
            assert _digest(*silent) != _digest(*talking), phase

    def test_background_star_beats_feature_glyph_in_faint_field(self):
        params = replace(PHASE_PARAMS["idle"], luminance=0.0)
        glyphs, _ = _draw("idle", params=params, t=0.7, cols=120, rows=48, speech_level=1.0)
        assert glyphs[22, 11] == "."

    def test_gaze_and_blink_stay_bounded_translated(self):
        for phase in PHASE_ORDER:
            params = replace(PHASE_PARAMS[phase])
            for t in (0.0, 1.3, 4.2, 7.9):
                state = face_vesper._derived_state(params, t, 1.0)
                assert state[0] in PHASE_ORDER
                assert abs(state[1]) < 0.3 and abs(state[2]) < 0.3
                assert 0.0 <= state[3] <= 1.0
                assert 0.0 <= state[4] <= 1.0
                assert 0.0 <= state[5] <= 1.0
                assert abs(state[6]) <= 1.0
                glyphs, colours = _draw(phase, params=params, t=t, cols=64, rows=24)
                assert np.isfinite(colours).all()
                assert set(str(ch) for ch in np.unique(glyphs)).issubset(
                    set("".join(meta.glyph_ramp for meta in PHASE_META.values()))
                    | set(" .^/\\*+@o0V()~|-'")
                )
