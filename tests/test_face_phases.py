"""Tests for faraday_ops.face_phases — phase params, mood mapping, persona."""
from __future__ import annotations

from faraday_ops.face_phases import (
    MOOD_PHASE_MAP,
    PHASE_MOODS,
    PHASE_ORDER,
    PHASE_PARAMS,
    PHASE_META,
    PERSONA_ORDER,
)


class TestPhaseOrder:
    def test_all_eight_phases_present(self):
        assert len(PHASE_ORDER) == 8

    def test_no_duplicates(self):
        assert len(set(PHASE_ORDER)) == 8

    def test_expected_phases_in_order(self):
        expected = ["idle", "thinking", "wonder", "affection", "excited", "melancholy", "overheating", "sleeping"]
        assert PHASE_ORDER == expected


class TestPhaseMeta:
    def test_meta_matches_phases(self):
        assert set(PHASE_META.keys()) == set(PHASE_ORDER)

    def test_each_meta_has_required_fields(self):
        for phase in PHASE_ORDER:
            meta = PHASE_META[phase]
            assert hasattr(meta, "id")
            assert hasattr(meta, "label")
            assert hasattr(meta, "subtitle")
            assert hasattr(meta, "sparky_subtitle")
            assert hasattr(meta, "vesper_subtitle")
            assert hasattr(meta, "glyph_ramp")
            assert hasattr(meta, "accent_hex")

    def test_glyph_ramps_are_non_empty(self):
        for phase in PHASE_ORDER:
            assert len(PHASE_META[phase].glyph_ramp) > 0


class TestPhaseParams:
    def test_params_for_all_phases(self):
        assert set(PHASE_PARAMS.keys()) == set(PHASE_ORDER)

    def test_each_phase_has_20_scalar_fields(self):
        expected = {
            "eyelid_openness", "brow_furrow", "pupil_radius", "swirl_speed",
            "swirl_twist", "turbulence", "breath_rate", "breath_amp",
            "ring_resonance", "flare_intensity", "sparkle_rate", "tremor",
            "luminance", "gaze_wander_amp", "gaze_wander_speed",
            "smile_curve", "mouth_openness", "cheek_glow", "idle_calm",
            "wonder_weight", "affection_weight", "melancholy_weight",
        }
        for phase in PHASE_ORDER:
            params = PHASE_PARAMS[phase]
            actual = {k for k in vars(params) if k != "palette"}
            assert actual == expected, f"{phase}: missing={expected - actual}, extra={actual - expected}"

    def test_palette_present_for_each_phase(self):
        for phase in PHASE_ORDER:
            params = PHASE_PARAMS[phase]
            assert hasattr(params.palette, "bg")
            assert hasattr(params.palette, "outer_nebula")
            assert hasattr(params.palette, "mid_swirl")
            assert hasattr(params.palette, "iris")
            assert hasattr(params.palette, "core")
            assert hasattr(params.palette, "catchlight")
            assert hasattr(params.palette, "lid_tint")

    def test_eyelid_openness_bounds(self):
        for phase in PHASE_ORDER:
            val = PHASE_PARAMS[phase].eyelid_openness
            assert 0.0 <= val <= 1.05, f"{phase}: eyelid_openness={val}"

    def test_pupil_radius_bounds(self):
        for phase in PHASE_ORDER:
            val = PHASE_PARAMS[phase].pupil_radius
            assert 0.0 < val <= 0.3, f"{phase}: pupil_radius={val}"


class TestMoodPhaseMap:
    def test_all_helix_moods_mapped(self):
        helix_moods = {"idle", "listening", "thinking", "working", "speaking", "pleased", "concerned", "alert", "sleeping"}
        assert set(MOOD_PHASE_MAP.keys()) == helix_moods

    def test_all_values_are_valid_phases(self):
        for mood, phase in MOOD_PHASE_MAP.items():
            assert phase in PHASE_ORDER, f"mood {mood} maps to unknown phase {phase}"

    def test_phase_moods_coverage(self):
        """Every phase that has moods mapped should list them."""
        for phase in PHASE_ORDER:
            if phase in ("idle", "thinking", "affection", "excited", "melancholy", "overheating", "sleeping"):
                assert len(PHASE_MOODS[phase]) > 0

    def test_wonder_maps_from_listening(self):
        """Wonder is mapped from listening per the face spec."""
        assert "listening" in PHASE_MOODS["wonder"]

    def test_affection_maps_from_speaking(self):
        assert "speaking" in PHASE_MOODS["affection"]


class TestPersonaOrder:
    def test_three_personas(self):
        assert len(PERSONA_ORDER) == 3

    def test_expected_order(self):
        assert PERSONA_ORDER == ["nebula", "sparky", "vesper"]
