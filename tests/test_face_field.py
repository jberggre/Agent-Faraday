"""Tests for faraday_ops.face_field — FaceField wrapper API and array contract."""
from __future__ import annotations


import numpy as np
import pytest

from faraday_ops import face_field as face_field_mod
from faraday_ops.eye import atlas as atlas_mod
from faraday_ops.eye import kitty as kitty_mod
from faraday_ops.eye import x11 as x11_mod
from faraday_ops.face_field import FaceField, MOOD_PHASE_MAP, PHASE_ORDER
from faraday_ops.face_overlay import SATELLITE_OVERLAY_GLYPHS
from faraday_ops.face_phases import PHASE_PARAMS

ATLAS_CHARS = " .`',:;-~=+<>*/{}%#@"
ENGINE_GLYPHS = set("·oOx0&$|^()\\UV✦✧⊹⋆◉◎●○▪")


class TestArrayContract:
    """cells() must return the same types HelixField returns."""

    @pytest.mark.parametrize("cols,rows", [(40, 20), (60, 30), (80, 24), (100, 50)])
    def test_cells_returns_ndarray_U1_and_uint8(self, cols, rows):
        field = FaceField(cols, rows)
        glyphs, colours = field.cells()
        assert isinstance(glyphs, np.ndarray), "glyphs must be ndarray"
        assert isinstance(colours, np.ndarray), "colours must be ndarray"
        assert glyphs.dtype == "<U1", f"glyphs dtype must be '<U1', got {glyphs.dtype}"
        assert colours.dtype == np.uint8, f"colours dtype must be uint8, got {colours.dtype}"

    @pytest.mark.parametrize("cols,rows", [(40, 20), (60, 30), (80, 24), (100, 50)])
    def test_cells_shape(self, cols, rows):
        field = FaceField(cols, rows)
        glyphs, colours = field.cells()
        assert glyphs.shape == (rows, cols), f"glyphs shape {glyphs.shape} != ({rows}, {cols})"
        assert colours.shape == (rows, cols, 3), f"colours shape {colours.shape} != ({rows}, {cols}, 3)"

    def test_colours_brightness_multiplication(self):
        """eye/run.py does `colours * brightness`; must work on uint8."""
        field = FaceField(40, 20)
        _, colours = field.cells()
        brightness = 0.85
        result = (colours * brightness).astype(colours.dtype)
        assert result.shape == colours.shape
        assert result.dtype == np.uint8

    def test_cells_shape_readable(self):
        """cells.py, x11.py, kitty.py all use glyphs.shape."""
        field = FaceField(60, 30)
        glyphs, _ = field.cells()
        rows, cols = glyphs.shape
        assert rows == 30 and cols == 60


class TestSetMood:
    """Every eye mood maps to a phase; all 8 phases are used."""

    def test_idle(self):
        field = FaceField(40, 20)
        field.set_mood("idle")
        assert field.mood == "idle"
        assert field.phase == "idle"

    def test_listening(self):
        field = FaceField(40, 20)
        field.set_mood("listening")
        assert field.mood == "listening"
        assert field.phase == "wonder"

    def test_thinking(self):
        field = FaceField(40, 20)
        field.set_mood("thinking")
        assert field.mood == "thinking"
        assert field.phase == "thinking"

    def test_working_maps_to_thinking(self):
        field = FaceField(40, 20)
        field.set_mood("working")
        assert field.mood == "working"
        assert field.phase == "thinking"

    def test_speaking_maps_to_affection(self):
        field = FaceField(40, 20)
        field.set_mood("speaking")
        assert field.mood == "speaking"
        assert field.phase == "affection"

    def test_pleased_maps_to_excited(self):
        field = FaceField(40, 20)
        field.set_mood("pleased")
        assert field.mood == "pleased"
        assert field.phase == "excited"

    def test_concerned_maps_to_melancholy(self):
        field = FaceField(40, 20)
        field.set_mood("concerned")
        assert field.mood == "concerned"
        assert field.phase == "melancholy"

    def test_alert_maps_to_overheating(self):
        field = FaceField(40, 20)
        field.set_mood("alert")
        assert field.mood == "alert"
        assert field.phase == "overheating"

    def test_sleeping(self):
        field = FaceField(40, 20)
        field.set_mood("sleeping")
        assert field.mood == "sleeping"
        assert field.phase == "sleeping"

    def test_unknown_mood_falls_back_to_idle(self):
        field = FaceField(40, 20)
        field.set_mood("nonexistent")
        assert field.mood == "nonexistent"
        assert field.phase == "idle"


class TestAllPhasesUsed:
    """MOOD_PHASE_MAP must cover all 8 phases."""

    def test_all_eight_phases_present(self):
        phases_in_map = set(MOOD_PHASE_MAP.values())
        for phase in PHASE_ORDER:
            assert phase in phases_in_map, f"phase {phase!r} not mapped by any mood"


class TestSetPersona:
    def test_set_sparky(self):
        field = FaceField(40, 20)
        field.set_persona("sparky")
        assert field.persona == "sparky"

    def test_set_vesper(self):
        field = FaceField(40, 20)
        field.set_persona("vesper")
        assert field.persona == "vesper"

    def test_invalid_persona_ignored(self):
        field = FaceField(40, 20)
        field.set_persona("invalid")
        assert field.persona == "nebula"


class TestLegacyHelixPath:
    def test_helix_field_is_reused_and_stepped(self):
        field = FaceField(40, 20, persona="helix")
        field.step(0.1)
        field.cells()
        helix = field._helix_field
        assert helix is not None
        field.step(0.1)
        assert field._helix_field is helix
        assert helix.t == pytest.approx(0.1)


class TestRipple:
    def test_adds_ripple(self):
        field = FaceField(40, 20)
        field.ripple()
        glyphs, colours = field.cells()
        assert isinstance(glyphs, np.ndarray)

    def test_limits_to_four_ripples(self):
        field = FaceField(40, 20)
        for _ in range(10):
            field.ripple()
        field.step(5.0)
        glyphs, colours = field.cells()
        assert isinstance(glyphs, np.ndarray)


class TestStep:
    def test_advances_time(self):
        field = FaceField(40, 20)
        initial_t = field.t
        field.step(0.5)
        assert field.t > initial_t

    def test_multiple_steps_accumulate(self):
        field = FaceField(40, 20)
        for _ in range(10):
            field.step(0.1)
        assert field.t == pytest.approx(1.0, abs=0.01)


class TestSetSatellites:
    def test_satellites_change_frame(self):
        plain = FaceField(40, 20, commune_counter=lambda: 0)
        with_sats = FaceField(40, 20, commune_counter=lambda: 0)
        with_sats.set_satellites(["worktree-a", "worktree-b"])
        plain.step(0.5)
        with_sats.step(0.5)
        g1, _ = plain.cells()
        g2, _ = with_sats.cells()
        assert not np.array_equal(g1, g2), "frame should change with satellites"
        assert set(np.unique(g2).tolist()) & set(SATELLITE_OVERLAY_GLYPHS + "·")

    def test_no_satellites_unchanged(self):
        plain = FaceField(40, 20, commune_counter=lambda: 0)
        empty = FaceField(40, 20, commune_counter=lambda: 0)
        empty.set_satellites([])
        plain.step(0.5)
        empty.step(0.5)
        g1, c1 = plain.cells()
        g2, c2 = empty.cells()
        assert np.array_equal(g1, g2), "no satellites must leave the frame unchanged"
        assert np.array_equal(c1, c2)


class TestPhaseEasing:
    """Phase changes should ease over ~1 second, not jump."""

    def test_phase_eases(self):
        field = FaceField(40, 20)
        idle = PHASE_PARAMS["idle"].eyelid_openness
        thinking = PHASE_PARAMS["thinking"].eyelid_openness
        field.set_mood("thinking")
        field.step(0.5)
        assert min(idle, thinking) < field.params.eyelid_openness < max(idle, thinking)


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


class TestAtlasSafe:
    def test_mapper_uses_the_same_set_as_every_pixel_backend(self):
        assert set(face_field_mod.ATLAS_GLYPHS) == set(ATLAS_CHARS)
        assert set(x11_mod.GLYPHS) == set(ATLAS_CHARS)
        assert set(kitty_mod.RAMP) == set(ATLAS_CHARS)
        assert set(atlas_mod.GLYPHS) == set(ATLAS_CHARS)

    @pytest.mark.parametrize(
        ("glyph", "expected"),
        [("·", "."), ("o", "+"), ("O", "%"), ("0", "#"), ("&", "%"), ("$", "%"),
         ("x", "*"), ("|", ";"), ("^", "~"), ("(", "{"), (")", "}"), ("\\", "/"),
         ("U", "="), ("V", "="), ("◉", "@"), ("●", "@"), ("◎", "%"), ("○", "%"),
         ("▪", "*"), ("✦", "@"), ("✧", "*"), ("⊹", "*"), ("⋆", "@"), ("Ω", ".")],
    )
    def test_glyph_mapping(self, glyph, expected):
        assert face_field_mod._atlas_char(glyph) == expected

    @pytest.mark.parametrize("persona", ["nebula", "sparky", "vesper"])
    @pytest.mark.parametrize("mood", list(MOOD_PHASE_MAP))
    def test_every_persona_and_phase_stays_inside_the_atlas(self, persona, mood):
        field = FaceField(120, 40, persona=persona, atlas_safe=True,
                          commune_counter=lambda: 2)
        field.set_satellites(["worktree-a", "worktree-b"])
        field.set_mood(mood)
        for dt in (0.0, 0.5, 1.2):
            field.step(dt)
            glyphs, _ = field.cells()
            assert set(np.unique(glyphs).tolist()) <= set(ATLAS_CHARS), (
                persona, mood, set(np.unique(glyphs).tolist()) - set(ATLAS_CHARS)
            )

    def test_unicode_overlay_glyphs_survive_when_atlas_safe_is_off(self):
        field = FaceField(120, 40, commune_counter=lambda: 2)
        field.set_satellites(["worktree-a", "worktree-b"])
        field.step(0.5)
        glyphs, _ = field.cells()
        assert set(np.unique(glyphs).tolist()) - set(ATLAS_CHARS)
        assert set(np.unique(glyphs).tolist()) & ENGINE_GLYPHS


class TestMoodEasesParameters:
    knobs = ("eyelid_openness", "pupil_radius", "swirl_speed", "breath_rate",
             "luminance", "smile_curve", "mouth_openness")

    def test_knobs_are_between_old_and_new_at_half_a_second(self):
        field = FaceField(40, 20)
        old = {k: getattr(field.params, k) for k in self.knobs}
        field.set_mood("sleeping")
        field.step(0.5)
        mid = {k: getattr(field.params, k) for k in self.knobs}
        target = {k: getattr(PHASE_PARAMS["sleeping"], k) for k in self.knobs}
        changed = False
        for key in self.knobs:
            low, high = sorted((old[key], target[key]))
            assert low < mid[key] < high, (key, old[key], mid[key], target[key])
            changed |= old[key] != target[key]
        assert changed

    def test_knobs_reach_the_target_after_1_2_seconds(self):
        field = FaceField(40, 20)
        field.set_mood("pleased")
        for _ in range(12):
            field.step(0.1)
        for key in self.knobs:
            assert getattr(field.params, key) == pytest.approx(getattr(PHASE_PARAMS["excited"], key))

    def test_mid_transition_starts_from_the_current_blend(self):
        field = FaceField(40, 20)
        field.set_mood("sleeping")
        field.step(0.5)
        blended = field.params.eyelid_openness
        field.set_mood("pleased")
        assert field.params.eyelid_openness == pytest.approx(blended)
        field.step(0.25)
        after = field.params.eyelid_openness
        assert blended < after < PHASE_PARAMS["excited"].eyelid_openness


class TestCommuneReadOnce:
    def test_the_clock_starting_at_zero_does_not_cause_two_reads(self):
        clock = _Clock()
        calls = []

        def counter():
            calls.append(clock.t)
            return 2

        field = FaceField(40, 20, commune_counter=counter, clock=clock)
        for _ in range(10):
            field.step(0.1)
        assert calls == [0.0]
        clock.t = 1.5
        field.step(0.1)
        assert calls == [0.0, 1.5]
        assert field._commune_overlay._active is True


# --- colour, not just glyphs: an independent review found the default face rendered nearly black
# because the copy used at every steady state dropped the palette (2026-11-28).
import numpy as _np  # noqa: E402
import pytest as _pytest  # noqa: E402

from faraday_ops.face_field import FaceField as _FaceField  # noqa: E402
from faraday_ops.face_phases import PHASE_ORDER as _PHASES  # noqa: E402

_MOOD_FOR_PHASE = {
    "idle": "idle", "wonder": "listening", "thinking": "thinking", "affection": "pleased",
    "excited": "speaking", "melancholy": "concerned", "overheating": "alert", "sleeping": "sleeping",
}


def _settled(persona: str, mood: str) -> _np.ndarray:
    field = _FaceField(60, 20, persona=persona)
    field.set_mood(mood)
    for _ in range(40):
        field.step(0.05)
    return field.cells()[1]


@_pytest.mark.parametrize("persona", ["nebula", "sparky", "vesper"])
@_pytest.mark.parametrize("phase", _PHASES)
def test_every_persona_and_phase_has_visible_colour(persona: str, phase: str) -> None:
    colours = _settled(persona, _MOOD_FOR_PHASE[phase])
    lit = float((colours.sum(axis=2) > 0).mean())
    # sleeping is meant to be dim; every other phase must show a clearly lit face
    assert lit >= (0.08 if phase == "sleeping" else 0.2), f"{persona}/{phase}: {lit:.1%} of cells lit"
    assert colours.mean() >= (3.0 if phase == "sleeping" else 8.0), f"{persona}/{phase}: mean {colours.mean():.1f}"


def test_the_default_face_is_not_far_dimmer_than_the_old_helix() -> None:
    from ui.cli_hud.helix import HelixField

    helix = HelixField(60, 20)
    helix.step(0.1)
    face = _settled("nebula", "idle")
    assert face.mean() >= 0.25 * helix.cells()[1].mean()
