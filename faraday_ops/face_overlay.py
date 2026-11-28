from __future__ import annotations
import math
import time
from collections.abc import Callable

import numpy as np

SATELLITE_OVERLAY_GLYPHS = "◉◎●○▪"  # moon/ringed/probe kinds
COMMUNE_THRESHOLD = 2
COMMUNE_CACHE_TTL = 1.0  # seconds — read active_agents.count() at most once per second


class CommuneCache:
    """Cache for communing detection, refreshed at most every COMMUNE_CACHE_TTL seconds."""

    def __init__(
        self,
        state_dir: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        count_fn: Callable[[], int] | None = None,
    ) -> None:
        self._active = False
        self._count = 0
        self._last_time: float | None = None
        self._state_dir = state_dir
        self._clock = clock
        self._count_fn = count_fn

    def get(self, now: float | None = None) -> tuple[bool, int]:
        """Return (active, count). Refresh if stale."""
        t = self._clock() if now is None else now
        if self._last_time is None or t - self._last_time > COMMUNE_CACHE_TTL:
            if self._count_fn is not None:
                c = self._count_fn()
            else:
                from faraday_ops.active_agents import count as _count

                c = _count(state_dir=self._state_dir)
            self._active = c >= COMMUNE_THRESHOLD
            self._count = c
            self._last_time = t
        return self._active, self._count

class SatelliteOverlay:
    """Compute satellite overlay glyphs and colours for the face frame."""
    
    def __init__(self) -> None:
        self._satellites = []  # list[SatelliteState]
        self._names: list[str] = []
    
    def set_satellites(self, names: list[str]) -> None:
        """Set the satellite names (open worktree/project names)."""
        self._names = list(names)
    
    def step(self, t: float, phase: str) -> int:
        """Advance one frame. Returns number of satellites computed."""
        count = len(self._names)
        if count == 0:
            self._satellites = []
            return 0
        from .face_satellites import compute_satellites
        self._satellites = compute_satellites(t, count, phase)
        return len(self._satellites)
    
    def render_overlay(
        self, glyphs: np.ndarray, colours: np.ndarray, t: float, phase: str
    ) -> tuple[np.ndarray, np.ndarray]:
        """Return (glyphs, colours) with satellite overlay drawn on top.
        
        Each satellite gets a small glyph at its computed position.
        The overlay changes the frame when satellites exist.
        """
        if not self._satellites:
            return glyphs, colours
        
        rows, cols = glyphs.shape
        centre_row, centre_col = rows // 2, cols // 2
        max_radius = min(rows, cols) * 0.35
        
        new_glyphs = glyphs.copy()
        new_colours = colours.copy()
        
        for sat in self._satellites:
            sx = int(centre_col + sat.x * max_radius)
            sy = int(centre_row + sat.y * max_radius * 0.6)
            
            if sx < 0 or sx >= cols or sy < 0 or sy >= rows:
                continue
            
            kind_idx = {"moon": 0, "ringed": 1, "probe": 2}.get(sat.kind, 0)
            glyph = SATELLITE_OVERLAY_GLYPHS[kind_idx]
            
            r, g, b = sat.base_color
            brightness = 0.7 + 0.3 * math.sin(t * 2 + sat.id)
            r = int(r * brightness)
            g = int(g * brightness)
            b = int(b * brightness)
            
            new_glyphs[sy, sx] = glyph
            new_colours[sy, sx, 0] = min(255, r)
            new_colours[sy, sx, 1] = min(255, g)
            new_colours[sy, sx, 2] = min(255, b)
            
            # Trail (3 cells behind)
            for ti, (tx, ty, _) in enumerate(sat.trail[:3]):
                txi = int(centre_col + tx * max_radius)
                tyi = int(centre_row + ty * max_radius * 0.6)
                if 0 <= txi < cols and 0 <= tyi < rows:
                    fade = 1.0 - (ti + 1) * 0.3
                    tr = int(r * fade)
                    tg = int(g * fade)
                    tb = int(b * fade)
                    new_glyphs[tyi, txi] = "·"
                    new_colours[tyi, txi, 0] = min(255, max(0, tr))
                    new_colours[tyi, txi, 1] = min(255, max(0, tg))
                    new_colours[tyi, txi, 2] = min(255, max(0, tb))
        
        return new_glyphs, new_colours

class CommuneOverlay:
    """Render communing effect: extra ring around avatar + drifting glyphs."""
    
    def __init__(self) -> None:
        self._active = False
    
    def set_active(self, active: bool) -> None:
        self._active = active
    
    def render_overlay(
        self, glyphs: np.ndarray, colours: np.ndarray, t: float
    ) -> tuple[np.ndarray, np.ndarray]:
        """Return (glyphs, colours) with communing effect drawn on top.
        
        Effect: a wider ring around the avatar + a few drifting glyphs.
        Changes the frame when active.
        """
        if not self._active:
            return glyphs, colours
        
        rows, cols = glyphs.shape
        centre_row, centre_col = rows // 2, cols // 2
        max_radius = min(rows, cols) * 0.35
        
        new_glyphs = glyphs.copy()
        new_colours = colours.copy()
        
        # Wider ring: cells at radius 0.85-0.95 of face boundary
        for row in range(rows):
            dy = row - centre_row
            for col in range(cols):
                dx = col - centre_col
                dist = math.sqrt(dx * dx + dy * dy)
                norm_dist = dist / max_radius if max_radius > 0 else 0
                
                if 0.85 <= norm_dist <= 0.95:
                    phase = math.sin(t * 3 + dx * 0.1 + dy * 0.1)
                    if phase > 0.3:
                        new_glyphs[row, col] = "·"
                        new_colours[row, col, 0] = min(255, int(new_colours[row, col, 0] * 1.3))
                        new_colours[row, col, 1] = min(255, int(new_colours[row, col, 1] * 1.3))
                        new_colours[row, col, 2] = min(255, int(new_colours[row, col, 2] * 1.3))
        
        # Drifting glyphs near the avatar
        glyph_chars = "✦✧⊹⋆"
        for i in range(3):
            angle = t * 0.5 + i * 2.1
            drift_r = max_radius * (0.6 + 0.3 * math.sin(t + i))
            gx = centre_col + int(math.cos(angle) * drift_r)
            gy = centre_row + int(math.sin(angle) * drift_r)
            if 0 <= gx < cols and 0 <= gy < rows:
                new_glyphs[gy, gx] = glyph_chars[i % len(glyph_chars)]
                new_colours[gy, gx, 0] = 255
                new_colours[gy, gx, 1] = int(200 + 55 * math.sin(t + i))
                new_colours[gy, gx, 2] = 255
        
        return new_glyphs, new_colours
