#!/usr/bin/env python3
"""Faraday's terminal avatar: the God's Eye Nebula, seen from far away.

This is the shell-sized echo of the WebGL HUD described in ARCHITECTURE.md
section 3. The God's Eye is the Helix Nebula (NGC 7293): a nearly round ring of
gas, teal where the oldest gas fills the middle, gold on the ring's inner edge,
orange through red in the ring itself, a faint maroon halo outside, and one
white star dead centre. It is standard library only, so it starts in the
desktop's own terminal with nothing installed.

How the picture is made
-----------------------
The nebula is rendered as an image first and turned into terminal cells second.
The image has two pixels per cell, one above the other, so its pixels are
square and the ring reads as round.

- Two slightly offset, tilted elliptical rings (the Helix is two discs seen
  nearly face-on) give the shape. Their radial profiles, the teal cavity, the
  halo and the colour of every pixel never change, so they are computed once.
- The filaments come from domain-warped value noise in polar coordinates,
  baked once into a texture that wraps around the ring. A frame only looks the
  texture up at a rotated angle - the inner gas turns faster than the rim - so
  animation is a lookup, not a noise evaluation.
- Cometary knots are short radial streaks on the ring's inner edge.
- A tone curve (1 - e^-kx) means nothing pins at full brightness: the gas has
  soft edges and no drawn outline.

Every lit cell is one ASCII character from a density ramp - code art - coloured
in truecolor by the gas under it. Each cell samples two image pixels, so the
ring stays round despite tall cells. A plain frame (`--plain`) keeps the same
characters without colour, so a log or a pipe still gets the same nebula.
Stars are `.`, `+` and `*`, never letters.

Moods
-----
States are the HUD events from ARCHITECTURE.md - idle, listening, thinking,
speaking, verifying_code, print_complete, thermal_alert - plus coding and
sleeping. A mood changes the light, never the shape: how fast the filaments
drift, how bright the knots are, how warm the ring runs. When Faraday speaks,
the line types itself out and each chunk sends a ripple outward through the
ring; verifying sweeps a scan arc around it; an alert runs the ring hot.

    python ui/cli_hud/nebula_hud.py --demo
    python ui/cli_hud/nebula_hud.py --state thinking
    python ui/cli_hud/nebula_hud.py --follow
    python ui/cli_hud/nebula_hud.py --speak "the gate is running" --frames 120

Keys: space pause, i idle, l listen, t think, s speak, v verify, p print,
a alert, d demo, q quit.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import random
import shutil
import socket
import sys
import time
from dataclasses import dataclass
from pathlib import Path

# Colour by distance from the centre, measured on the inner ring's own ellipse.
# The orange of a coal and the teal of the oldest gas keep Faraday's orange/blue
# identity (personas.aesthetic in config/config.yaml).
NEBULA_STOPS: tuple[tuple[float, tuple[int, int, int]], ...] = (
    (0.00, (60, 180, 196)),  # teal cavity
    (0.38, (88, 196, 188)),
    (0.50, (255, 214, 150)),  # pale gold on the ring's inner edge
    (0.62, (255, 125, 40)),  # coal orange
    (0.80, (214, 58, 40)),  # red
    (1.05, (132, 30, 42)),  # maroon halo
    (1.70, (60, 14, 30)),
)
ALERT_RED = (236, 48, 36)
WHITE_HOT = (255, 255, 236)
STAR_BLUE = (178, 214, 255)

# The words around the eye are not art: they come from the console's palette,
# like every other Faraday surface. Imported rather than copied so the HUD can
# never drift dim while the terminal reads clearly. The sibling module is found
# whether this file is a script, a package module, or loaded by path in a test.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from palette import BACKING, CAPTION_TEXT, HINT_TEXT, TITLE_TEXT

# The nebula is ASCII code art: every lit cell is one character from this
# ramp, sparse to dense, in truecolor (or none, for a plain frame). The tone
# curve keeps the gas below the last few glyphs almost everywhere, so a ring
# never prints as a solid outline of one character.
RAMP = " .`',:;-~=+<>*/{}%#@"
# Stars are star marks, never letters, so the sky does not read as text.
STAR_GLYPHS = (".", "+", "*")

# The terminal is a camera, not a window. `scale` is how much of the frame's
# short side the ring's outer edge spans; the rest is sky. A narrow console
# column passes a larger value so the ring stays legible at that width.
GALAXY_SCALE = 0.50

# The baked strand texture: angular x radial samples, wrapping in angle.
TEX_A = 256
TEX_R = 48
TEX_REACH = 1.7  # rho covered by the texture's radial axis
TONE_K = 2.3  # tone curve strength; 1 - e^-k caps the brightest gas near 0.9


@dataclass(frozen=True)
class Mood:
    """One state of the eye. Every number here is a visible property."""

    name: str
    spin: float  # how fast the shell turns
    chaos: float  # turbulence in the ribbons
    gain: float  # overall brightness
    flare: float  # orange bias over blue
    horizon: float  # shadow radius, as a fraction of the eye
    tremble: float  # alert jitter
    lines: tuple[str, ...]
    # How far the lid has come down over the eye, 0 open to 1 shut. This is the
    # expression: sleeping is a narrow slit, coding is a focused stare.
    lid: float = 0.0


MOODS: dict[str, Mood] = {
    "idle": Mood(
        "idle",
        0.42,
        0.34,
        0.92,
        0.36,
        0.16,
        0.0,
        (
            "the eye is open.",
            "quiet on the hub. nothing is on fire.",
            "watching the shop, the queue and the house.",
            "left alone, I keep looking.",
        ),
        0.04,
    ),
    "listening": Mood(
        "listening",
        0.78,
        0.38,
        0.98,
        0.32,
        0.22,
        0.0,
        (
            "go ahead - I'm here.",
            "listening.",
            "that one I can route.",
            "wake word accepted.",
        ),
    ),
    "thinking": Mood(
        "thinking",
        1.70,
        0.95,
        1.02,
        0.52,
        0.18,
        0.0,
        (
            "weighing it.",
            "tracing the orbit back through memory.",
            "this one wants the architect.",
            "three failures in. asking for a rule instead.",
            "checking the gate before I answer.",
        ),
        0.20,
    ),
    "coding": Mood(
        "coding",
        1.25,
        0.62,
        1.00,
        0.28,
        0.15,
        0.0,
        (
            "writing the diff. holding still.",
            "one file at a time.",
            "this will read cleanly or it will not leave.",
            "naming the smallest change that works.",
        ),
        0.12,
    ),
    "speaking": Mood(
        "speaking",
        1.25,
        0.55,
        1.06,
        0.72,
        0.20,
        0.0,
        ("speaking.",),
    ),
    "verifying_code": Mood(
        "verifying_code",
        2.20,
        0.80,
        0.96,
        0.16,
        0.15,
        0.0,
        (
            "the gate is running.",
            "no artifact leaves unverified.",
            "ruff, then py_compile, then the mesh.",
        ),
        0.16,
    ),
    "print_complete": Mood(
        "print_complete",
        0.64,
        0.40,
        1.02,
        0.66,
        0.18,
        0.0,
        (
            "print complete. it is watertight.",
            "off the plate and into the queue.",
            "the duck dish lives.",
        ),
        0.06,
    ),
    "sleeping": Mood(
        "sleeping",
        0.12,
        0.08,
        0.90,
        0.22,
        0.12,
        0.0,
        (
            "sleeping. the queue is set to wake me.",
            "lights down; the watch continues.",
            "zzz. one ear still on the door.",
        ),
        0.62,
    ),
    "thermal_alert": Mood(
        "thermal_alert",
        2.60,
        1.25,
        1.10,
        0.92,
        0.24,
        1.0,
        (
            "78 C. backing off before it costs us.",
            "something is warm that should not be.",
            "throttling the batch jobs, keeping the eye up.",
        ),
        0.32,
    ),
}

# One pass through every face, for `--demo`. (state, seconds, spoken line)
DEMO: tuple[tuple[str, float, str | None], ...] = (
    ("idle", 5.0, None),
    ("listening", 3.0, None),
    ("thinking", 5.0, None),
    ("coding", 5.0, None),
    (
        "speaking",
        9.0,
        "Faraday online. The eye is open, the gate is armed, and the print queue is clear.",
    ),
    ("verifying_code", 4.0, None),
    ("print_complete", 4.0, None),
    ("sleeping", 5.0, None),
    ("thermal_alert", 3.5, None),
)

KEYS_LINE = (
    "  space pause   i idle   l listen   t think   c code   s speak   "
    "v verify   p print   z sleep   a alert   d demo   q quit"
)
# A narrow panel gets the short form rather than a hint cut off mid-word.
KEYS_SHORT = "  space pause   i l t c s v p z a = moods   d demo   q quit"


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(value, high))


def _lerp(
    a: tuple[int, int, int], b: tuple[int, int, int], t: float
) -> tuple[int, int, int]:
    t = _clamp(t)
    return (
        int(a[0] + (b[0] - a[0]) * t),
        int(a[1] + (b[1] - a[1]) * t),
        int(a[2] + (b[2] - a[2]) * t),
    )


def _scale(rgb: tuple[int, int, int], k: float) -> tuple[int, int, int]:
    return (
        min(255, int(rgb[0] * k)),
        min(255, int(rgb[1] * k)),
        min(255, int(rgb[2] * k)),
    )


def _smooth(t: float) -> float:
    """Smoothstep on 0..1, so a fade has no visible seam where it starts."""
    t = _clamp(t)
    return t * t * (3.0 - 2.0 * t)


def _hash01(a: int, b: int, seed: int) -> float:
    """Deterministic per-cell noise, so a frame is reproducible from a seed."""
    n = ((a * 73856093) ^ (b * 19349663) ^ (seed * 83492791)) & 0xFFFFFFFF
    n = ((n ^ (n >> 13)) * 1274126177) & 0xFFFFFFFF
    return ((n ^ (n >> 16)) & 0xFFFF) / 65535.0


def _load_termios():
    """POSIX terminal control, or None where it does not exist (Windows)."""
    try:
        import termios
    except ImportError:
        return None
    return termios


TERMIOS = _load_termios()


class StateListener:
    """A non-blocking read of the agent's pulse.

    The HUD owns the socket and the agent connects to it, so a HUD that is not
    running costs the agent one failed connect and nothing else. One line per
    connection: the newest mood replaces the last, and a missed pulse is simply
    a frame that looked like it did before.
    """

    def __init__(self, path: str) -> None:
        self.path = path
        self._server: socket.socket | None = None
        self._conn: socket.socket | None = None
        self._buffer = ""

    def start(self) -> bool:
        if not hasattr(socket, "AF_UNIX"):
            return False
        try:
            with contextlib.suppress(OSError):
                os.unlink(self.path)  # a socket left by a HUD that died
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(self.path)
            server.listen(1)
            server.setblocking(False)
        except OSError:
            return False
        self._server = server
        return True

    def poll(self) -> dict | None:
        """The newest pulse, or None. Never blocks, never raises."""
        if self._server is None:
            return None
        try:
            if self._conn is None:
                self._conn, _ = self._server.accept()
                self._conn.setblocking(False)
            chunk = self._conn.recv(4096)
            if not chunk:
                self._drop()
                return None
            self._buffer += chunk.decode("utf-8", "replace")
        except BlockingIOError:
            return None
        except OSError:
            self._drop()
            return None
        if "\n" not in self._buffer:
            return None
        line, _, self._buffer = self._buffer.partition("\n")
        self._drop()
        try:
            pulse = json.loads(line)
        except ValueError:
            return None
        return pulse if isinstance(pulse, dict) else None

    def _drop(self) -> None:
        if self._conn is not None:
            with contextlib.suppress(OSError):
                self._conn.close()
            self._conn = None

    def close(self) -> None:
        self._drop()
        if self._server is not None:
            with contextlib.suppress(OSError):
                self._server.close()
            self._server = None
        with contextlib.suppress(OSError):
            os.unlink(self.path)



def default_socket_path() -> str:
    """The agent's pulse socket; one definition, shared with faraday_ops.state."""
    from faraday_ops.state import socket_path

    return socket_path()


def _value_noise_periodic(u: float, v: float, period: int, seed: int) -> float:
    """Smooth value noise on a lattice that wraps every `period` cells in u."""
    iu, iv = math.floor(u), math.floor(v)
    fu, fv = u - iu, v - iv
    fu = fu * fu * (3.0 - 2.0 * fu)
    fv = fv * fv * (3.0 - 2.0 * fv)
    a0, a1 = iu % period, (iu + 1) % period
    n00 = _hash01(a0, iv, seed)
    n10 = _hash01(a1, iv, seed)
    n01 = _hash01(a0, iv + 1, seed)
    n11 = _hash01(a1, iv + 1, seed)
    top = n00 + (n10 - n00) * fu
    bottom = n01 + (n11 - n01) * fu
    return top + (bottom - top) * fv


_TEXTURES: dict[int, tuple[bytes, bytes]] = {}


def _filament_texture(seed: int) -> tuple[bytes, bytes]:
    """(filaments, knots), baked once per seed and shared by every HUD.

    Filaments are domain-warped fBm in (angle, radius), stored as 0..63 per
    texel, row-major by radius. Knots are one strength per angle bin, 0..63:
    most bins are empty, a few carry a streak.
    """
    cached = _TEXTURES.get(seed)
    if cached is not None:
        return cached
    fil = bytearray(TEX_A * TEX_R)
    for ri in range(TEX_R):
        rv = ri / TEX_R * 7.0
        for ai in range(TEX_A):
            au = ai / TEX_A
            # Domain warp: a low-frequency field bends the fine one, so the
            # strands curl instead of running in straight rays.
            warp = _value_noise_periodic(au * 5.0, rv * 0.6, 5, seed + 101) - 0.5
            u = au + 0.07 * warp
            total, amp, norm = 0.0, 1.0, 0.0
            for octave in range(4):
                period = 14 * (2**octave)
                total += amp * _value_noise_periodic(
                    u * period, rv * (1.6 * 2**octave), period, seed + octave * 17
                )
                norm += amp
                amp *= 0.55
            value = _smooth((total / norm - 0.30) / 0.45)
            fil[ri * TEX_A + ai] = int(value * 63.0)
    knots = bytearray(TEX_A)
    for ai in range(TEX_A):
        roll = _hash01(ai, 7, seed + 55)
        if roll > 0.80:
            knots[ai] = int(min(1.0, (roll - 0.80) / 0.20) * 63.0)
    result = (bytes(fil), bytes(knots))
    _TEXTURES[seed] = result
    return result


def _stop_colour(rho: float) -> tuple[float, float, float]:
    stops = NEBULA_STOPS
    if rho <= stops[0][0]:
        return tuple(float(c) for c in stops[0][1])  # type: ignore[return-value]
    for (r0, c0), (r1, c1) in zip(stops, stops[1:], strict=False):
        if rho <= r1:
            t = (rho - r0) / (r1 - r0)
            return tuple(a + (b - a) * t for a, b in zip(c0, c1, strict=True))  # type: ignore[return-value]
    return tuple(float(c) for c in stops[-1][1])  # type: ignore[return-value]


class NebulaHUD:
    """The eye. One instance owns its geometry, its clock and its mood."""

    def __init__(
        self,
        width: int = 88,
        height: int = 28,
        seed: int = 7,
        plain: bool = False,
        show_keys: bool = True,
        scale: float = GALAXY_SCALE,
    ) -> None:
        self.width = max(24, int(width))
        self.height = max(8, int(height))
        self.seed = seed
        self.scale = float(scale)
        self.plain = plain
        self.show_keys = show_keys

        self.clock = 0.0
        self.state = "idle"
        self.paused = False
        self.energy = 0.15  # smoothed excitement; drives drift and glow
        self.kick = 0.0  # a short pulse per spoken character
        self.ripples: list[float] = []
        self.speech = ""
        self.spoken = 0
        self._phase = 0.0  # integrated rotation, so a mood change never jumps

        self._attention = 0.0  # a prompt landed; the nebula leans in briefly
        self._speak_t0 = 0.0
        self._last_char = 0.0
        self._last_ripple = -1.0
        self.cps = 42.0  # characters per second while speaking
        self._fps = 0.0
        self._esc: dict[tuple[int, int, int], str] = {}
        self._demo_i = -1
        self._demo_t = 0.0
        self.demo = False
        self.rng = random.Random(seed)

        self._listener: StateListener | None = None
        self._build_lattice()

    # -- geometry ---------------------------------------------------------
    @property
    def centre_px(self) -> tuple[int, int, float]:
        """(x, y, radius) of the nebula in image pixels; radius is rho = 1."""
        return self._sx, self._sy, self._radius

    def _build_lattice(self) -> None:
        """Precompute everything about a pixel that does not move."""
        width = self.width
        pixels_h = self.height * 2
        # The white dwarf sits on one pixel: the upper half of the middle cell.
        self._sx = width // 2
        self._sy = 2 * (self.height // 2)
        self._radius = max(4.0, self.scale * min(width, pixels_h) / 2.0)
        radius = self._radius
        fil, knots = _filament_texture(self.seed)
        self._fil = fil
        self._knots = knots

        # Ring geometry: the inner disc is tilted and slightly flattened; the
        # outer disc is offset and tilted the other way, as in the Helix.
        c1, s1 = math.cos(-0.35), math.sin(-0.35)
        c2, s2 = math.cos(0.60), math.sin(0.60)
        edge_x = max(3.0, width * 0.10)
        edge_y = max(3.0, pixels_h * 0.10)

        self._active: list[int] = []
        self._a0: list[int] = []  # texture angle index
        self._a2: list[int] = []  # angle index for the outer ring's texture
        self._rrow: list[int] = []  # texture row offset (radius)
        self._wrot: list[float] = []  # angular speed, texture units per phase
        self._rho: list[float] = []
        self._ring1: list[float] = []
        self._ring2: list[float] = []
        self._cavity: list[float] = []
        self._halo: list[float] = []
        self._knot_w: list[float] = []
        self._base: list[tuple[float, float, float]] = []
        two_pi = 2.0 * math.pi
        for py in range(pixels_h):
            for px in range(width):
                dx = (px - self._sx) / radius
                dy = (py - self._sy) / radius
                u1 = dx * c1 + dy * s1
                v1 = (-dx * s1 + dy * c1) / 0.92
                rho = math.hypot(u1, v1)
                ox, oy = dx - 0.05, dy + 0.04
                u2 = ox * c2 + oy * s2
                v2 = (-ox * s2 + oy * c2) / 0.80
                rho2 = math.hypot(u2, v2)
                fade = min(
                    _smooth(min(px, width - 1 - px) / edge_x),
                    _smooth(min(py, pixels_h - 1 - py) / edge_y),
                )
                ring1 = math.exp(-(((rho - 0.68) / 0.13) ** 2)) * fade
                ring2 = 0.40 * math.exp(-(((rho2 - 0.92) / 0.11) ** 2)) * fade
                cavity = 0.10 * math.exp(-((rho / 0.50) ** 4)) * fade
                halo = 0.085 * math.exp(-(((rho - 1.18) / 0.30) ** 2)) * fade
                knot = 0.55 * math.exp(-(((rho - 0.53) / 0.06) ** 2)) * fade
                if ring1 + ring2 + cavity + halo + knot < 0.004:
                    continue
                idx = py * width + px
                angle = math.atan2(v1, u1) % two_pi
                self._active.append(idx)
                self._a0.append(int(angle / two_pi * TEX_A) % TEX_A)
                angle2 = math.atan2(v2, u2) % two_pi
                self._a2.append((int(angle2 / two_pi * TEX_A) + TEX_A // 3) % TEX_A)
                self._rrow.append(min(TEX_R - 1, int(rho / TEX_REACH * TEX_R)) * TEX_A)
                # Differential rotation: the inner gas turns faster than the rim.
                self._wrot.append((0.10 + 0.14 / (rho + 0.35)) * TEX_A / two_pi)
                self._rho.append(rho)
                self._ring1.append(ring1)
                self._ring2.append(ring2)
                self._cavity.append(cavity)
                self._halo.append(halo)
                self._knot_w.append(knot)
                self._base.append(_stop_colour(rho))

        # Stars: a sparse sky, each with its own phase. Stored per cell.
        self._stars: list[float] = []
        self._heroes: list[tuple[int, int, float]] = []
        for row in range(self.height):
            for col in range(width):
                roll = _hash01(col, row, self.seed)
                self._stars.append(roll if roll < 0.03 else 0.0)
                if _hash01(col, row, self.seed + 9) < 0.0015:
                    self._heroes.append(
                        (col, row, 0.55 + 0.45 * _hash01(col, row, self.seed + 3))
                    )
        self._heroes = self._heroes[:6]
        self._count = width * pixels_h
        self._tone = [1.0 - math.exp(-TONE_K * (i / 255.0) * 3.0) for i in range(256)]

    # -- state ------------------------------------------------------------
    @property
    def mood(self) -> Mood:
        return MOODS[self.state]

    def set_state(self, name: str) -> None:
        key = name.strip().lower()
        if key not in MOODS:
            raise KeyError(f"unknown state {name!r}; choose from {', '.join(MOODS)}")
        if key != self.state:
            self.state = key
            self._attention = min(1.0, self._attention + 0.12)
            if key != "speaking":
                self.speech = ""
                self.spoken = 0
                self.ripples.clear()

    def attach_state_socket(self, path: str | None = None) -> bool:
        """Take the mood from the agent's pulse. False when AF_UNIX is absent."""
        self._listener = StateListener(path or default_socket_path())
        return self._listener.start()

    def _follow(self) -> None:
        """One non-blocking look at the socket. A silent agent changes nothing."""
        if self._listener is None:
            return
        pulse = self._listener.poll()
        if not pulse:
            return
        mood = str(pulse.get("mood") or "").strip().lower()
        if mood in MOODS and mood != self.state:
            self.demo = False
            self.set_state(mood)

    def close(self) -> None:
        """Release the state socket, if this HUD took one."""
        if self._listener is not None:
            self._listener.close()
            self._listener = None

    def speak(self, text: str) -> None:
        """Type a line out loud, one ripple every few characters."""
        self.speech = " ".join(text.split())
        self.spoken = 0
        self._speak_t0 = self.clock
        self._last_char = self.clock
        self._last_ripple = self.clock
        self._attention = 1.0
        self.state = "speaking"

    def stream(self, text: str) -> None:
        """Show a response as it arrives without retyping it from the start.

        `speak` is for a completed line: it resets the typewriter. A streamed
        chunk updates the whole visible line and marks it already spoken; the
        idle timer settles the mood after the last chunk. Each new chunk still
        sends a ripple, so a prompt visibly reaches the nebula token by token.
        """
        previous = self.speech
        self.speech = " ".join((text or "").split())
        self.spoken = len(self.speech)
        self._last_char = self.clock
        self.state = "speaking"
        if self.speech and self.speech != previous:
            self._attention = min(1.0, self._attention + 0.18)
            if self.clock - self._last_ripple >= 0.05:
                self.ripples.append(self.clock)
                self._last_ripple = self.clock
            self.kick = min(1.0, self.kick + 0.12)

    def begin_demo(self) -> None:
        """Hand the mood over to the demo cycle; keys take it back."""
        self.demo = True
        self._demo_i = -1
        self._demo_t = 0.0

    def _advance_demo(self, dt: float) -> None:
        if self._demo_i < 0:
            self._demo_i = 0
            self._enter_demo()
        self._demo_t += dt
        if self._demo_t >= DEMO[self._demo_i % len(DEMO)][1]:
            self._demo_t = 0.0
            self._demo_i += 1
            self._enter_demo()

    def _enter_demo(self) -> None:
        state, _, text = DEMO[self._demo_i % len(DEMO)]
        self.set_state(state)
        if text:
            self.speak(text)

    def _spin(self) -> float:
        mood = self.mood
        return mood.spin * (0.70 + 0.55 * self.energy + 1.20 * self.kick + 0.16 * self._attention)

    def update(self, dt: float) -> None:
        dt = min(dt, 0.25)
        if self.paused:
            return
        self.clock += dt
        if self.demo:
            self._advance_demo(dt)

        hot = self.state in ("thinking", "speaking", "thermal_alert", "verifying_code")
        target = 0.95 if hot else 0.15
        self.energy += (target - self.energy) * min(1.0, dt * 3.0)
        self.kick *= math.exp(-dt * 2.4)
        self._attention *= math.exp(-dt * 0.8)
        self._phase += self._spin() * dt

        if self.state == "speaking" and self.speech:
            want = min(
                len(self.speech), int((self.clock - self._speak_t0) * self.cps) + 1
            )
            while self.spoken < want:
                if self.speech[self.spoken] != " ":
                    # One ripple every few characters reads as a wave without
                    # making every frame walk a long ripple list.
                    if self.clock - self._last_ripple >= 0.055:
                        self.ripples.append(self.clock)
                        self._last_ripple = self.clock
                    self._last_char = self.clock
                    self.kick = min(1.0, self.kick + 0.22)
                self.spoken += 1
            # Outside the demo, a finished line settles back to idle.
            if (
                not self.demo
                and self.spoken >= len(self.speech)
                and self.clock - self._last_char > 1.8
            ):
                self.set_state("idle")

        cutoff = self.clock - 2.6
        if self.ripples and self.ripples[0] < cutoff:
            self.ripples = [at for at in self.ripples if at >= cutoff]

    # -- the image --------------------------------------------------------
    def _render_image(self) -> tuple[list[tuple[int, int, int]], list[float]]:
        """(rgb per pixel, brightness per pixel), row-major, two rows per cell."""
        t = self.clock
        mood = self.mood
        n = self._count
        black = (0, 0, 0)
        rgb: list[tuple[int, int, int]] = [black] * n
        bright = [0.0] * n

        breath = 1.0 + 0.06 * math.sin(t * 2.0 * math.pi / 9.0)
        gain = (
            mood.gain
            * breath
            * (1.0 - 0.80 * mood.lid)
            * (1.0 + 0.15 * self.kick + 0.10 * self._attention)
        )
        if mood.tremble:
            gain *= 1.0 + 0.10 * mood.tremble * math.sin(t * 23.0) * math.sin(t * 7.0)
        # flare: the ring runs warmer, the cavity dimmer, and the reverse.
        ring_w = gain * (0.80 + 0.40 * mood.flare)
        cav_w = gain * (1.20 - 0.40 * mood.flare)
        knot_w = gain * (0.70 + 0.60 * mood.chaos)
        # Contrast of the filaments follows the mood's turbulence.
        contrast = 1.10 + 0.60 * mood.chaos
        flut = [_clamp(0.5 + (i / 63.0 - 0.5) * contrast) for i in range(64)]
        heat = 0.55 * mood.tremble
        phase = self._phase
        fil, knots = self._fil, self._knots
        tone = self._tone
        ripples = tuple(t - at for at in self.ripples if 0.0 <= t - at <= 2.6)
        sweep = None
        if self.state == "verifying_code":
            sweep = int((t * 0.45 % 1.0) * TEX_A)

        a0s, a2s, rrows, wrots = self._a0, self._a2, self._rrow, self._wrot
        ring1s, ring2s, cavs, halos, knws = (
            self._ring1,
            self._ring2,
            self._cavity,
            self._halo,
            self._knot_w,
        )
        rhos, bases = self._rho, self._base
        for k, idx in enumerate(self._active):
            shift = int(wrots[k] * phase)
            ai = (a0s[k] - shift) % TEX_A
            row = rrows[k]
            f = flut[fil[row + ai]]
            f2 = flut[fil[row + (a2s[k] - shift) % TEX_A]]
            d = (
                cavs[k] * cav_w * (0.65 + 0.35 * f)
                + ring1s[k] * ring_w * (0.22 + 0.95 * f)
                + ring2s[k] * ring_w * (0.10 + 0.90 * f2)
                + halos[k] * gain * (0.55 + 0.45 * f2)
                + knws[k] * knot_w * knots[ai] / 63.0
            )
            if ripples:
                rho = rhos[k]
                for age in ripples:
                    wave = 0.15 + age * 0.55
                    d += 0.45 * gain * math.exp(-(((rho - wave) / 0.07) ** 2)) * math.exp(-age * 1.15)
            if sweep is not None:
                gap = abs(ai - sweep)
                gap = min(gap, TEX_A - gap)
                if gap < 24:
                    d += 0.45 * ring1s[k] * (1.0 - gap / 24.0)
            if d <= 0.002:
                continue
            level = tone[min(255, int(d * 85.0))]
            base = bases[k]
            if heat:
                base = (
                    base[0] + (ALERT_RED[0] - base[0]) * heat,
                    base[1] + (ALERT_RED[1] - base[1]) * heat,
                    base[2] + (ALERT_RED[2] - base[2]) * heat,
                )
            rgb[idx] = (int(base[0] * level), int(base[1] * level), int(base[2] * level))
            bright[idx] = level

        self._draw_dwarf(rgb, bright, t)
        return rgb, bright

    def _draw_dwarf(self, rgb, bright, t: float) -> None:
        """The white dwarf: one hot pixel with a faint glow, slowly pulsing."""
        pulse = 0.88 + 0.12 * math.sin(t * 1.7) * (0.6 + self.mood.horizon)
        dim = 1.0 - 0.6 * self.mood.lid
        width, pixels_h = self.width, self.height * 2
        for oy in (-1, 0, 1):
            for ox in (-1, 0, 1):
                x, y = self._sx + ox, self._sy + oy
                if not (0 <= x < width and 0 <= y < pixels_h):
                    continue
                share = 1.0 if (ox, oy) == (0, 0) else (0.30 if ox == 0 or oy == 0 else 0.12)
                k = share * pulse * dim
                idx = y * width + x
                old = rgb[idx]
                rgb[idx] = (
                    min(255, int(old[0] + (WHITE_HOT[0] - old[0]) * k)),
                    min(255, int(old[1] + (WHITE_HOT[1] - old[1]) * k)),
                    min(255, int(old[2] + (WHITE_HOT[2] - old[2]) * k)),
                )
                bright[idx] = max(bright[idx], k)

    def image(self) -> list[list[tuple[int, int, int]]]:
        """The current picture as rows of pixels, two pixel rows per cell."""
        rgb, _ = self._render_image()
        w = self.width
        return [rgb[y * w : (y + 1) * w] for y in range(self.height * 2)]

    # -- cells ------------------------------------------------------------
    def frame(self) -> list[list[tuple[str, tuple[int, int, int]]]]:
        """The current picture as (glyph, colour) cells of ASCII code art.

        Each cell covers two image pixels, one above the other. The denser of
        the two picks the glyph from the ramp; the colour is that pixel's hue,
        lifted so faint gas still reads as its colour while the glyph carries
        the density. The standalone screen and the Textual widgets both call
        this, so there is one picture, not two.
        """
        rgb, bright = self._render_image()
        w = self.width
        top_glyph = len(RAMP) - 1
        grid: list[list[tuple[str, tuple[int, int, int]]]] = []
        blank = (" ", (0, 0, 0))
        for row in range(self.height):
            cells: list[tuple[str, tuple[int, int, int]]] = []
            upper = 2 * row * w
            lower = upper + w
            for col in range(w):
                la, lb = bright[upper + col], bright[lower + col]
                level = 0.6 * max(la, lb) + 0.4 * min(la, lb)
                index = min(top_glyph, int(level * top_glyph + 0.35))
                if index <= 0:
                    cells.append(blank)
                    continue
                source = rgb[upper + col] if la >= lb else rgb[lower + col]
                peak = max(la, lb, 1e-6)
                lift = (0.40 + 0.60 * level) / peak
                colour = (
                    min(255, int(source[0] * lift)),
                    min(255, int(source[1] * lift)),
                    min(255, int(source[2] * lift)),
                )
                cells.append((RAMP[index], colour))
            grid.append(cells)
        self._draw_stars(grid, bright)
        # The white dwarf is a star, so it gets a star's mark, not a gas glyph.
        dwarf = bright[self._sy * w + self._sx]
        grid[self._sy // 2][self._sx] = ("*", _scale(WHITE_HOT, max(0.45, dwarf)))
        return grid

    def _draw_stars(self, grid, bright) -> None:
        """A sparse field behind the gas; each star keeps its own twinkle."""
        t = self.clock
        w = self.width
        sky = 0.06
        dim = 1.0 - 0.5 * self.mood.lid
        for idx, star in enumerate(self._stars):
            if not star:
                continue
            row, col = divmod(idx, w)
            gas = max(bright[2 * row * w + col], bright[(2 * row + 1) * w + col])
            if gas > sky:
                continue
            phase = star * 997.0
            speed = 0.5 + star * 60.0
            pulse = 0.5 + 0.5 * math.sin(t * speed + phase)
            glint = 0.5 + 0.5 * math.sin(t * speed * 2.3 + phase * 1.7)
            twinkle = 0.30 + 0.70 * pulse * (0.55 + 0.45 * glint)
            if star < 0.006:
                glyph, k = ("+" if twinkle > 0.5 else (".")), 0.95
            else:
                glyph, k = ".", 0.55
            colour = _scale(_lerp(STAR_BLUE, WHITE_HOT, 0.3 if star < 0.006 else 0.1), k * twinkle * dim)
            grid[row][col] = (glyph, colour)
        for col, row, strength in self._heroes:
            gas = max(bright[2 * row * w + col], bright[(2 * row + 1) * w + col])
            if gas > sky:
                continue
            twinkle = 0.55 + 0.45 * math.sin(t * (1.1 + strength) + col * 0.7 + row * 1.3)
            grid[row][col] = ("*", _scale(WHITE_HOT, (0.55 + 0.45 * strength) * twinkle * dim))
            for dc in (-1, 1):
                x = col + dc
                if 0 <= x < w and grid[row][x][0] == " ":
                    grid[row][x] = (".", _scale(WHITE_HOT, 0.35 * strength * twinkle * dim))

    # -- output -----------------------------------------------------------
    def _escape(self, rgb: tuple[int, int, int]) -> str:
        # Quantise so the same colour reuses one escape and runs coalesce.
        key = (rgb[0] // 6 * 6, rgb[1] // 6 * 6, rgb[2] // 6 * 6)
        code = self._esc.get(key)
        if code is None:
            code = f"\x1b[38;2;{key[0]};{key[1]};{key[2]}m"
            self._esc[key] = code
        return code

    def _paint(self, grid) -> list[str]:
        lines = []
        for row in grid:
            if self.plain:
                lines.append("".join(cell[0] for cell in row))
                continue
            parts = []
            last = None
            for glyph, colour in row:
                if glyph == " ":
                    parts.append(glyph)
                    continue
                code = self._escape(colour)
                if code != last:
                    parts.append(code)
                    last = code
                parts.append(glyph)
            parts.append("\x1b[0m")
            lines.append("".join(parts))
        return lines

    def _caption(self) -> tuple[str, str]:
        if self.state == "speaking" and self.speech:
            shown = self.speech[: self.spoken]
            typing = self.spoken < len(self.speech)
            return shown, ("|" if typing else "")
        mood = self.mood
        line = mood.lines[int(self.clock / 4.5) % len(mood.lines)]
        return f'"{line}"', ""

    def _line(self, text: str, rgb: tuple[int, int, int]) -> str:
        """One row of words, on a band of ink, readable over any background."""
        if self.plain:
            return text
        return (
            f"\x1b[48;2;{BACKING[0]};{BACKING[1]};{BACKING[2]}m"
            f"\x1b[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m{text}\x1b[0m"
        )

    def render(self, fps: float = 0.0) -> list[str]:
        if fps:
            self._fps = self._fps * 0.9 + fps * 0.1

        lines = self._paint(self.frame())
        lines.append("")

        # The bar names the avatar and nothing else: which mood is on screen is
        # told by the motion and by what he says, not by a label.
        left = "  FARADAY  |  GOD'S EYE NEBULA"
        right = f"{self._fps:5.1f} fps  " if self._fps else ""
        pad = max(1, self.width - len(left) - len(right))
        lines.append(self._line(left + " " * pad + right, TITLE_TEXT))

        caption, caret = self._caption()
        room = self.width - 4
        if len(caption) > room:
            caption = caption[: room - 3] + "..."
        lines.append(self._line(f"  {caption}{caret}", CAPTION_TEXT))

        if self.show_keys:
            hint = KEYS_LINE if self.width >= len(KEYS_LINE) else KEYS_SHORT
            lines.append(self._line(hint[: self.width], HINT_TEXT))
        return lines

    # -- loops ------------------------------------------------------------
    def draw(self, clear: bool = True) -> bool:
        """Write one frame. False means the reader went away (piped to head)."""
        body = "\n".join(self.render())
        try:
            if clear:
                sys.stdout.write("\x1b[H" + body + "\x1b[J")
            else:
                sys.stdout.write(body + "\n")
            sys.stdout.flush()
        except BrokenPipeError:
            # The reader closed the pipe: point stdout at devnull so the flush at
            # interpreter exit does not print a second traceback.
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
            return False
        return True

    def film(self, frames: int = 1, fps: float = 24.0, clear: bool = False) -> int:
        """Render without a keyboard: for a shared log, a smoke test, or a pipe."""
        dt = 1.0 / max(1.0, fps)
        for _ in range(max(1, frames)):
            self._follow()
            self.update(dt)
            if not self.draw(clear=clear):
                return 0
        return 0

    def run(self) -> int:
        """Interactive loop. Returns an exit code."""
        fd = None
        saved = None
        if TERMIOS is not None:
            try:
                fd = sys.stdin.fileno()
                saved = TERMIOS.tcgetattr(fd)
                raw = TERMIOS.tcgetattr(fd)
                raw[3] &= ~(TERMIOS.ICANON | TERMIOS.ECHO)
                TERMIOS.tcsetattr(fd, TERMIOS.TCSANOW, raw)
            except (OSError, TERMIOS.error):  # not a tty: keys are optional
                fd = None

        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[2J")
        sys.stdout.flush()
        last = time.monotonic()
        try:
            while True:
                now = time.monotonic()
                dt = now - last
                last = now
                self._follow()
                self.update(dt)
                if not self.draw():
                    break
                key = self._read_key(fd)
                if key == "q":
                    break
                self._handle_key(key)
                frame_ms = (time.monotonic() - now) * 1000.0
                budget = max(0.0, 1.0 / 24.0 - frame_ms / 1000.0)
                time.sleep(budget)
                if self._fps:
                    self._fps = self._fps * 0.92 + (1000.0 / max(frame_ms, 1.0)) * 0.08
        except KeyboardInterrupt:
            pass
        finally:
            sys.stdout.write("\x1b[0m\x1b[?25h\x1b[?1049l")
            sys.stdout.flush()
            if fd is not None and saved is not None and TERMIOS is not None:
                try:
                    TERMIOS.tcsetattr(fd, TERMIOS.TCSANOW, saved)
                except TERMIOS.error:
                    saved = None  # the terminal is gone; nothing to restore
        return 0

    def _read_key(self, fd) -> str | None:
        if os.name == "nt":
            try:
                import msvcrt
            except ImportError:
                return None
            if msvcrt.kbhit():
                ch = msvcrt.getwch()
                return ch if ch.isprintable() else None
            return None
        if fd is None:
            return None
        import select

        ready, _, _ = select.select([sys.stdin], [], [], 0)
        if not ready:
            return None
        ch = sys.stdin.read(1)
        return ch if ch and ch.isprintable() else None

    def _handle_key(self, key: str | None) -> None:
        if not key:
            return
        if key == " ":
            self.paused = not self.paused
        elif key == "i":
            self.demo = False
            self.set_state("idle")
        elif key == "l":
            self.demo = False
            self.set_state("listening")
        elif key == "t":
            self.demo = False
            self.set_state("thinking")
        elif key == "c":
            self.demo = False
            self.set_state("coding")
        elif key == "v":
            self.demo = False
            self.set_state("verifying_code")
        elif key == "p":
            self.demo = False
            self.set_state("print_complete")
        elif key == "z":
            self.demo = False
            self.set_state("sleeping")
        elif key == "a":
            self.demo = False
            self.set_state("thermal_alert")
        elif key == "s":
            self.demo = False
            spoken = (
                "The gate is armed. Nothing leaves this hub unverified.",
                "Print queue is clear, and the duck dish is watertight.",
                "I have been thinking about the margin on that dish.",
                "Listening. The house is quiet and the GPUs are cool.",
            )
            self.speak(self.rng.choice(spoken))
        elif key == "d":
            if self.demo:
                self.demo = False
            else:
                self.begin_demo()


def _terminal_size(args: argparse.Namespace) -> tuple[int, int]:
    if args.width and args.height:
        return args.width, args.height
    size = shutil.get_terminal_size(fallback=(88, 32))
    width = args.width or max(40, min(size.columns - 1, 130))
    height = args.height or max(10, size.lines - 5)
    return width, height


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nebula_hud",
        description="Faraday's God's Eye Nebula, in the terminal.",
    )
    parser.add_argument(
        "--width", type=int, default=0, help="art width in cells (0: fit terminal)"
    )
    parser.add_argument(
        "--height", type=int, default=0, help="art height in cells (0: fit terminal)"
    )
    parser.add_argument(
        "--state", default="idle", choices=sorted(MOODS), help="starting mood"
    )
    parser.add_argument(
        "--speak", metavar="TEXT", default=None, help="type a line, with ripples"
    )
    parser.add_argument(
        "--demo", action="store_true", help="cycle every mood, hands free"
    )
    parser.add_argument(
        "--frames", type=int, default=0, help="render N frames and exit (0: live)"
    )
    parser.add_argument(
        "--fps", type=float, default=24.0, help="target frames per second"
    )
    parser.add_argument(
        "--plain", action="store_true", help="no ANSI colour (pipes, logs)"
    )
    parser.add_argument("--seed", type=int, default=7, help="star field and spark seed")
    parser.add_argument("--no-keys", action="store_true", help="hide the key hint line")
    parser.add_argument(
        "--follow",
        action="store_true",
        help="take the mood from the agent's pulse instead of the keys",
    )
    parser.add_argument(
        "--socket",
        default=None,
        metavar="PATH",
        help="state socket (default: $FARADAY_HUD_SOCKET, else a private per-user path)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    width, height = _terminal_size(args)
    hud = NebulaHUD(
        width=width,
        height=height,
        seed=args.seed,
        plain=args.plain or not sys.stdout.isatty(),
        show_keys=not args.no_keys,
    )
    hud.set_state(args.state)
    if args.demo:
        hud.begin_demo()
    if args.speak:
        hud.speak(args.speak)

    if args.follow:
        hud.attach_state_socket(args.socket)

    interactive = sys.stdin.isatty() and sys.stdout.isatty() and not args.frames
    try:
        if not interactive:
            return hud.film(frames=args.frames or 1, fps=args.fps, clear=False)
        return hud.run()
    finally:
        hud.close()


if __name__ == "__main__":
    raise SystemExit(main())
