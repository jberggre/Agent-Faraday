#!/usr/bin/env python3
"""Sparky's compact terminal scene for console wallpaper mode.

Sparky is the shop-facing mascot: warm, small, and a little mischievous.
This renderer is standard library only and deliberately bounded to a handful
of rows so it can sit behind a conversation without becoming a dashboard.

    python ui/cli_hud/sparky_hud.py --state thinking --plain

Keys in the standalone demo: q quit, space pause, i/l/t/s/a moods.
"""

from __future__ import annotations

import argparse
import math
import random
from dataclasses import dataclass

ROWS = 4
WIDTH = 68
STATES = (
    "idle",
    "listening",
    "thinking",
    "coding",
    "speaking",
    "print_complete",
    "sleeping",
    "thermal_alert",
)


@dataclass(frozen=True)
class SparkyMood:
    """One expression of the mascot.

    The face is three parts: the brows (raised positive, knitted negative), the
    eyes and the mouth. `glow` is how hard the body burns; the expression is
    what tells a sleeping sun from a thinking one at a glance.
    """

    name: str
    caption: str
    glow: float
    brow: float = 0.0
    eyes: str = "open"
    mouth: str = "smile"


MOODS: dict[str, SparkyMood] = {
    "idle": SparkyMood(
        "idle", "the shop is quiet. the little sun is watching.", 0.45
    ),
    "listening": SparkyMood(
        "listening", "go ahead - Sparky is here.", 0.62, 0.28, "wide", "grin"
    ),
    "thinking": SparkyMood(
        "thinking", "turning it over in the light.", 0.80, -0.45, "squint", "flat"
    ),
    "coding": SparkyMood(
        "coding", "small change. sharp eyes.", 0.85, -0.60, "squint", "grit"
    ),
    "speaking": SparkyMood("speaking", "speaking.", 1.0, 0.10, "open", "grin"),
    "print_complete": SparkyMood(
        "print_complete", "off the plate. still warm.", 1.0, 0.30, "happy", "grin"
    ),
    "sleeping": SparkyMood(
        "sleeping", "asleep in the shop window.", 0.28, 0.0, "closed", "yawn"
    ),
    "thermal_alert": SparkyMood(
        "thermal_alert", "too warm. backing off.", 1.0, -0.80, "wide", "grit"
    ),
}


class SparkyHUD:
    """One deterministic frame from (clock, state, seed)."""

    def __init__(
        self,
        width: int = WIDTH,
        height: int = ROWS,
        seed: int = 7,
        *,
        plain: bool = True,
    ) -> None:
        self.width = max(24, int(width))
        self.height = max(2, min(ROWS, int(height)))
        self.seed = seed
        self.plain = plain
        self.clock = 0.0
        self.state = "idle"
        self.paused = False
        self.speech = ""
        self.spoken = 0
        self._speech_t = 0.0

    @property
    def mood(self) -> SparkyMood:
        return MOODS[self.state]

    def set_state(self, name: str) -> None:
        key = str(name).strip().lower()
        if key not in MOODS:
            raise KeyError(f"unknown state {name!r}; choose from {', '.join(MOODS)}")
        self.state = key

    def speak(self, line: str) -> None:
        self.speech = str(line or "")
        self.spoken = 0
        self._speech_t = 0.0
        self.state = "speaking"

    def update(self, dt: float) -> None:
        if self.paused:
            return
        self.clock += max(0.0, float(dt))
        if self.state == "speaking" and self.speech:
            self._speech_t += max(0.0, float(dt))
            self.spoken = min(len(self.speech), int(self._speech_t * 38))
            if self.spoken >= len(self.speech):
                self.state = "idle"

    def render(self) -> list[str]:
        width = self.width
        rows = [[" "] * width for _ in range(self.height)]
        cx = width // 2
        pulse = 0.5 + 0.5 * math.sin(self.clock * 2.0)
        glow = self.mood.glow
        # A little sun with rays. Letters/numbers only keeps the scene in data.
        for x in range(max(2, cx - 10), min(width - 2, cx + 11)):
            rows[0][x] = "=" if (x + int(self.clock * 4)) % 7 else "+"
        for y in range(1, self.height):
            span = 3 if y == 1 else 4
            for x in range(max(1, cx - span), min(width - 1, cx + span + 1)):
                rows[y][x] = "c" if (x + y) % 2 else "o"
        eye_row = 1
        left, right = cx - 2, cx + 2
        blink = abs(math.sin(self.clock * 0.7)) < 0.04
        eye_glyph = {
            "open": "o",
            "wide": "O",
            "squint": "'",
            "closed": "=",
            "happy": "^",
        }.get(self.mood.eyes, "o")
        if blink and self.mood.eyes not in ("closed", "squint"):
            eye_glyph = "-"
        rows[eye_row][left] = eye_glyph
        rows[eye_row][right] = eye_glyph
        if self.height > 2:
            mouth_glyph = {
                "smile": "_",
                "grin": "v",
                "flat": "-",
                "yawn": "o",
                "grit": "=",
            }.get(self.mood.mouth, "_")
            rows[2][cx] = mouth_glyph
        # A short caption on the final row, clipped rather than overflowing.
        caption = self.mood.caption
        if self.state == "speaking" and self.speech:
            caption = self.speech[: max(0, width - 4)]
        caption = caption[: width - 2]
        start = max(1, (width - len(caption)) // 2)
        for index, char in enumerate(caption):
            if start + index < width:
                rows[-1][start + index] = char
        del glow, pulse  # state is allowed to be subtle; no ANSI escapes at all
        return ["".join(row).rstrip() for row in rows]


# -- the full-window scene -------------------------------------------------
# The band above a conversation is four rows; a backdrop is the whole terminal.
# Both are the same character, drawn at different sizes. Bud is an orange and
# blue electric bud: a lit, shaded body with veins that carry current, a sprout
# that sparks, and arcs of lightning that jump off it when it is busy.
BUD_CORE = (255, 232, 190)
BUD_MID = (255, 160, 60)
BUD_EDGE = (206, 78, 18)
BUD_SHADE = (92, 30, 24)
BUD_INK = (30, 20, 54)
BUD_ARC = (96, 168, 255)
BUD_ARC_HOT = (214, 238, 255)
BUD_RIM = (58, 126, 255)
BUD_BLUSH = (255, 128, 104)
BUD_STAR = (170, 190, 255)
CELL_ASPECT = 2.0
# A smooth shading ramp, empty to solid, with no capital Z (that is Bud's snore).
SCENE_RAMP = " .,:;-~=+*xX#%@"
LIGHT = (-0.45, -0.62, 0.64)


def _mix(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(a[0] + (b[0] - a[0]) * t),
        int(a[1] + (b[1] - a[1]) * t),
        int(a[2] + (b[2] - a[2]) * t),
    )


def _hash01(a: int, b: int, seed: int) -> float:
    n = ((a * 73856093) ^ (b * 19349663) ^ (seed * 83492791)) & 0xFFFFFFFF
    n = ((n ^ (n >> 13)) * 1274126177) & 0xFFFFFFFF
    return ((n ^ (n >> 16)) & 0xFFFF) / 65535.0


def _slope_glyph(dcol: float, drow: float) -> str:
    """The stroke that follows a line, given its step in cells (rows are tall)."""
    ax, ay = abs(dcol), abs(drow) * CELL_ASPECT
    if ay > 2.2 * ax:
        return "|"
    if ax > 2.2 * ay:
        return "-"
    return "\\" if dcol * drow > 0 else "/"


def _body_width(dy: float) -> float:
    """Half-width of the bud at normalised height dy (negative is up)."""
    if dy < 0:
        return 1.0 - 0.16 * (-dy) ** 2.4
    return 1.0 - 0.02 * dy * dy


class SparkyScene:
    """Bud at the size of the window, as (glyph, rgb) cells.

    The scene returns the same cell shape as `NebulaHUD.frame`, so one widget
    can draw either. Everything is derived from (clock, state, seed, size).
    The class keeps its historical name; the character is Bud.
    """

    def __init__(self, width: int = WIDTH, height: int = ROWS, seed: int = 7) -> None:
        self.width = max(24, int(width))
        self.height = max(6, int(height))
        self.seed = seed
        self.clock = 0.0
        self.state = "idle"
        self.paused = False
        rng = random.Random(seed)
        self._arc_angles = [rng.uniform(0.0, math.tau) for _ in range(8)]
        self._arc_reach = [rng.uniform(1.35, 1.95) for _ in range(8)]
        self._arc_phase = [rng.uniform(0.0, 10.0) for _ in range(8)]

    @property
    def mood(self) -> SparkyMood:
        return MOODS[self.state]

    def set_state(self, name: str) -> None:
        key = str(name).strip().lower()
        if key not in MOODS:
            raise KeyError(f"unknown state {name!r}; choose from {', '.join(MOODS)}")
        self.state = key

    def update(self, dt: float) -> None:
        if not self.paused:
            self.clock += max(0.0, float(dt))

    def _plot(self, rows, col: int, row: int, glyph: str, rgb: tuple[int, int, int]) -> None:
        if 0 <= row < self.height and 0 <= col < self.width and glyph != " ":
            rows[row][col] = (glyph, rgb)

    def _line(self, rows, p0, p1, glyph_fn, colour) -> None:
        """Plot a straight run between two cell positions with direction glyphs."""
        (c0, r0), (c1, r1) = p0, p1
        steps = max(abs(c1 - c0), abs(r1 - r0) * 2, 1)
        glyph = glyph_fn(c1 - c0, r1 - r0)
        for index in range(steps + 1):
            f = index / steps
            self._plot(rows, round(c0 + (c1 - c0) * f), round(r0 + (r1 - r0) * f), glyph, colour)

    def frame(self) -> list[list[tuple[str, tuple[int, int, int]]]]:
        width, height = self.width, self.height
        rows: list[list[tuple[str, tuple[int, int, int]]]] = [
            [(" ", (0, 0, 0)) for _ in range(width)] for _ in range(height)
        ]
        t = self.clock
        mood = self.mood
        glow = mood.glow
        radius = max(5.0, min(width * 0.27, height * 0.52)) * (1.0 + 0.015 * math.sin(t * 1.3))
        vertical = radius / CELL_ASPECT
        cx = (width - 1) / 2.0
        # The body sits a little low so the sprout has air above it.
        cy = (height - 1) / 2.0 + vertical * 0.30
        top = len(SCENE_RAMP) - 1
        detail = radius >= 9.0
        lx, ly, lz = LIGHT

        # -- the far field: a slow galaxy gathering toward Bud, then stars -----
        for row in range(height):
            for col in range(width):
                dx = (col - cx) / radius
                dy = (row - cy) / vertical
                r = math.hypot(dx, dy)
                if r < 1.12:
                    continue
                roll = _hash01(col, row, self.seed)
                arm = math.cos(2.0 * (math.atan2(dy, dx) - 1.7 * math.log(r) - 0.06 * t))
                if r < 3.4 and arm > 0.78 and roll < 0.55:
                    fade = (1.0 - (r - 1.1) / 2.4) * (0.45 + 0.55 * arm)
                    colour = _mix((30, 36, 92), BUD_STAR, fade * 0.55)
                    rows[row][col] = (":" if roll < 0.2 else ".", colour)
                elif roll < 0.035:
                    twinkle = 0.5 + 0.5 * math.sin(t * (0.7 + roll * 9.0) + roll * 31.0)
                    glyph = "*" if roll < 0.006 else ("+" if roll < 0.016 else ".")
                    rows[row][col] = (glyph, _mix((60, 70, 130), BUD_STAR, 0.25 + 0.5 * twinkle))

        # -- sprout: a short stem, two leaf blades and a spark that pulses -----
        stem_top = cy - vertical * 1.0
        sway = 0.12 * math.sin(t * 1.1) * radius * 0.2
        stem_len = vertical * 0.75
        tip_row = stem_top - stem_len
        tip_col = cx + sway
        for step in range(int(max(2, stem_len)) + 1):
            f = step / max(1.0, stem_len)
            self._plot(rows, round(cx + sway * f * f), round(stem_top - stem_len * f), "|", _mix(BUD_ARC, BUD_MID, 0.4))
        for side in (-1.0, 1.0):
            ang = math.radians(34 + 5 * math.sin(t * 0.9 + side))
            blade = radius * 0.52
            wmax = radius * 0.13
            ax, ay = side * math.sin(ang), -math.cos(ang)  # axis in isotropic units
            bc = cx + sway * 0.5
            br = stem_top - stem_len * 0.45
            for row in range(max(0, int(br - blade * 0.55)), min(height, int(br + 2))):
                for col in range(max(0, int(bc - blade - 2)), min(width, int(bc + blade + 3))):
                    px, py = col - bc, (row - br) * CELL_ASPECT
                    s_along = px * ax + py * ay
                    p_across = -px * ay + py * ax
                    if not 0.0 <= s_along <= blade:
                        continue
                    half = wmax * math.sin(math.pi * s_along / blade) ** 0.8
                    if abs(p_across) > half:
                        continue
                    f = s_along / blade
                    colour = _mix(BUD_RIM, BUD_ARC_HOT, 0.25 + 0.6 * f)
                    edge = half - abs(p_across)
                    if abs(p_across) < 0.6:
                        glyph = "/" if side > 0 else "\\"  # the midrib
                    elif edge < 0.9:
                        # The outline leans with the blade, tip to base.
                        glyph = "/" if (side > 0) == (p_across < 0) else "\\"
                        if f > 0.9 or f < 0.08:
                            glyph = "."
                    elif int(s_along) % 3 == 0 and abs(p_across) > 1.2:
                        glyph = "-"  # side veins
                    else:
                        continue
                    self._plot(rows, col, row, glyph, colour)
        spark = 0.5 + 0.5 * math.sin(t * (3.0 + 2.0 * glow))
        for dr, dc, glyph, level in (
            (0, 0, "*", 1.0),
            (0, -1, "-", 0.55),
            (0, 1, "-", 0.55),
            (-1, 0, "|", 0.55),
        ):
            if level >= 1.0 or spark > 0.35:
                self._plot(rows, round(tip_col) + dc, round(tip_row) + dr, glyph, _mix(BUD_ARC, BUD_ARC_HOT, level * (0.4 + 0.6 * spark)))

        # -- the body: an ellipsoid, shaded, with a blue rim ------------------
        for row in range(height):
            for col in range(width):
                dx = (col - cx) / radius
                dy = (row - cy) / vertical
                half = _body_width(dy)
                r = math.hypot(dx / half, dy)
                if r > 1.0:
                    if r <= 1.045:
                        rows[row][col] = ("0" if (col + row) % 3 else "Q", _mix(BUD_EDGE, BUD_RIM, 0.35))
                    continue
                nz = math.sqrt(max(0.0, 1.0 - r * r))
                nx, ny = dx / half, dy
                lam = max(0.0, min(1.0, (nx * lx + ny * ly + nz * lz) * 0.95 + 0.12))
                rim = (1.0 - nz) ** 2.2
                tone = lam * (0.55 + 0.45 * glow)
                colour = _mix(_mix(BUD_SHADE, BUD_EDGE, lam), _mix(BUD_MID, BUD_CORE, lam * lam), tone)
                colour = _mix(colour, BUD_RIM, rim * (0.85 - 0.5 * lam))
                level = 0.22 + 0.78 * lam ** 0.8
                # Fine grain from a hash so the ramp breaks up like engraving.
                level += (_hash01(col, row, self.seed) - 0.5) * 0.07
                glyph = SCENE_RAMP[max(2, min(top, int(level * (top + 0.99))))]
                rows[row][col] = (glyph, colour)

        # -- petal seams and current: meridians, parallels and nodes ----------
        # Seams are drawn over the shading as strokes that follow the surface.
        pulse_speed = 2.2 + 3.0 * glow
        meridians = (-0.8, -0.42, 0.42, 0.8) if detail else (-0.5, 0.5)
        parallels = (-0.55, 0.74) if detail else (0.7,)
        for row in range(height):
            dy = (row - cy) / vertical
            if abs(dy) > 0.98:
                continue
            half = _body_width(dy)
            chord = half * math.sqrt(max(0.0, 1.0 - dy * dy))
            for k, frac in enumerate(meridians):
                xk = chord * frac
                # Local slope so the stroke can lean with the petal edge.
                dy2 = min(0.98, abs(dy) + 0.05) * (1 if dy >= 0 else -1)
                chord2 = _body_width(dy2) * math.sqrt(max(0.0, 1.0 - dy2 * dy2))
                lean = (chord2 * frac - xk) * radius / max(0.05, (dy2 - dy) * vertical)
                col = round(cx + xk * radius)
                if not (0 <= col < width):
                    continue
                flow = 0.5 + 0.5 * math.sin(t * pulse_speed - dy * 5.0 + k * 1.3)
                if flow < 0.25 and mood.name == "sleeping":
                    continue
                glyph = _slope_glyph(lean, 1.0)
                self._plot(rows, col, row, glyph, _mix(BUD_RIM, BUD_ARC_HOT, 0.15 + 0.75 * flow * glow))
        for j, dy in enumerate(parallels):
            row = round(cy + dy * vertical)
            half = _body_width(dy)
            chord = half * math.sqrt(max(0.0, 1.0 - dy * dy))
            for col in range(int(cx - chord * radius), int(cx + chord * radius) + 1):
                u = (col - cx) / max(1.0, chord * radius)
                if abs(u) > 0.97:
                    continue
                # The seam bows with the surface: a parallel is a shallow arc.
                bow = round(-0.10 * (1.0 - u * u) * vertical * (1 if dy > 0 else -1) * -1)
                node = abs(((u + 1.0) * 3.2) % 1.0 - 0.5) < 0.06
                flow = 0.5 + 0.5 * math.sin(t * pulse_speed * 0.8 - u * 4.0 + j * 1.9)
                self._plot(
                    rows,
                    col,
                    row + bow,
                    "o" if node else "~",
                    _mix(BUD_RIM, BUD_ARC_HOT, 0.2 + 0.7 * flow * glow),
                )

        # A glossy highlight, up and to the left where the light lands.
        for hr in range(-1, 2):
            for hc in range(-2, 3):
                if abs(hc) + abs(hr) * 2 <= 3:
                    self._plot(
                        rows,
                        round(cx - radius * 0.42) + hc,
                        round(cy - vertical * 0.62) + hr,
                        "@" if abs(hc) + abs(hr) * 2 <= 1 else "*",
                        BUD_CORE,
                    )

        # -- the face -----------------------------------------------------------
        expression = mood.eyes
        blink_phase = t % 6.3
        blink = expression not in ("closed", "squint") and 0.0 <= blink_phase <= 0.16
        eye_scale = {"open": 1.0, "wide": 1.30, "squint": 0.55, "closed": 0.0, "happy": 0.6}.get(expression, 1.0)
        look = 0.05 * math.sin(t * 0.5) * radius
        for side in (-1.0, 1.0):
            ex = cx + side * radius * 0.36
            ey = cy + vertical * 0.02
            rx = radius * 0.17 * (1.0 if expression != "wide" else 1.1)
            ry = max(0.7, rx / CELL_ASPECT * 1.15 * max(0.35, eye_scale))
            for row in range(int(ey - ry) - 1, int(ey + ry) + 2):
                for col in range(int(ex - rx) - 1, int(ex + rx) + 2):
                    ux = (col - ex) / rx
                    uy = (row - ey) / ry
                    d = ux * ux + uy * uy
                    if d > 1.0:
                        continue
                    if expression == "closed" or blink:
                        glyph = "-" if abs(uy) < 0.55 else " "
                        self._plot(rows, col, row, glyph, BUD_CORE)
                        continue
                    if expression in ("squint", "happy") and uy < -0.15:
                        continue
                    if expression == "happy":
                        self._plot(rows, col, row, "^" if uy < 0.2 else " ", BUD_CORE)
                        continue
                    # Iris: dark pupil, blue ring, white glint up and left.
                    pupil_x = (col - (ex + look)) / (rx * 0.55)
                    pupil_y = (row - ey) / (ry * 0.62)
                    if pupil_x * pupil_x + pupil_y * pupil_y < 1.0:
                        glyph, colour = "@", BUD_RIM
                    elif d > 0.62:
                        glyph, colour = "O", BUD_CORE
                    else:
                        glyph, colour = "o", BUD_CORE
                    self._plot(rows, col, row, glyph, colour)
            if expression not in ("closed", "squint", "happy") and not blink:
                self._plot(rows, round(ex - rx * 0.35), round(ey - ry * 0.45), "'", BUD_ARC_HOT)
            if expression == "squint":
                for col in range(int(ex - rx), int(ex + rx) + 1):
                    self._plot(rows, col, round(ey - ry * 0.15), "-", BUD_SHADE)
            # Brows: knitted when thinking or coding, lifted when it listens.
            brow = mood.brow
            by = ey - ry - 1.2 - brow * 0.9
            for step in range(3):
                self._plot(
                    rows,
                    round(ex + (step - 1.0) * rx * 0.55),
                    round(by + (step - 1.0) * brow * side * -0.9),
                    "-",
                    BUD_CORE,
                )
            # Cheeks: warm blush under each eye.
            cheek_c = ex + side * rx * 0.55
            cheek_r = ey + ry + 1.7
            for dc in (-1, 0, 1):
                self._plot(rows, round(cheek_c + dc), round(cheek_r), "o" if dc == 0 else ".", BUD_BLUSH)

        mouth = mood.mouth
        my = cy + vertical * 0.50
        for col in range(width):
            dx = (col - cx) / radius
            if abs(dx) > (0.34 if mouth in ("grin", "grit") else 0.26):
                continue
            if mouth in ("flat", "grit"):
                dy, glyph = 0.0, ("=" if mouth == "grit" else "-")
            elif mouth == "yawn":
                dy, glyph = 0.08 * dx * dx, ("O" if abs(dx) < 0.1 else " ")
            elif mouth == "grin":
                dy, glyph = 0.5 * dx * dx / 0.12 * 0.12, ("L" if abs(dx) < 0.08 else "u")
            else:
                dy, glyph = 0.35 * dx * dx / 0.1 * 0.1, ("_" if abs(dx) < 0.08 else "u")
            self._plot(rows, col, round(my + dy * vertical * 2.0), glyph, BUD_CORE)

        # Little feet: two rounded nubs under the body.
        for side in (-1.0, 1.0):
            fc = round(cx + side * radius * 0.42)
            fr = round(cy + vertical * 1.0) + 1
            for dc, glyph in ((-1, "("), (0, "_"), (1, ")")):
                self._plot(rows, fc + dc, fr, glyph, _mix(BUD_EDGE, BUD_RIM, 0.3))

        # -- lightning: jagged arcs that jump off the limb ---------------------
        busy = {"idle": 2, "listening": 3, "thinking": 6, "coding": 5, "speaking": 4, "print_complete": 7, "sleeping": 0, "thermal_alert": 8}.get(mood.name, 3)
        tick = int(t * 9)
        for k in range(busy):
            gate = 0.5 + 0.5 * math.sin(t * 1.9 + self._arc_phase[k])
            if mood.name in ("idle", "listening") and gate < 0.55:
                continue
            ang = self._arc_angles[k] + 0.08 * t
            if abs(math.sin(ang)) > 0.82 and math.sin(ang) > 0:
                continue  # leave the feet and the lower field alone
            reach = self._arc_reach[k]
            points = []
            segments = 5 if detail else 3
            for seg in range(segments + 1):
                f = seg / segments
                rr = 1.04 + (reach - 1.04) * f
                jitter = (_hash01(k * 17 + seg, tick, self.seed) - 0.5) * 0.55 * f
                a = ang + jitter
                points.append(
                    (round(cx + rr * radius * math.cos(a)), round(cy + rr * vertical * math.sin(a)))
                )
            hot = (255, 120, 90) if mood.name == "thermal_alert" else BUD_ARC
            for index in range(len(points) - 1):
                f = index / max(1, segments - 1)
                self._line(rows, points[index], points[index + 1], _slope_glyph, _mix(BUD_ARC_HOT, hot, f))
            self._plot(rows, points[-1][0], points[-1][1], "*", BUD_ARC_HOT)

        # -- sleeping: z's drift off the crown ---------------------------------
        if expression == "closed":
            for index in range(3):
                rise = (t * 0.30 + index * 0.33) % 1.0
                col = round(cx + radius * (0.55 + 0.09 * index) + rise * radius * 0.18)
                row = round(cy - vertical * 1.1 - rise * radius * 0.28)
                self._plot(rows, col, row, "Z", _mix(BUD_ARC, BUD_ARC_HOT, 0.3 + 0.5 * rise))

        return rows


def _demo(state: str = "idle", frames: int = 1, width: int = WIDTH) -> str:
    hud = SparkyHUD(width=width)
    hud.set_state(state)
    for _ in range(max(1, frames)):
        hud.update(1.0 / 12.0)
    return "\n".join(hud.render())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="compact Sparky terminal wallpaper")
    parser.add_argument("--state", default="idle", choices=STATES)
    parser.add_argument("--frames", type=int, default=1)
    parser.add_argument("--width", type=int, default=WIDTH)
    parser.add_argument("--plain", action="store_true")
    args = parser.parse_args(argv)
    del args.plain
    print(_demo(args.state, args.frames, args.width))
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI smoke path
    raise SystemExit(main())
