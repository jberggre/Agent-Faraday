"""Tests for faraday_ops.face_overlay — CommuneCache, SatelliteOverlay, CommuneOverlay."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from faraday_ops import active_agents
from faraday_ops.face_overlay import (
    CommuneCache,
    CommuneOverlay,
    SatelliteOverlay,
)


class TestCommuneCache:
    """CommuneCache reads active_agents.count() at most once per second."""

    def test_initially_inactive(self):
        cache = CommuneCache()
        # With no registered agents, should be inactive
        active, count = cache.get(now=0.0)
        assert active is False
        assert count == 0

    def test_becomes_active_when_two_registered(self, tmp_path: Path):
        """Communing turns on when two entries are registered."""
        from faraday_ops import active_agents

        state_dir = tmp_path / "state"
        # Register one agent — should not trigger communing
        token1 = active_agents.register("copilot", state_dir=state_dir)
        cache = CommuneCache(state_dir=str(state_dir))
        active, count = cache.get(now=0.0)
        assert active is False

        # Register second agent — should trigger communing
        token2 = active_agents.register("antigravity", state_dir=state_dir)
        active, count = cache.get(now=1.1)
        assert active is True
        assert count >= 2

        # Release both — should go back to inactive
        active_agents.release(token1, state_dir=state_dir)
        active_agents.release(token2, state_dir=state_dir)
        active, count = cache.get(now=2.2)
        assert active is False

    def test_caches_for_ttl(self, monkeypatch):
        """A clock that starts at 0.0 must still cache the first read."""
        calls = []

        def count(*, state_dir=None):
            calls.append(state_dir)
            return 2

        monkeypatch.setattr(active_agents, "count", count)
        cache = CommuneCache()
        assert cache._last_time is None
        assert cache.get(now=0.0) == (True, 2)
        assert cache.get(now=0.5) == (True, 2)
        assert calls == [None]

    def test_refreshes_after_ttl(self, monkeypatch):
        """After TTL expires, the next call refreshes."""
        results = iter((0, 2))
        calls = []

        def count(*, state_dir=None):
            calls.append(state_dir)
            return next(results)

        monkeypatch.setattr(active_agents, "count", count)
        cache = CommuneCache()
        assert cache.get(now=0.0) == (False, 0)
        assert cache.get(now=1.0) == (False, 0)
        assert cache.get(now=2.0) == (True, 2)
        assert calls == [None, None]


class TestSatelliteOverlay:
    """SatelliteOverlay draws glyphs and colours for satellites."""

    def test_no_satellites_returns_unchanged(self):
        overlay = SatelliteOverlay()
        cols, rows = 40, 20
        glyphs = np.full((rows, cols), " ", dtype="<U1")
        colours = np.zeros((rows, cols, 3), dtype=np.uint8)
        result_g, result_c = overlay.render_overlay(glyphs.copy(), colours.copy(), 0.0, "idle")
        assert np.array_equal(result_g, glyphs)
        assert np.array_equal(result_c, colours)

    def test_with_satellites_changes_frame(self):
        overlay = SatelliteOverlay()
        overlay.set_satellites(["worktree-a", "worktree-b"])
        overlay.step(1.0, "idle")
        cols, rows = 40, 20
        glyphs = np.full((rows, cols), " ", dtype="<U1")
        colours = np.zeros((rows, cols, 3), dtype=np.uint8)
        result_g, result_c = overlay.render_overlay(glyphs.copy(), colours.copy(), 1.0, "idle")
        # Frame should differ when satellites are present
        assert not np.array_equal(result_g, glyphs)

    def test_satellite_glyphs_are_valid(self):
        """Satellite glyphs use the defined character set."""
        overlay = SatelliteOverlay()
        overlay.set_satellites(["sat1"])
        overlay.step(0.5, "idle")
        cols, rows = 40, 20
        glyphs = np.full((rows, cols), " ", dtype="<U1")
        colours = np.zeros((rows, cols, 3), dtype=np.uint8)
        result_g, _ = overlay.render_overlay(glyphs.copy(), colours.copy(), 0.5, "idle")
        # Check that satellite glyphs are from the defined set
        valid_glyphs = set("◉◎●○▪·✦✧⊹⋆")
        for row in range(rows):
            for col in range(cols):
                if result_g[row, col] != " ":
                    assert result_g[row, col] in valid_glyphs

    def test_satellite_colours_are_uint8(self):
        overlay = SatelliteOverlay()
        overlay.set_satellites(["sat1"])
        overlay.step(0.5, "idle")
        cols, rows = 40, 20
        glyphs = np.full((rows, cols), " ", dtype="<U1")
        colours = np.zeros((rows, cols, 3), dtype=np.uint8)
        _, result_c = overlay.render_overlay(glyphs.copy(), colours.copy(), 0.5, "idle")
        assert result_c.dtype == np.uint8

    def test_satellite_count_matches_names(self):
        """Number of satellites computed matches the number of names."""
        overlay = SatelliteOverlay()
        overlay.set_satellites(["a", "b", "c"])
        count = overlay.step(1.0, "idle")
        assert count == 3

    def test_max_satellites_capped(self):
        """More than MAX_SATELLITES names are capped."""
        from faraday_ops.face_satellites import MAX_SATELLITES
        overlay = SatelliteOverlay()
        names = [f"sat-{i}" for i in range(MAX_SATELLITES + 10)]
        overlay.set_satellites(names)
        count = overlay.step(1.0, "idle")
        assert count <= MAX_SATELLITES


class TestCommuneOverlay:
    """CommuneOverlay draws a visible effect when communing is active."""

    def test_inactive_returns_unchanged(self):
        overlay = CommuneOverlay()
        overlay.set_active(False)
        cols, rows = 40, 20
        glyphs = np.full((rows, cols), " ", dtype="<U1")
        colours = np.zeros((rows, cols, 3), dtype=np.uint8)
        result_g, result_c = overlay.render_overlay(glyphs.copy(), colours.copy(), 0.0)
        assert np.array_equal(result_g, glyphs)
        assert np.array_equal(result_c, colours)

    def test_active_changes_frame(self):
        overlay = CommuneOverlay()
        overlay.set_active(True)
        cols, rows = 40, 20
        glyphs = np.full((rows, cols), " ", dtype="<U1")
        colours = np.zeros((rows, cols, 3), dtype=np.uint8)
        result_g, result_c = overlay.render_overlay(glyphs.copy(), colours.copy(), 1.0)
        assert not np.array_equal(result_g, glyphs)

    def test_active_colours_are_uint8(self):
        overlay = CommuneOverlay()
        overlay.set_active(True)
        cols, rows = 40, 20
        glyphs = np.full((rows, cols), " ", dtype="<U1")
        colours = np.zeros((rows, cols, 3), dtype=np.uint8)
        _, result_c = overlay.render_overlay(glyphs.copy(), colours.copy(), 1.0)
        assert result_c.dtype == np.uint8

    def test_active_glyphs_are_valid(self):
        overlay = CommuneOverlay()
        overlay.set_active(True)
        cols, rows = 40, 20
        glyphs = np.full((rows, cols), " ", dtype="<U1")
        colours = np.zeros((rows, cols, 3), dtype=np.uint8)
        result_g, _ = overlay.render_overlay(glyphs.copy(), colours.copy(), 1.0)
        valid_glyphs = set(" .·:;-=+*#O@~x%&$@✦✧⊹⋆·")
        for row in range(rows):
            for col in range(cols):
                if result_g[row, col] != " ":
                    assert result_g[row, col] in valid_glyphs
