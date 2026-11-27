"""The Helix Nebula as a numpy field of terminal cells.

This is the renderer behind `faraday eye`. It ports the field model of the
approved browser prototype (eye-fine-ascii-v2) to numpy grids: a tilted almond
of gas whose filaments turn faster toward the middle, radial streaks, a blue
haze inside a gold ring, a dark pupil with a white dwarf in it, a red halo and
a dust field. A tone curve (1 - exp(-2.1 d)) turns density into one ASCII
character from RAMP, coloured by distance from the centre.

`HelixField.cells()` returns `(glyphs, colours)`: glyphs is a `<U1` array of
rows x cols (RAMP characters, or " " for empty); colours is uint8 rows x cols x 3.
Nothing here writes to a terminal.

Differences from the prototype, all deliberate:
- the ring's radius wobbles with the strand noise and the glyph threshold is
  dithered per cell, so the ring does not read as regular concentric bands;
- the almond is tilted a little more (TILT), so the tilt shows at 5x9 px cells;
- noise is a seeded 256x256 lattice indexed with wrap-around, not a per-cell
  integer hash;
- no noise is computed per frame: the filaments are read from a polar noise
  texture (angle x radius, made once per seed) turned by an angle offset,
  the halo and dust from strips twice the grid's width slid along x, and
  everything that depends only on the geometry is kept until the lid moves.
  A 242x93 frame went from 8.6 ms to under 1 ms with 99% of glyphs identical;
- the white dwarf pulses between 70% and 100% of white, not 30% to 90%, so it
  stays white on a terminal that cannot blend it into the background;
- a mood name does not ripple on its own; the caller calls `ripple()`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

RAMP = " .`',:;-~=+<>*/{}%#@"

TILT = -0.40  # radians; the almond's long axis rises to the right
ALMOND = 0.62  # minor/major axis ratio
EASE = 0.04  # share of the gap to the target mood closed per 16 ms frame
FRAME = 0.016
MAX_RIPPLES = 4
# Precomputation (the frame is a handful of gathers, not fresh noise):
POLAR_ANGLES = 1024  # strand noise texture: angle bins around the eye
POLAR_RHOS = 384  # ... and radius bins over [0, POLAR_RHO_MAX]
POLAR_RHO_MAX = 1.5  # beyond this the ring and haze bumps are below 1e-4
STREAK_BINS = 4096
WOBBLE = 0.25  # how far (in rho) the filaments push the ring in and out
DITHER = 1.0  # spread of the per-cell glyph threshold, in ramp steps
_LATTICE = 256


@dataclass(frozen=True)
class MoodLook:
    spin: float
    gain: float
    warm: float
    hot: float
    pupil: float
    lid: float
    flicker: float
    speed: float


MOODS: dict[str, MoodLook] = {
    "idle": MoodLook(0.25, 1.0, 0.0, 0.0, 0.20, 0.0, 0.0, 1.0),
    "listening": MoodLook(0.35, 1.08, 0.0, 0.0, 0.26, 0.0, 0.0, 1.0),
    "thinking": MoodLook(0.9, 1.12, 0.1, 0.0, 0.16, 0.12, 0.15, 1.6),
    "working": MoodLook(0.6, 1.05, 0.0, 0.0, 0.14, 0.18, 0.05, 1.3),
    "speaking": MoodLook(0.5, 1.15, 0.1, 0.0, 0.22, 0.0, 0.0, 1.2),
    "pleased": MoodLook(0.4, 1.25, 0.35, 0.0, 0.24, 0.05, 0.0, 1.0),
    "concerned": MoodLook(0.3, 0.9, 0.0, 0.15, 0.12, 0.28, 0.1, 0.9),
    "alert": MoodLook(1.4, 1.2, 0.0, 0.6, 0.10, 0.0, 0.35, 2.0),
    "sleeping": MoodLook(0.06, 0.45, 0.0, 0.0, 0.22, 0.7, 0.0, 0.4),
}
_FIELDS = tuple(MoodLook.__dataclass_fields__)

_STOPS_AT = np.array([0, 0.35, 0.55, 0.72, 0.92, 1.25, 2.2])
_STOPS_RGB = np.array(
    [[40, 70, 160], [90, 140, 235], [255, 215, 140], [255, 140, 50],
     [200, 60, 35], [110, 28, 25], [55, 14, 18]],
    dtype=np.float32,
)  # fmt: skip
_RAMP_ARR = np.array(list(RAMP))
_STAR = np.array([170, 205, 255], dtype=np.float32)
_DWARF = np.array([235, 245, 255], dtype=np.float32)
_WARM = np.array([255, 210, 120], dtype=np.float32)
_HOT = np.array([255, 40, 30], dtype=np.float32)


def colour_at(rho: np.ndarray) -> np.ndarray:
    """The prototype's colourAt: blue haze, gold ring, orange, red, dust."""
    return np.stack(
        [np.interp(rho, _STOPS_AT, _STOPS_RGB[:, i]) for i in range(3)], axis=-1
    ).astype(np.float32)


class HelixField:
    def __init__(
        self, cols: int, rows: int, *, seed: int = 7, cell_aspect: float = 1.75
    ) -> None:
        # A window can report 0x0 while it resizes; the field is never empty.
        cols, rows = max(1, int(cols)), max(1, int(rows))
        self.cols, self.rows, self.cell_aspect = cols, rows, cell_aspect
        rng = np.random.default_rng(seed)
        self._lattice = rng.random((_LATTICE, _LATTICE), dtype=np.float32)
        self.t = 0.0
        # The swirl's angle, integrated in float64 from the eased spin, so a mood
        # change turns it smoothly and hours of alert neither lose precision nor
        # overflow the int32 bin index.
        self._phase = 0.0
        self.mood = "idle"
        self._cur = {k: float(getattr(MOODS["idle"], k)) for k in _FIELDS}
        self._target = dict(self._cur)
        self._ripples: list[float] = []
        self._sleep = 0.0  # 0 awake .. 1 asleep; eases like the mood values

        # Geometry that never changes for a given size.
        self.centre = (int(rows * 0.47), int(cols * 0.5))  # (row, col) of the dwarf
        self.radius = min(
            cols * 0.27, rows * 0.62
        )  # cells; the ring sits at 0.72 of it
        ys, xs = np.mgrid[0:rows, 0:cols].astype(np.float32)
        dx = (xs - cols * 0.5) / self.radius
        dy = (ys - rows * 0.47) * cell_aspect / self.radius
        c, s = np.cos(TILT), np.sin(TILT)
        self._u = (dx * c + dy * s).astype(np.float32)
        self._v0 = (-dx * s + dy * c).astype(np.float32)
        self._xs, self._ys = xs, ys
        # A fixed per-cell offset for the glyph threshold (ordered-dither-like).
        self._dither = (self._lattice[ys.astype(int) % _LATTICE, (xs.astype(int) * 7) % _LATTICE]
                        - 0.5) * DITHER

        # Stars: a seeded list, 6% of them big with a cross.
        n = int(cols * rows * 0.035)
        self._sx = rng.integers(0, cols, n)
        self._sy = rng.integers(0, rows, n)
        self._sphase = rng.random(n) * 7
        self._sspeed = 0.5 + rng.random(n) * 2
        self._sbig = rng.random(n) < 0.06

        self._polar = _polar_texture(seed, self._fbm)
        self._halo = _DriftStrip(self, 0.08, 0.12, 0.05)
        self._dust = _DriftStrip(self, 0.035, 0.06, 0.02)
        self._core_key = (np.nan, np.nan)
        self._lid_key = np.nan
        self._geometry(self._cur["lid"])

    # -- public -----------------------------------------------------------

    @property
    def pupil(self) -> float:
        return self._cur["pupil"]

    def rho_in_cells(self) -> np.ndarray:
        """rho scaled to cells along the long axis, for measuring."""
        return self.rho * self.radius

    def set_mood(self, name: str) -> None:
        look = MOODS[name]  # KeyError on an unknown mood
        self.mood = name
        self._target = {k: float(getattr(look, k)) for k in _FIELDS}

    def ripple(self) -> None:
        self._ripples = [*self._ripples, self.t][-MAX_RIPPLES:]

    def step(self, dt: float) -> None:
        k = 1.0 - (1.0 - EASE) ** (dt / FRAME)
        for key, goal in self._target.items():
            self._cur[key] += (goal - self._cur[key]) * k
        self._sleep += ((1.0 if self.mood == "sleeping" else 0.0) - self._sleep) * k
        self.t += dt * self._cur["speed"]
        self._phase += dt * self._cur["speed"] * self._cur["spin"]
        self._ripples = [r for r in self._ripples if self.t - r < 3]

    def cells(self) -> tuple[np.ndarray, np.ndarray]:
        cur, t = self._cur, self.t
        self._geometry(cur["lid"])
        rho = self.rho
        breath = 1 + 0.05 * np.sin(t * 0.7)

        # Filaments: the polar noise texture, turned by an angle offset that is
        # larger toward the middle (inner gas turns faster), linear in angle.
        # In float64, so hours of alert neither lose the fraction nor overflow;
        # only the bounded bin index and its fraction leave float64.
        pos = self._abin64 - self._turn64 * self._phase
        whole = np.floor(pos)
        frac = (pos - whole).astype(np.float32)
        i0 = whole.astype(np.int64) & (POLAR_ANGLES - 1)
        polar = self._polar
        f = polar[self._rbase + i0] * (1 - frac) + polar[self._rbase + ((i0 + 1) & (POLAR_ANGLES - 1))] * frac
        # One revolution is a whole number of streak periods, so the bin index
        # (taken modulo one revolution) carries the streak phase exactly.
        per_bin = 48 * STREAK_BINS // POLAR_ANGLES
        phase = i0 * per_bin + (frac * np.float32(per_bin) + self._streak_phase).astype(np.int64)
        streak = _STREAK_LUT[phase & (STREAK_BINS - 1)]

        def bump(centre: float, width: float, r: np.ndarray = rho) -> np.ndarray:
            return np.exp(-(((r - centre) / np.float32(width)) ** 2))

        wobbly = rho + np.float32(WOBBLE) * (f - np.float32(0.5))  # the gas is not a perfect ring
        d = (
            1.15 * bump(0.72, 0.17, wobbly) * (0.35 + 0.9 * f)
            + 0.35 * bump(0.62, 0.08, wobbly) * streak
        )
        d += 0.45 * bump(0.42, 0.18, wobbly) * (0.5 + 0.7 * f)
        d *= self._core(cur["pupil"])
        halo = self._halo.at(t)
        dust = self._dust.at(t)
        d += self._halo_w * halo + np.float32(0.32) * np.maximum(0, dust - np.float32(0.42))
        for born in self._ripples:
            age = t - born
            d += 0.5 * bump(0.2 + age * 0.6, 0.07) * np.exp(-age * 1.2)
        if cur["flicker"]:
            d *= 1 + cur["flicker"] * 0.3 * np.sin(t * 23 + self._xs * 0.3) * np.sin(
                t * 7 + self._ys * 0.5
            )
        d *= cur["gain"] * breath

        level = 1 - np.exp(-2.1 * d)
        gi = np.minimum(len(RAMP) - 1, np.floor(level * (len(RAMP) - 1) + 0.35 + self._dither)).astype(
            int
        )
        lit = gi > 0

        col = self._col_base
        if cur["warm"]:
            w = (cur["warm"] * self._warm_w)[..., None]
            col = col + (_WARM - col) * w
        if cur["hot"]:
            col = col + (_HOT - col) * cur["hot"]
        col = col * (0.35 + 0.75 * level)[..., None]
        col = np.where(lit[..., None], np.clip(col, 0, 255), np.float32(0))

        glyphs = _RAMP_ARR[gi]
        self._stars(glyphs, col)
        cy, cx = self.centre
        glyphs[cy, cx] = "*"
        col[cy, cx] = _DWARF * (0.85 + 0.15 * np.sin(t * 1.7))
        return glyphs, col.astype(np.uint8)

    # -- internals --------------------------------------------------------

    def _geometry(self, lid: float) -> None:
        """rho, angle and the streak warp. They depend on the lid, so they are
        rebuilt only when it has moved visibly."""
        if abs(lid - self._lid_key) < 1e-3:
            return
        self._lid_key = lid
        v = self._v0 / np.float32(ALMOND * (1 - lid * 0.6))
        self.rho = rho = np.hypot(self._u, v)
        self._ang = ang = np.arctan2(v, self._u)
        self._streak_noise = self._fbm(ang * 2, rho * 3)
        # Everything below depends on rho and the angle only, so it is kept here.
        turn = (ang % np.float32(2 * np.pi)) * np.float32(POLAR_ANGLES / (2 * np.pi))
        self._abin64 = turn.astype(np.float64)
        self._turn64 = (0.25 + 0.6 / (rho.astype(np.float64) + 0.4)) * (POLAR_ANGLES / (2 * np.pi))
        ri = np.clip(np.rint(rho / POLAR_RHO_MAX * (POLAR_RHOS - 1)), 0, POLAR_RHOS - 1)
        self._rbase = (ri.astype(np.int32) * POLAR_ANGLES).ravel().reshape(rho.shape)
        self._streak_phase = (self._streak_noise * 6 * (STREAK_BINS / (2 * np.pi))).astype(np.float32)
        self._col_base = colour_at(rho)
        self._warm_w = np.exp(-(((rho - 0.6) / 0.4) ** 2)).astype(np.float32)
        self._halo_w = (0.28 * np.exp(-(((rho - 1.15) / 0.35) ** 2))).astype(np.float32)
        self._core_key = (np.nan, np.nan)

    def _core(self, pupil: float) -> np.ndarray:
        """The dark pupil's density factor, kept until the pupil moves visibly."""
        if abs(pupil - self._core_key[0]) >= 1e-3 or self._core_key[1] != self._lid_key:
            core = pupil * 1.6
            rho = self.rho
            self._core_cache = np.where(rho < core, np.maximum(0, rho / core) ** 3, 1.0).astype(
                np.float32
            )
            self._core_key = (pupil, self._lid_key)
        return self._core_cache

    def _stars(self, glyphs: np.ndarray, col: np.ndarray) -> None:
        tw = 0.5 + 0.5 * np.sin(self.t * self._sspeed * 3 + self._sphase)
        alpha = np.where(self._sbig, 0.9, 0.45) * (0.4 + 0.6 * tw)
        alpha = alpha * (1.0 - 0.5 * self._sleep)
        # Keep stars out of the pupil: the dark is part of the eye.
        keep = self.rho[self._sy, self._sx] >= self._cur["pupil"] * 1.6
        sx, sy, tw, alpha = self._sx[keep], self._sy[keep], tw[keep], alpha[keep]
        big = self._sbig[keep]
        glyphs[sy, sx] = np.where(big, "*", np.where(tw > 0.6, "+", "."))
        col[sy, sx] = col[sy, sx] * (1 - alpha[:, None]) + _STAR * alpha[:, None]
        for off in (-1, 1):
            x = sx[big] + off
            ok = (x >= 0) & (x < self.cols)
            y, x, al = sy[big][ok], x[ok], alpha[big][ok] * 0.45
            glyphs[y, x] = "-"
            col[y, x] = col[y, x] * (1 - al[:, None]) + _STAR * al[:, None]

    def _vnoise(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        xf, yf = np.floor(x), np.floor(y)
        fx, fy = x - xf, y - yf
        xi, yi = xf.astype(np.int32), yf.astype(np.int32)
        x0, x1 = xi & (_LATTICE - 1), (xi + 1) & (_LATTICE - 1)
        y0, y1 = yi & (_LATTICE - 1), (yi + 1) & (_LATTICE - 1)
        lat = self._lattice
        a, b, c, d = lat[y0, x0], lat[y0, x1], lat[y1, x0], lat[y1, x1]
        u = fx * fx * (3 - 2 * fx)
        v = fy * fy * (3 - 2 * fy)
        return a + (b - a) * u + (c - a) * v + (a - b - c + d) * u * v

    def _fbm(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        s, amp = 0.0, 0.5
        for _ in range(4):
            s = s + amp * self._vnoise(x, y)
            x, y, amp = x * 2.03, y * 2.03, amp * 0.5
        return s


_STREAK_LUT = (
    np.maximum(0, np.sin(np.arange(STREAK_BINS) * (2 * np.pi / STREAK_BINS))) ** 6
).astype(np.float32)
_POLAR_CACHE: dict[int, np.ndarray] = {}


def _polar_texture(seed: int, fbm: Callable[[np.ndarray, np.ndarray], np.ndarray]) -> np.ndarray:
    """The strand noise fbm(cos(a) 3.2 + 2 rho, sin(a) 3.2 + 2 rho) over a grid of
    angles x radii, flattened (rho bin * POLAR_ANGLES + angle bin). Made once per
    seed (about 60 ms) and shared by every field size."""
    if seed not in _POLAR_CACHE:
        a = (np.arange(POLAR_ANGLES, dtype=np.float32) * np.float32(2 * np.pi / POLAR_ANGLES))[None, :]
        r = np.linspace(0, POLAR_RHO_MAX, POLAR_RHOS, dtype=np.float32)[:, None]
        tex = fbm(np.cos(a) * 3.2 + r * 2.0, np.sin(a) * 3.2 + r * 2.0)
        _POLAR_CACHE[seed] = np.ascontiguousarray(tex, dtype=np.float32).ravel()
    return _POLAR_CACHE[seed]


class _DriftStrip:
    """fbm(x * sx + t * rate, y * sy) for the field's grid, as it drifts along x.

    A strip twice the field's width is computed once; a frame is two column
    slices of it blended by the sub-cell offset. The strip is recomputed when
    the drift has used it up (at 0.05 units/s over 242 columns: every ~6 min)."""

    def __init__(self, field: HelixField, sx: float, sy: float, rate: float) -> None:
        self._field, self._sx, self._sy, self._rate = field, sx, sy, rate
        self._base = None
        self._strip = np.zeros((0, 0), dtype=np.float32)

    def at(self, t: float) -> np.ndarray:
        cols = self._field.cols
        pos = t * self._rate / self._sx  # the drift, in cells
        cell = int(np.floor(pos))
        frac = np.float32(pos - cell)
        if self._base is None or cell < self._base or cell + cols + 1 >= self._base + self._strip.shape[1]:
            self._bake(cell)
        lo = cell - self._base
        a = self._strip[:, lo : lo + cols]
        b = self._strip[:, lo + 1 : lo + 1 + cols]
        return a + (b - a) * frac

    def _bake(self, cell: int) -> None:
        field = self._field
        width = 2 * field.cols + 2
        xs = np.arange(cell, cell + width, dtype=np.float32)[None, :]
        ys = np.arange(field.rows, dtype=np.float32)[:, None]
        xs, ys = np.broadcast_arrays(xs, ys)
        self._strip = field._fbm(xs * np.float32(self._sx), ys * np.float32(self._sy)).astype(np.float32)
        self._base = cell
