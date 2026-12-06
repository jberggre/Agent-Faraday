"""Sparky's humanoid electric face, ported to NumPy.

``render`` evaluates one frame of `.nebula-src/src/nebula/sparky.ts` including the
screen-space mapping, tremor, breathing, glyph ramp, cell seed and speech/gaze/blink
state that the TypeScript field wrapper supplies. The frame is returned as the
``(glyphs, colours)`` pair used by ``HelixField.cells()``.

Not ported
----------
- Interactive ripples, orbiting satellites, communing overlays and persona morphs:
  the render signature has no arguments for them, so their contributions are zero.
- Background starfield, vortex glyphs and alpha: the TypeScript field wrapper
  owns them. Empty cells use ``params.palette.bg``; alpha is not part of the
  ``uint8`` RGB output.
- Reduced-motion scaling: the render signature has no reduced-motion flag.
- Phase-specific blink, gaze and speech cadence need a phase name that the
  render signature does not carry, so the dominant mood weight in ``params``
  selects the phase used for those scalars and for ``PHASE_META``'s ramp.
"""
from __future__ import annotations

import math

import numpy as np

from .face_palettes import AvatarThemeColors
from .face_phases import NebulaPhase, PhaseParameters, PHASE_META, PHASE_ORDER

_HOT_RED = np.array((255.0, 76.0, 32.0))
_WHITE_CORE = np.array((245.0, 252.0, 255.0))
_ORANGE_BRIGHT = np.array((255.0, 176.0, 64.0))

_SPEECH_RATES: dict[NebulaPhase, tuple[float, float, float, float]] = {
    "idle": (6.8, 1.45, 0.72, 0.22),
    "thinking": (5.4, 1.15, 0.68, 0.34),
    "wonder": (4.9, 1.05, 0.74, 0.28),
    "affection": (5.8, 1.25, 0.76, 0.20),
    "excited": (10.6, 2.35, 1.00, 0.10),
    "melancholy": (3.9, 0.82, 0.54, 0.42),
    "overheating": (11.4, 2.40, 0.94, 0.16),
    "sleeping": (3.2, 0.65, 0.42, 0.46),
}

_THOUGHT_ORB_DRIFTS = ((0.02, 0.02), (0.03, 0.025))


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _clamp_scalar(value: float, low: float, high: float) -> float:
    return min(max(value, low), high)


def _smoothstep_scalar(edge0: float, edge1: float, x: float) -> float:
    if edge1 == edge0:
        return 0.0 if x < edge0 else 1.0
    t = _clamp_scalar((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _smoothstep(edge0, edge1, x):
    low = np.asarray(edge0)
    high = np.asarray(edge1)
    width = high - low
    degenerate = width == 0.0
    safe_width = np.where(degenerate, 1.0, width)
    t = np.clip((x - low) / safe_width, 0.0, 1.0)
    t = np.where(degenerate, np.where(x < low, 0.0, 1.0), t)
    return t * t * (3.0 - 2.0 * t)


def _rgb(value) -> np.ndarray:
    return np.array((value.r, value.g, value.b), dtype=np.float64)


def _mix(a, b, t) -> np.ndarray:
    return np.asarray(a, dtype=np.float64) + (
        np.asarray(b, dtype=np.float64) - np.asarray(a, dtype=np.float64)
    ) * np.asarray(t, dtype=np.float64)[..., None]


def _electric_noise(x: np.ndarray, y: np.ndarray, t: float) -> np.ndarray:
    a = np.sin(x * 4.1 + t * 2.4 + np.cos(y * 3.7 - t * 1.8))
    b = np.cos(y * 5.8 - t * 2.1 + np.sin(x * 4.9 + t * 2.6)) * 0.55
    return (a + b) / 1.55


def _moods(params: PhaseParameters) -> dict[str, float]:
    idle = _clamp_scalar(params.idle_calm, 0.0, 1.0)
    wonder = _clamp_scalar(params.wonder_weight, 0.0, 1.0)
    affection = _clamp_scalar(params.affection_weight, 0.0, 1.0)
    melancholy = _clamp_scalar(params.melancholy_weight, 0.0, 1.0)
    sleep = _clamp_scalar((0.35 - params.eyelid_openness) / 0.22, 0.0, 1.0)
    overheat = _clamp_scalar((params.brow_furrow - 0.2) / 0.6, 0.0, 1.0)
    excited = _clamp_scalar(
        ((params.smile_curve - 0.45) / 0.5) * (1.0 - affection), 0.0, 1.0
    )
    thinking = _clamp_scalar(
        (1.0 - idle)
        * (1.0 - sleep)
        * (1.0 - overheat)
        * (1.0 - excited * 0.85)
        * (1.0 - wonder)
        * (1.0 - affection)
        * (1.0 - melancholy),
        0.0,
        1.0,
    )
    return {
        "idle": idle,
        "thinking": thinking,
        "wonder": wonder,
        "affection": affection,
        "excited": excited,
        "melancholy": melancholy,
        "overheating": overheat,
        "sleeping": sleep,
    }


def _dominant_phase(moods: dict[str, float]) -> NebulaPhase:
    return max(PHASE_ORDER, key=lambda phase: moods[phase])


def _blink_factor(t: float, phase: NebulaPhase) -> float:
    if phase == "sleeping":
        wave = math.sin(t * 0.55) * math.sin(t * 0.23 + 1.1)
        return ((wave - 0.86) / 0.14) * 0.42 if wave > 0.86 else 0.0

    periods = {
        "idle": 5.8,
        "wonder": 7.4,
        "affection": 5.2,
        "melancholy": 6.8,
        "excited": 3.8,
        "overheating": 6.4,
    }
    durations = {
        "idle": 0.3,
        "melancholy": 0.42,
        "affection": 0.34,
        "excited": 0.2,
        "overheating": 0.16,
    }
    period = periods.get(phase, 4.9)
    duration = durations.get(phase, 0.26)
    cycle_index = math.floor(t / period)
    jitter = math.sin(cycle_index * 12.9898) * 0.45
    local_t = t - cycle_index * period - period * 0.55 - jitter
    if local_t < 0.0 or local_t > duration:
        return 0.0
    return math.sin((local_t / duration) * math.pi) ** 1.6


def _gaze(t: float, params: PhaseParameters, phase: NebulaPhase) -> tuple[float, float]:
    w = params.gaze_wander_speed
    amp = params.gaze_wander_amp
    if phase == "idle":
        return math.sin(t * w * 0.5) * amp * 0.65, math.cos(t * w * 0.37) * amp * 0.35
    if phase == "thinking":
        saccade = math.tanh(math.sin(t * w * 0.62) * 2.1)
        return (
            saccade * amp + math.sin(t * w * 1.3) * amp * 0.25,
            -0.03 + math.cos(t * w * 0.47 + 0.8) * amp * 0.55,
        )
    if phase == "wonder":
        return (
            math.sin(t * w * 0.58) * amp * 0.95,
            -0.048 + math.sin(t * w * 0.36 + 0.6) * amp * 0.32,
        )
    if phase == "affection":
        return (
            math.sin(t * w * 0.6) * amp * 0.5,
            0.008 + math.cos(t * w * 0.45) * amp * 0.25,
        )
    if phase == "melancholy":
        return (
            math.sin(t * w * 0.45) * amp * 0.72,
            0.068 + math.sin(t * w * 0.3 + 1.1) * amp * 0.22,
        )
    if phase == "excited":
        return math.sin(t * w * 0.85) * amp, math.sin(t * w * 1.7) * amp * 0.48
    if phase == "overheating":
        return math.sin(t * w * 2.4) * amp * 0.45, math.cos(t * w * 1.9) * amp * 0.25
    return math.sin(t * w * 0.7) * amp, math.cos(t * w * 0.5) * amp * 0.5


def _speech(t: float, phase: NebulaPhase, blend: float) -> tuple[float, float, float, float]:
    blend = _clamp_scalar(float(blend), 0.0, 1.0)
    if blend <= 0.001:
        return 0.0, 0.0, 0.0, 0.0
    syllable_rate, phrase_rate, intensity, pause_duty = _SPEECH_RATES.get(
        phase, (7.2, 1.65, 0.78, 0.25)
    )
    phrase_wave = (
        0.52
        + 0.34 * math.sin(t * phrase_rate)
        + 0.24 * math.cos(t * phrase_rate * 0.57 + 1.4)
    )
    phrase_gate = _smoothstep_scalar(pause_duty, pause_duty + 0.24, phrase_wave)
    raw_syllable = (
        0.5
        + 0.35 * math.sin(t * syllable_rate)
        + 0.22 * math.sin(t * syllable_rate * 1.73 + 0.9)
        + 0.14 * math.cos(t * syllable_rate * 2.41 - 0.5)
    )
    syllable = _clamp_scalar(raw_syllable, 0.0, 1.0) * phrase_gate
    level = _clamp_scalar(
        (0.28 + 0.72 * syllable) * phrase_gate * intensity * blend, 0.0, 1.0
    )
    vowel_width = (
        math.sin(t * (syllable_rate * 0.58) + math.cos(t * 2.1)) * phrase_gate * blend
    )
    return level, syllable * blend, vowel_width, t * (2.6 + syllable_rate * 0.32)


def render(
    params: PhaseParameters,
    *,
    t: float,
    cols: int,
    rows: int,
    theme: AvatarThemeColors,
    speech_level: float = 0.0,
    cell_aspect: float = 0.5,
) -> tuple[np.ndarray, np.ndarray]:
    """Return one deterministic Sparky frame as ``(glyphs, colours)``."""
    cols_i = max(1, int(cols))
    rows_i = max(1, int(rows))
    aspect = max(float(cell_aspect), 1e-9)
    half_cols = cols_i / 2.0
    half_rows = rows_i / 2.0
    scale = max(min(half_cols * aspect, half_rows) * 0.86, 1e-9)

    col_index = np.arange(cols_i, dtype=np.float64)[None, :]
    row_index = np.arange(rows_i, dtype=np.float64)[:, None]
    nx = (col_index - half_cols) * aspect / scale
    ny = (row_index - half_rows) / scale
    grid_x, grid_y = np.broadcast_arrays(nx, ny)

    hash_value = np.sin(col_index * 127.1 + row_index * 311.7) * 43758.5453123
    cell_seed = hash_value - np.floor(hash_value)

    breath_wave = math.sin(t * params.breath_rate)
    breath_scale = 1.0 + breath_wave * params.breath_amp
    if abs(breath_scale) < 1e-9:
        breath_scale = 1e-9
    sx = grid_x / breath_scale
    sy = grid_y / breath_scale
    if params.tremor > 0.01:
        jitter_freq = t * 27.0
        sx = sx + np.sin(jitter_freq + grid_y * 9.3) * params.tremor * 0.022
        sy = sy + np.cos(jitter_freq * 1.17 + grid_x * 8.7) * params.tremor * 0.022

    moods = _moods(params)
    idle_w = moods["idle"]
    thinking_w = moods["thinking"]
    wonder_w = moods["wonder"]
    affection_w = moods["affection"]
    excited_w = moods["excited"]
    melancholy_w = moods["melancholy"]
    overheat_w = moods["overheating"]
    sleep_w = moods["sleeping"]
    phase = _dominant_phase(moods)

    talk_blend = _clamp_scalar(float(speech_level), 0.0, 1.0)
    level, syllable, vowel_width, cadence = _speech(t, phase, talk_blend)
    gaze_x, gaze_y = _gaze(t, params, phase)
    blink = _blink_factor(t, phase)

    primary_blue = _mix(_rgb(theme.primary_bright), (118, 158, 238), sleep_w * 0.45 + melancholy_w * 0.52)
    primary_blue = _mix(primary_blue, _rgb(theme.primary_idle), idle_w * 0.72)
    primary_blue = _mix(primary_blue, (120, 242, 255), wonder_w * 0.42)
    secondary_blue = _mix(
        _rgb(theme.primary_deep),
        (54, 76, 148),
        sleep_w * 0.45 + idle_w * 0.25 + melancholy_w * 0.45,
    )
    primary_orange = _mix(_rgb(theme.secondary_bright), _HOT_RED, overheat_w * 0.55)
    primary_orange = _mix(primary_orange, (255, 132, 162), affection_w * 0.68)
    primary_orange = _mix(primary_orange, (164, 196, 245), melancholy_w * 0.52)
    primary_orange = _mix(primary_orange, _rgb(theme.secondary_idle), idle_w * 0.68)
    deep_orange = _mix(_rgb(theme.secondary_deep), (196, 48, 22), overheat_w * 0.58)

    talk_bob = (
        level
        * (0.014 + excited_w * 0.022 + overheat_w * 0.015)
        * math.sin(cadence * 0.9)
    )
    bob_amp = (
        _lerp(0.016, 0.03, excited_w + affection_w * 0.35)
        * (1.0 - overheat_w * 0.6)
        * (1.0 - idle_w * 0.55)
        * (1.0 - melancholy_w * 0.45)
    )
    droop_y = melancholy_w * 0.035
    y = sy - math.sin(t * params.breath_rate) * bob_amp - talk_bob - droop_y
    x = sx

    e_noise = _electric_noise(
        x * 1.4, y * 1.4, t * (0.42 + params.swirl_speed * 0.75 + level * 0.45)
    )
    fast_arc = np.sin(
        x * 14 - y * 9 + t * (4.5 + params.swirl_speed * 4.5) + e_noise * 2.8
    )

    chin_taper = np.where(
        y > 0,
        1.0 - np.clip(y * y / 1.55, 0.0, 0.12),
        1.0 - np.clip(y * y / 1.9, 0.0, 0.04),
    )
    jaw_stretch = np.where(
        y > 0.25, 1.0 + syllable * 0.065 * (1.0 - sleep_w * 0.6), 1.0
    )
    head_x = x / (0.85 * chin_taper)
    head_y = (y + 0.01) / (0.86 * jaw_stretch)
    head_r = np.hypot(head_x, head_y)
    head_rim = np.exp(-np.square((head_r - 0.97 + e_noise * 0.035) / 0.135))
    face_interior = _smoothstep(1.08, 0.78, head_r + e_noise * 0.04)
    face_ambient = face_interior * (
        0.14
        + 0.085 * np.maximum(0.0, e_noise + 0.35)
        + 0.04 * np.sin(y * 9 - t * 1.8)
    )

    radial_r = np.hypot(x, y)
    radial_theta = np.arctan2(y, x)
    swirl_angle = (
        radial_theta + t * (0.08 + params.swirl_speed * 0.28) + 0.45 / (radial_r + 0.4)
    )
    dust_a = _electric_noise(
        np.cos(swirl_angle) * radial_r * 1.6,
        np.sin(swirl_angle) * radial_r * 1.6,
        t * 0.35,
    )
    dust_b = _electric_noise(x * 2.7 - dust_a * 0.5, y * 2.7 + dust_a * 0.5, -t * 0.28)
    dust_band = np.exp(-np.square((head_r - (1.08 + dust_a * 0.14)) / 0.34)) * _smoothstep(
        0.62, 0.92, head_r
    )
    dust_wisps = (
        0.52
        + 0.48 * np.sin(swirl_angle * 3.0 - radial_r * 4.2 + dust_b * 2.2) * 0.6
        + 0.35 * dust_a
    )
    nebula_dust = (
        dust_band
        * np.clip(dust_wisps, 0.18, 1.0)
        * (0.24 + 0.14 * (1.0 - sleep_w * 0.5))
    )
    dust_orange_mix = np.clip(
        0.42
        + 0.48 * np.sin(radial_theta * 2.0 - radial_r * 3.4 + dust_a * 2.4 + t * 0.4),
        0.0,
        1.0,
    )

    ear_left = np.hypot((x + 0.85) / 0.13, (y + 0.03) / 0.22)
    ear_right = np.hypot((x - 0.85) / 0.13, (y + 0.03) / 0.22)
    ear_glow = (
        np.exp(-np.square(ear_left - 0.65) / 0.24)
        + np.exp(-np.square(ear_right - 0.65) / 0.24)
    ) * (0.54 + level * 0.35)

    neck_mask = (y > 0.72) & (y < 1.12)
    neck_width = np.where(neck_mask, 0.36 + (y - 0.72) * 0.55, 1.0)
    neck_mask_value = np.where(
        neck_mask,
        np.exp(-np.square(x / neck_width))
        * _smoothstep(1.12, 0.76, y)
        * (0.24 + 0.12 * np.maximum(0.0, dust_a)),
        0.0,
    )

    hair_mask = (y < -0.45) & (np.abs(x) < 1.16)
    crown_angle = np.arctan2(y + 0.35, x)
    crown_dist = np.hypot(x, y + 0.35)
    bolt_freq = _lerp(
        5.0, 11.0, excited_w * 0.5 + thinking_w * 0.2 + overheat_w * 0.2
    )
    bolt_wave = np.sin(
        crown_angle * bolt_freq
        + e_noise * (1.4 + params.turbulence * 2.5)
        - t * (1.2 + params.swirl_speed * 2.4 + level * 1.6)
    )
    bolt_spikes = np.power(
        np.maximum(0.0, bolt_wave),
        _lerp(1.5, 2.4, 1.0 - idle_w - overheat_w * 0.5),
    )
    hair_reach = (
        _lerp(0.65, 0.74, 1.0 - idle_w)
        + params.flare_intensity * 0.24 * (1.0 - overheat_w * 0.85)
        - overheat_w * 0.05
        + level * (excited_w * 0.14 + overheat_w * 0.06)
    )
    crown_band = np.exp(
        -np.square((crown_dist - hair_reach) / _lerp(0.22, 0.28, 1.0 - idle_w))
    ) * _smoothstep(-0.4, -0.74, y)
    hair_sparks = np.where(
        hair_mask,
        crown_band
        * (0.24 + (0.42 + 0.46 * (1.0 - idle_w)) * bolt_spikes)
        * (0.46 + 0.55 * (1.0 - sleep_w) + level * 0.25),
        0.0,
    )
    hair_is_orange = np.where(
        hair_mask,
        np.clip(0.45 + 0.55 * np.sin(crown_angle * 4 + t * 1.4), 0.0, 1.0),
        0.0,
    )

    shimmer_waves = np.zeros_like(x)
    sweat_drops = np.zeros_like(x)
    sweat_highlight = np.zeros_like(x)
    sweat_tail = np.zeros_like(x)
    if overheat_w > 0.1:
        shimmer_mask = (y < -0.58) & (y > -1.06) & (np.abs(x) < 0.75)
        for i, centre in enumerate((-0.46, 0.0, 0.46)):
            wave_x = centre + np.sin(y * 18 + t * 5.2 + i * 1.9) * 0.042
            env_y = _smoothstep(-1.05, -0.9, y) * _smoothstep(-0.58, -0.7, y)
            plume = np.exp(-np.square((x - wave_x) / 0.025)) * env_y
            shimmer_waves = np.maximum(
                shimmer_waves, np.where(shimmer_mask, plume * overheat_w * 0.78, 0.0)
            )

        droplets = (
            (-0.54, -0.44, 0.22, 0.52, 0.15, 1.38),
            (0.58, -0.32, 0.26, 0.60, 0.55, 1.32),
            (0.25, -0.48, 0.14, 0.45, 0.82, 1.05),
            (-0.68, 0.02, 0.24, 0.58, 0.42, 1.18),
            (0.68, 0.10, 0.22, 0.54, 0.08, 1.12),
        )
        for base_x, start_y, travel_y, speed, phase_offset, size in droplets:
            cycle = (t * speed + phase_offset) % 1.0
            progress = cycle * cycle
            life = _smoothstep_scalar(0.0, 0.1, cycle) * _smoothstep_scalar(1.0, 0.85, cycle)
            drop_y = start_y + progress * travel_y
            dx = (x - base_x) / size
            dy = (y - drop_y) / size
            drop_mask = (np.abs(dx) < 0.14) & (dy > -0.17) & (dy < 0.1)
            bulb_dist = np.hypot(dx / 0.062, dy / 0.064)
            bulb = np.exp(-np.square(bulb_dist) * 1.35) * life * overheat_w
            tail_mask = (dy < 0.0) & (dy > -0.155)
            tail_progress = np.clip(-dy / 0.145, 0.0, 1.0)
            half_width = _lerp(0.048, 0.01, tail_progress)
            tail = np.where(
                tail_mask,
                np.exp(-np.square(dx / half_width))
                * (1.0 - tail_progress * 0.3)
                * life
                * overheat_w,
                0.0,
            )
            drop_value = np.maximum(bulb * 1.45, tail * 1.25)
            stronger = drop_value > sweat_drops
            sweat_tail = np.where(stronger, np.where(tail > bulb, tail, 0.0), sweat_tail)
            sweat_drops = np.where(stronger, drop_value, sweat_drops)
            glint_dist = np.hypot(dx + 0.02, dy + 0.016)
            glint = np.exp(-np.square(glint_dist / 0.025)) * life * overheat_w
            sweat_highlight = np.maximum(
                sweat_highlight, np.where(drop_mask, glint, 0.0)
            )

    thought_orbit = np.zeros_like(x)
    if thinking_w > 0.2:
        pulse = 1 + level * 0.35 + 0.12 * math.sin(t * 2.8)
        orbs = (
            (0.72, -0.54, 0.0, _THOUGHT_ORB_DRIFTS[0], 0.046, 0.85),
            (0.88, -0.71, 0.7, _THOUGHT_ORB_DRIFTS[1], 0.072, 0.95),
        )
        orb_sum = np.zeros_like(x)
        for base_x, base_y, offset, (drift_x, drift_y), radius, weight in orbs:
            orb_x = base_x + math.sin(t * 1.4 - offset) * drift_x
            orb_y = base_y + math.cos(t * 1.4 - offset) * drift_y
            distance = np.hypot(x - orb_x, y - orb_y)
            orb_sum = orb_sum + np.exp(-np.square(distance / radius)) * weight
        cloud_x = 1.07 + math.sin(t * 1.4 - 1.3) * 0.04
        cloud_y = -0.9 + math.cos(t * 1.4 - 1.3) * 0.03
        cloud_dist = np.hypot(x - cloud_x, y - cloud_y)
        cloud_ring = np.exp(-np.square((cloud_dist - 0.115 * pulse) / 0.042)) + np.exp(
            -np.square(cloud_dist / 0.06)
        ) * 0.6
        thought_orbit = (
            (orb_sum + cloud_ring * 1.05) * thinking_w * (0.95 + level * 0.35)
        )

    excited_sparkles = np.zeros_like(x)
    if excited_w > 0.2:
        for centre_x, centre_y, star_phase in (
            (-0.96, -0.58, 0.2),
            (0.98, -0.52, 1.7),
            (-0.92, 0.22, 3.1),
            (0.94, 0.28, 4.5),
            (0.04, -1.04, 2.3),
        ):
            twinkle = (
                0.5 + 0.5 * math.sin(t * 4.4 + star_phase + level * 2.2)
            ) ** 1.6
            dx = np.abs(x - centre_x)
            dy = np.abs(y - centre_y)
            reach = 0.11 * twinkle + 0.02
            horizontal = np.exp(-np.square(dy / 0.025)) * np.exp(
                -np.square(dx / reach)
            )
            vertical = np.exp(-np.square(dx / 0.025)) * np.exp(
                -np.square(dy / reach)
            )
            excited_sparkles = excited_sparkles + np.maximum(horizontal, vertical) * twinkle * excited_w * 0.95

    wonder_sparkles = np.zeros_like(x)
    if wonder_w > 0.15:
        for centre_x, centre_y, star_phase in (
            (-0.92, -0.68, 0.4),
            (0.94, -0.62, 1.9),
            (-0.62, -0.96, 3.1),
            (0.66, -0.94, 4.4),
            (0.0, -1.06, 2.2),
        ):
            drift_y = math.sin(t * 1.3 + star_phase) * 0.04
            twinkle = (0.5 + 0.5 * math.sin(t * 2.8 + star_phase)) ** 1.4
            dx = np.abs(x - centre_x)
            dy = np.abs(y - (centre_y + drift_y))
            reach = 0.1 * twinkle + 0.02
            cross = np.maximum(
                np.exp(-np.square(dy / 0.022)) * np.exp(-np.square(dx / reach)),
                np.exp(-np.square(dx / 0.022)) * np.exp(-np.square(dy / reach)),
            )
            wonder_sparkles = np.maximum(
                wonder_sparkles, cross * twinkle * wonder_w * 1.05
            )

    affection_hearts = np.zeros_like(x)
    if affection_w > 0.15:
        heart_seeds = (
            (-1.04, 0.24, 0.92, 0.26, 0.12, 0.088),
            (1.06, 0.28, 0.94, 0.29, 0.58, 0.09),
            (-0.82, -0.48, 0.58, 0.23, 0.38, 0.072),
            (0.84, -0.44, 0.62, 0.25, 0.82, 0.074),
        )
        for index, (base_x, y_start, span, speed, phase_offset, size) in enumerate(heart_seeds):
            cycle = (t * speed + phase_offset) % 1.0
            heart_y = y_start - cycle * span
            heart_x = base_x + math.sin(cycle * math.pi * 2 + index * 1.3) * 0.055
            fade = _smoothstep_scalar(0.0, 0.16, cycle) * _smoothstep_scalar(1.0, 0.72, cycle)
            dx = (x - heart_x) / size
            dy = -(y - heart_y) / size
            heart_eq = np.power(dx * dx + dy * dy - 1, 3) - dx * dx * dy * dy * dy
            heart = np.where(
                heart_eq < 0.25,
                _smoothstep(0.25, -0.18, heart_eq) * fade * affection_w * 1.18,
                0.0,
            )
            affection_hearts = np.maximum(affection_hearts, heart)

    melancholy_tears = np.zeros_like(x)
    tear_glint = np.zeros_like(x)
    if melancholy_w > 0.15:
        for base_x, y_start, span, speed, phase_offset in (
            (-0.41, 0.02, 0.34, 0.32, 0.1),
            (0.41, 0.02, 0.34, 0.32, 0.58),
        ):
            cycle = (t * speed + phase_offset) % 1.0
            drop_y = y_start + cycle * cycle * span
            fade = _smoothstep_scalar(0.0, 0.12, cycle) * _smoothstep_scalar(1.0, 0.8, cycle)
            tdx = x - base_x
            tdy = y - drop_y
            tear_mask = (np.abs(tdx) < 0.09) & (tdy > -0.11) & (tdy < 0.08)
            bulb = np.exp(-(np.square(tdx / 0.044) + np.square(tdy / 0.048))) * fade * melancholy_w
            tail_progress = np.clip(-tdy / 0.095, 0.0, 1.0)
            tail = np.where(
                (tdy < 0.0) & (tdy > -0.1),
                np.exp(-np.square(tdx / _lerp(0.032, 0.008, tail_progress)))
                * fade
                * melancholy_w
                * 0.85,
                0.0,
            )
            tear = np.maximum(bulb * 1.38, tail * 1.12)
            melancholy_tears = np.maximum(melancholy_tears, np.where(tear_mask, tear, 0.0))
            g_dist = np.hypot(tdx + 0.014, tdy + 0.012)
            glint = np.exp(-np.square(g_dist / 0.02)) * fade * melancholy_w
            tear_glint = np.maximum(tear_glint, np.where(tear_mask, glint, 0.0))

    voice_arcs = np.zeros_like(x)
    if talk_blend > 0.02 and level > 0.05:
        side_x = np.abs(x)
        arc_mask = (side_x > 0.84) & (side_x < 1.38) & (np.abs(y - 0.08) < 0.52)
        wave_dist = np.hypot(side_x - 0.76, (y - 0.08) * 1.25)
        arc_angle = _smoothstep(0.55, 0.18, np.abs(y - 0.08))
        frequency = _lerp(16.0, 26.0, excited_w * 0.5 + overheat_w * 0.5)
        travelling = np.power(
            np.maximum(0.0, np.sin(wave_dist * frequency - cadence * 1.65)), 3.2
        )
        env = np.exp(-np.square((wave_dist - 0.3) / 0.24))
        voice_arcs = np.where(
            arc_mask, travelling * env * arc_angle * level * talk_blend * 0.92, 0.0
        )

    eye_centre_x = 0.275
    eye_centre_y = -0.10
    side_sign = np.where(x < 0, -1.0, 1.0)
    ex = x - side_sign * eye_centre_x
    ey = y - eye_centre_y
    eye_open = np.clip(
        params.eyelid_openness * (1.0 - blink * 0.95) + level * excited_w * 0.06,
        0.04,
        1.08,
    )
    eye_width = _lerp(0.195, 0.224, max(excited_w, wonder_w))
    eye_norm_x = np.clip(ex / eye_width, -1.0, 1.0)
    eye_arch = np.power(np.maximum(0.0, 1.0 - eye_norm_x * eye_norm_x), 0.75)
    wide = max(excited_w, wonder_w)
    upper_lid = -eye_arch * _lerp(0.175, 0.222, wide) * eye_open
    lower_lid = eye_arch * _lerp(0.155, 0.195, wide) * eye_open
    if idle_w > 0.05:
        upper_lid += idle_w * 0.032 * eye_arch
    if thinking_w > 0.1:
        lower_lid -= thinking_w * 0.038 * eye_arch
        upper_lid += np.where(side_sign < 0, thinking_w * 0.025 * eye_arch, 0.0)
    outer_droop = np.clip(ex * side_sign / eye_width, -1.0, 1.0)
    if melancholy_w > 0.05:
        upper_lid += melancholy_w * (0.045 + 0.055 * outer_droop) * eye_arch
    if overheat_w > 0.05:
        upper_lid += overheat_w * (0.048 + 0.068 * outer_droop) * eye_arch
        lower_lid -= overheat_w * 0.022 * eye_arch
    elif params.brow_furrow < -0.05:
        upper_lid += params.brow_furrow * 0.045 * eye_arch

    near_eye = np.abs(ex) < eye_width
    sleep_crescent_y = 0.032 * (1.0 - eye_norm_x * eye_norm_x)
    sleep_lid_line = np.where(
        (sleep_w > 0.15) & near_eye,
        np.exp(-np.square((ey - sleep_crescent_y) / 0.034)) * eye_arch * sleep_w,
        0.0,
    )
    happy_crescent_y = -0.058 * (1.0 - eye_norm_x * eye_norm_x) + 0.026
    happy_eye_line = np.where(
        (affection_w > 0.15) & near_eye,
        np.exp(-np.square((ey - happy_crescent_y) / 0.034))
        * _smoothstep(1.0, 0.65, np.abs(eye_norm_x))
        * affection_w
        * 1.25,
        0.0,
    )
    closed_blend = np.clip(sleep_w + affection_w * 0.94, 0.0, 1.0)
    in_eye_distance = np.minimum(ey - upper_lid, lower_lid - ey)
    open_eye_mask = np.where(
        near_eye & (closed_blend < 0.88),
        np.clip((in_eye_distance + 0.015) / 0.035, 0.0, 1.0)
        * np.clip(eye_arch * 2.5, 0.0, 1.0)
        * (1.0 - closed_blend * 0.94),
        0.0,
    )
    eye_rim = np.where(
        near_eye & (eye_arch > 0.08),
        np.maximum(
            np.exp(-np.square((ey - upper_lid) / 0.028)),
            np.exp(-np.square((ey - lower_lid) / 0.03)) * 0.75,
        )
        * eye_arch
        * (1.0 - closed_blend * 0.88),
        0.0,
    )

    gaze_bias_x = thinking_w * 0.034
    gaze_bias_y = -thinking_w * 0.026 - wonder_w * 0.022 + melancholy_w * 0.038
    pupil_gaze_x = np.clip(gaze_x * 0.42 + gaze_bias_x, -0.082, 0.082)
    pupil_gaze_y = np.clip(gaze_y * 0.34 + gaze_bias_y, -0.062, 0.062)
    px = ex - pupil_gaze_x
    py = ey - pupil_gaze_y
    pupil_dist = np.hypot(px, py)
    pupil_r = _lerp(
        0.056, 0.098, np.clip((params.pupil_radius - 0.1) / 0.16, 0.0, 1.0)
    )
    iris_glow = (
        open_eye_mask
        * (0.45 + 0.65 * np.exp(-np.square((pupil_dist - pupil_r * 1.15) / 0.06)))
        * _smoothstep(pupil_r * 0.62, pupil_r * 1.05, pupil_dist)
    )

    catch_a = np.hypot(px + 0.026, py + 0.026)
    catch_b = np.hypot(px - 0.026, py - 0.02)
    catchlight = np.maximum(
        np.exp(-np.square(catch_a / _lerp(0.028, 0.038, wonder_w)))
        * (1.45 + wonder_w * 0.3),
        np.exp(-np.square(catch_b / 0.024)) * (wonder_w * 1.25 + melancholy_w * 0.95),
    ) * open_eye_mask
    if excited_w > 0.2 or wonder_w > 0.2:
        star_weight = max(excited_w, wonder_w * 0.95)
        glint_h = np.exp(-np.square(py / 0.018)) * np.exp(-np.square(px / 0.076))
        glint_v = np.exp(-np.square(px / 0.018)) * np.exp(-np.square(py / 0.076))
        catchlight = np.maximum(
            catchlight, np.maximum(glint_h, glint_v) * open_eye_mask * star_weight * 1.38
        )
    pupil_void = (
        open_eye_mask
        * _smoothstep(pupil_r * 0.92, pupil_r * 0.55, pupil_dist)
        * (1.0 - np.clip(catchlight, 0.0, 1.0))
    )

    brow_half_w = 0.215
    in_brow = np.abs(ex) < brow_half_w
    bu = ex / brow_half_w
    inner_term = -ex * side_sign / brow_half_w
    brow_y = -0.245 + bu * bu * _lerp(0.045, 0.018, idle_w)
    if thinking_w > 0.1:
        brow_y = brow_y + np.where(
            side_sign > 0,
            -0.088 * thinking_w * (1.0 - bu * bu * 0.45),
            0.032 * thinking_w * (0.6 + 0.4 * inner_term),
        )
    brow_y -= (excited_w * 0.088 + wonder_w * 0.095) * (1.0 - bu * bu * 0.35)
    brow_y -= affection_w * 0.042 * (1.0 - bu * bu * 0.5)
    brow_y += sleep_w * 0.035
    if melancholy_w > 0.05:
        brow_y += melancholy_w * (-0.082 * inner_term + 0.022)
    if overheat_w > 0.05:
        brow_y += overheat_w * (-0.072 * inner_term + 0.024 * bu * bu)
    talk_brow = (
        level
        * -(0.022 + excited_w * 0.026 + thinking_w * 0.02 + overheat_w * 0.024)
        * (1.0 - sleep_w)
    )
    brow_y += talk_brow * (1.0 - bu * bu * 0.4)
    brow_glow = np.where(
        in_brow,
        np.exp(-np.square((ey - brow_y) / 0.032))
        * _smoothstep(1.0, 0.72, np.abs(bu))
        * 1.08,
        0.0,
    )

    cheek_y = _lerp(0.14, 0.105, excited_w + overheat_w * 0.35)
    cheek_left = np.hypot((x + 0.41) / 0.165, (y - cheek_y) / 0.115)
    cheek_right = np.hypot((x - 0.41) / 0.165, (y - cheek_y) / 0.115)
    cheek_glow = (
        np.exp(-np.square(cheek_left) * 1.55)
        + np.exp(-np.square(cheek_right) * 1.55)
    ) * (params.cheek_glow + level * 0.28 * (1.0 - sleep_w * 0.7)) * 0.64

    nose_dist = np.hypot(x / 0.032, (y - 0.085) / 0.095)
    nose_hint = np.exp(-np.square(nose_dist) * 1.8) * 0.34

    mouth_shift_x = thinking_w * 0.068 * (1.0 - talk_blend * 0.65)
    mx = x - mouth_shift_x
    base_mouth_half_w = (
        _lerp(0.21, 0.34, excited_w * 0.75 + affection_w * 0.45 + overheat_w * 0.18)
        * (1.0 - sleep_w * 0.4)
        * (1.0 - wonder_w * 0.56)
        * (1.0 - melancholy_w * 0.24)
        * (1.0 - thinking_w * 0.26)
        * (1.0 - idle_w * 0.08)
    )
    mouth_half_w = np.clip(base_mouth_half_w * (1.0 + vowel_width * 0.24), 0.085, 0.4)
    in_mouth = np.abs(mx) < mouth_half_w * 1.08
    mu = np.clip(mx / mouth_half_w, -1.0, 1.0)
    edge_fade = _smoothstep(1.04, 0.82, np.abs(mu))
    effective_smile = _lerp(_lerp(params.smile_curve, -0.18, overheat_w), 0.02, wonder_w)
    curve_offset = -effective_smile * 0.145 * (mu * mu - 0.45)
    if thinking_w > 0.25:
        curve_offset += thinking_w * (-0.048 * mu + 0.018 * np.sin(mu * 4.5))
    if overheat_w > 0.15:
        curve_offset += np.sin(mu * math.pi * 2) * 0.014 * overheat_w
    mouth_y = 0.335 + curve_offset
    breath_mouth = sleep_w * (0.018 + 0.015 * math.sin(t * params.breath_rate))
    wonder_open = wonder_w * (0.068 + 0.01 * math.sin(t * 1.4))
    pant_pulse = overheat_w * (0.042 + 0.026 * math.sin(t * 6.4))
    if sleep_w > 0.5:
        talk_amp = 0.068
    elif melancholy_w > 0.5:
        talk_amp = 0.085
    elif idle_w > 0.5:
        talk_amp = 0.125
    elif thinking_w > 0.4:
        talk_amp = 0.11
    elif excited_w > 0.4:
        talk_amp = 0.18
    else:
        talk_amp = 0.15
    talk_open = syllable * talk_amp * (1.0 - mu * mu * 0.82)
    resting_open = (
        (params.mouth_openness * 0.11 + pant_pulse + breath_mouth + wonder_open)
        * (1.0 - mu * mu)
        * (1.0 - thinking_w * 0.85)
        * (1.0 - idle_w * 0.85)
        * (1.0 - affection_w * 0.65)
    )
    half_open = np.maximum(resting_open, talk_open + resting_open * 0.35)
    upper_factor = _lerp(_lerp(0.48, 0.22, excited_w), 0.92, wonder_w)
    lower_factor = _lerp(_lerp(1.02, 1.35, excited_w), 0.98, wonder_w)
    upper_lip_y = mouth_y - half_open * upper_factor
    lower_lip_y = mouth_y + half_open * lower_factor
    upper_lip = np.exp(-np.square((y - upper_lip_y) / 0.028))
    lower_lip = np.exp(-np.square((y - lower_lip_y) / 0.03))
    mouth_glow = np.where(
        in_mouth,
        np.maximum(upper_lip, lower_lip * np.where(half_open > 0.015, 0.96, 0.62))
        * edge_fade
        * 1.18,
        0.0,
    )
    inside_mouth = in_mouth & (half_open > 0.022) & (y > upper_lip_y) & (y < lower_lip_y)
    mouth_fill = np.where(
        inside_mouth, edge_fade * (excited_w * 0.46 + overheat_w * 0.38 + level * 0.45), 0.0
    )
    vocal_bar = np.zeros_like(x)
    if talk_blend > 0.05 and level > 0.08:
        wave_y = (upper_lip_y + lower_lip_y) * 0.5 + np.sin(
            mu * 12 + cadence * 2.4
        ) * half_open * 0.42
        vocal_bar = np.where(
            inside_mouth,
            np.exp(-np.square((y - wave_y) / 0.024)) * edge_fade * level * 1.15,
            0.0,
        )
    tongue = np.zeros_like(x)
    if overheat_w > 0.25:
        tongue_mask = (np.abs(mx) < 0.105) & (y > mouth_y + 0.01)
        tu = mx / 0.105
        tongue_top = mouth_y + 0.01
        tongue_bottom = lower_lip_y + (0.068 + 0.016 * math.sin(t * 6.4)) * (1.0 - tu * tu)
        tongue_mask &= y < tongue_bottom + 0.03
        in_tongue_y = _smoothstep(
            tongue_bottom + 0.025, tongue_bottom - 0.02, y
        ) * _smoothstep(tongue_top - 0.01, tongue_top + 0.025, y)
        tongue_rim = np.exp(-np.square((y - tongue_bottom) / 0.024)) * _smoothstep(
            1.0, 0.7, np.abs(tu)
        )
        tongue = np.where(
            tongue_mask,
            np.maximum(in_tongue_y * 0.85, tongue_rim * 1.15) * overheat_w,
            0.0,
        )

    energy = (
        head_rim * (0.72 + 0.24 * np.maximum(0.0, fast_arc) + level * 0.12)
        + face_ambient
        + nebula_dust
        + ear_glow
        + neck_mask_value
        + hair_sparks
        + shimmer_waves
        + sweat_drops * 1.25
        + sweat_highlight * 0.9
        + thought_orbit
        + excited_sparkles
        + wonder_sparkles
        + affection_hearts
        + melancholy_tears * 1.2
        + tear_glint * 0.85
        + voice_arcs
        + iris_glow * 1.18
        + eye_rim * 0.85
        + sleep_lid_line * 1.05
        + happy_eye_line * 1.18
        + brow_glow
        + cheek_glow
        + nose_hint
        + mouth_glow
        + mouth_fill
        + tongue
        + vocal_bar
        + catchlight
    )
    shimmer = (
        1
        + np.sin(t * (3.8 + params.sparkle_rate * 6.0) + cell_seed * 6.283)
        * params.sparkle_rate
        * 0.12
    )
    intensity = np.maximum(
        0.0, (energy - pupil_void * 0.95) * params.luminance * shimmer
    )

    colour = _mix(secondary_blue, primary_blue, np.clip(head_rim + face_ambient * 2.2 + eye_rim, 0.0, 1.0))
    dust_colour = _mix(
        _mix(secondary_blue, primary_blue, 0.45),
        _mix(deep_orange, primary_orange, 0.55),
        dust_orange_mix,
    )
    colour = _mix(
        colour,
        dust_colour,
        np.where(
            nebula_dust > 0.04,
            np.clip(nebula_dust * 2.1 * (1.0 - face_interior * 0.65), 0.0, 0.82),
            0.0,
        ),
    )
    rim_band = np.clip(
        0.5 + 0.5 * np.sin(np.arctan2(y, x) * 3 - t * 1.2 + e_noise * 2.0), 0.0, 1.0
    )
    colour = _mix(
        colour,
        primary_orange,
        np.where(
            head_rim > 0.12,
            head_rim
            * (_lerp(0.38, 0.28, idle_w) + 0.42 * rim_band + overheat_w * 0.35),
            0.0,
        ),
    )
    colour = _mix(
        colour,
        primary_orange,
        np.where(ear_glow > 0.12, np.clip(ear_glow * 1.1, 0.0, 0.88), 0.0),
    )
    hair_colour = _mix(
        primary_blue, primary_orange, np.clip(hair_is_orange + overheat_w * 0.4, 0.0, 1.0)
    )
    colour = _mix(
        colour, hair_colour, np.where(hair_sparks > 0.1, np.clip(hair_sparks * 1.2, 0.0, 1.0), 0.0)
    )
    cheek_colour = _mix(
        _mix(deep_orange, primary_orange, 0.7), (255, 122, 158), affection_w * 0.78
    )
    colour = _mix(
        colour, cheek_colour, np.where(cheek_glow > 0.08, np.clip(cheek_glow * 1.6, 0.0, 0.92), 0.0)
    )
    colour = _mix(
        colour, primary_orange, np.where(brow_glow > 0.15, np.clip(brow_glow, 0.0, 0.96), 0.0)
    )
    mouth_colour = _mix(
        primary_orange, _WHITE_CORE, excited_w * 0.28 + level * 0.18 + affection_w * 0.18
    )
    colour = _mix(
        colour,
        mouth_colour,
        np.where((mouth_glow > 0.12) | (mouth_fill > 0.1), np.clip(mouth_glow + mouth_fill, 0.0, 0.95), 0.0),
    )
    tongue_colour = _mix(_HOT_RED, (255, 164, 142), 0.55)
    colour = _mix(
        colour, tongue_colour, np.where(tongue > 0.12, np.clip(tongue * 1.1, 0.0, 0.96), 0.0)
    )
    voice_colour = _mix(primary_blue, _WHITE_CORE, 0.65)
    colour = _mix(
        colour, voice_colour, np.where(vocal_bar > 0.15, np.clip(vocal_bar, 0.0, 0.95), 0.0)
    )
    arc_colour = _mix(primary_blue, primary_orange, 0.4 + overheat_w * 0.45)
    colour = _mix(
        colour, arc_colour, np.where(voice_arcs > 0.12, np.clip(voice_arcs * 1.2, 0.0, 0.92), 0.0)
    )
    eye_colour = _mix(
        _mix(primary_blue, primary_orange, overheat_w * 0.35),
        (255, 214, 164),
        np.where(happy_eye_line > 0.15, 0.68, 0.0),
    )
    colour = _mix(
        colour,
        eye_colour,
        np.where(
            (iris_glow > 0.12) | (sleep_lid_line > 0.15) | (happy_eye_line > 0.15),
            np.clip(iris_glow + sleep_lid_line + happy_eye_line, 0.0, 0.96),
            0.0,
        ),
    )
    colour = _mix(
        colour,
        _ORANGE_BRIGHT,
        np.where(thought_orbit > 0.12, np.clip(thought_orbit, 0.0, 0.95), 0.0),
    )
    spark_base = np.where(
        (wonder_sparkles > excited_sparkles)[..., None],
        np.array((120.0, 244.0, 255.0)),
        _ORANGE_BRIGHT,
    )
    spark_colour = _mix(spark_base, _WHITE_CORE, 0.55)
    colour = _mix(
        colour,
        spark_colour,
        np.where(
            (excited_sparkles > 0.12) | (wonder_sparkles > 0.12),
            np.clip(excited_sparkles + wonder_sparkles, 0.0, 0.98),
            0.0,
        ),
    )
    colour = _mix(
        colour,
        (255, 132, 166),
        np.where(affection_hearts > 0.14, np.clip(affection_hearts * 1.1, 0.0, 0.98), 0.0),
    )
    tear_colour = _mix(
        (136, 212, 255), _WHITE_CORE, np.clip(tear_glint * 1.15, 0.0, 0.9)
    )
    colour = _mix(
        colour,
        tear_colour,
        np.where(melancholy_tears > 0.12, np.clip(melancholy_tears * 1.25, 0.0, 0.98), 0.0),
    )
    colour = _mix(
        colour,
        _mix(_ORANGE_BRIGHT, _HOT_RED, 0.5),
        np.where(shimmer_waves > 0.12, np.clip(shimmer_waves * 1.1, 0.0, 0.95), 0.0),
    )
    drop_colour = _mix(
        (64, 224, 255), _WHITE_CORE, np.clip(sweat_highlight * 1.1, 0.0, 0.88)
    )
    colour = _mix(
        colour,
        drop_colour,
        np.where(sweat_drops > 0.12, np.clip(sweat_drops * 1.3, 0.0, 0.98), 0.0),
    )
    colour = _mix(
        colour, _WHITE_CORE, np.where(catchlight > 0.28, np.clip(catchlight, 0.0, 1.0), 0.0)
    )

    forced = np.full(intensity.shape, "", dtype="<U1")
    forced = np.where(shimmer_waves > 0.42, "~", forced)
    forced = np.where(voice_arcs > 0.45, np.where(x < 0, "(", ")"), forced)
    forced = np.where(vocal_bar > 0.55, np.where(syllable > 0.65, "=", "~"), forced)
    forced = np.where(tongue > 0.65, "U", forced)
    forced = np.where(
        (excited_sparkles > 0.55) | (wonder_sparkles > 0.52), "+", forced
    )
    forced = np.where(catchlight > 0.38, "*", forced)
    forced = np.where(
        catchlight > 0.72,
        np.where(excited_w > 0.4 or wonder_w > 0.4, "+", "@"),
        forced,
    )
    forced = np.where(
        affection_hearts > 0.58,
        np.where(affection_hearts > 0.86, "*", "+"),
        forced,
    )
    forced = np.where(
        happy_eye_line > 0.62,
        np.where(
            np.abs(eye_norm_x) < 0.32, "^", np.where(eye_norm_x < 0, "/", "\\")
        ),
        forced,
    )
    forced = np.where(
        (sweat_drops > 0.52) | (melancholy_tears > 0.55),
        np.where(melancholy_tears > sweat_drops, "o", "0"),
        forced,
    )
    forced = np.where(sweat_tail > 0.42, "|", forced)
    forced = np.where(
        (sweat_highlight > 0.55) | (tear_glint > 0.52), "*", forced
    )

    ramp = PHASE_META[phase].glyph_ramp
    ramp_chars = np.array(list(ramp), dtype="<U1")
    tone_mapped = 1.0 - np.exp(-np.maximum(0.0, intensity - 0.075) * 1.65)
    dither = (cell_seed - 0.5) * 0.045
    normalised = np.clip(tone_mapped + dither, 0.02, 0.999)
    ramp_index = np.clip(
        np.floor(normalised * len(ramp)).astype(np.int64), 1, len(ramp) - 1
    )
    visible = intensity >= 0.085
    glyphs = np.where(
        visible,
        np.where(forced != "", forced, ramp_chars[ramp_index]),
        " ",
    ).astype("<U1")

    background = _rgb(params.palette.bg)
    rgb = np.where(visible[..., None], colour, background)
    colours = np.clip(np.floor(rgb + 0.5), 0, 255).astype(np.uint8)
    return glyphs, colours
