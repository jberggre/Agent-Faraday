"""Tests for faraday_ops.face_satellites — satellite computation."""
from __future__ import annotations

import math

from faraday_ops.face_satellites import (
    MAX_SATELLITES,
    SatelliteState,
    compute_satellites,
    compute_satellite_interaction,
)


class TestComputeSatellites:
    def test_zero_count_returns_empty(self):
        assert compute_satellites(0.0, 0, "idle") == []

    def test_negative_count_returns_empty(self):
        assert compute_satellites(0.0, -1, "idle") == []

    def test_max_saturated_at_five(self):
        result = compute_satellites(1.0, 20, "idle")
        assert len(result) == MAX_SATELLITES

    def test_count_one(self):
        result = compute_satellites(0.0, 1, "idle")
        assert len(result) == 1
        sat = result[0]
        assert isinstance(sat, SatelliteState)
        assert sat.id == 0

    def test_count_three_kinds_cycle(self):
        result = compute_satellites(0.0, 3, "idle")
        kinds = [s.kind for s in result]
        assert kinds == ["moon", "ringed", "probe"]

    def test_positions_are_finite(self):
        result = compute_satellites(100.0, 5, "thinking")
        for sat in result:
            assert math.isfinite(sat.x)
            assert math.isfinite(sat.y)
            assert math.isfinite(sat.z)

    def test_trail_has_five_points(self):
        result = compute_satellites(1.0, 2, "idle")
        for sat in result:
            assert len(sat.trail) == 5

    def test_z_between_minus_one_and_one(self):
        result = compute_satellites(42.0, 5, "excited")
        for sat in result:
            assert -1.0 <= sat.z <= 1.0

    def test_different_times_give_different_positions(self):
        r1 = compute_satellites(0.0, 3, "idle")
        r2 = compute_satellites(10.0, 3, "idle")
        # At least one satellite should have moved
        assert any(s1.x != s2.x for s1, s2 in zip(r1, r2))


class TestComputeSatelliteInteraction:
    def test_no_satellites_returns_none(self):
        assert compute_satellite_interaction(0.0, [], "idle") is None

    def test_sleeping_returns_none(self):
        sat = SatelliteState(
            id=0, kind="moon", x=0.5, y=0.3, z=0.1,
            vx=0.1, vy=0.2, radius=0.6, angle=0.0,
            base_color=(140, 200, 255), highlight_color=(200, 230, 255),
        )
        result = compute_satellite_interaction(0.0, [sat], "sleeping")
        assert result is None

    def test_returns_interaction_when_satellites_present(self):
        sat = SatelliteState(
            id=0, kind="moon", x=0.5, y=0.3, z=0.1,
            vx=0.1, vy=0.2, radius=0.6, angle=0.0,
            base_color=(140, 200, 255), highlight_color=(200, 230, 255),
        )
        # At time 0.75 (within the 1.5s focus window of the 8s cycle)
        result = compute_satellite_interaction(0.75, [sat], "idle")
        assert result is not None
        assert result.focused_index == 0
        assert 0.0 < result.focus_strength <= 1.0

    def test_focus_strength_increases_within_window(self):
        sat = SatelliteState(
            id=0, kind="moon", x=0.5, y=0.3, z=0.1,
            vx=0.1, vy=0.2, radius=0.6, angle=0.0,
            base_color=(140, 200, 255), highlight_color=(200, 230, 255),
        )
        early = compute_satellite_interaction(0.3, [sat], "idle")
        late = compute_satellite_interaction(1.2, [sat], "idle")
        if early and late:
            assert late.focus_strength >= early.focus_strength
