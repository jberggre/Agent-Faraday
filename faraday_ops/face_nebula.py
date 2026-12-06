"""Vectorised port of the God's Eye Nebula ASCII field.

Ported from `.nebula-src/src/nebula/field.ts` (``evaluateGodsEyeField`` and
``evaluateNebulaCell``). ``render`` returns the same ``(glyphs, colours)`` pair
as ``HelixField.cells()``: a ``<U1`` glyph grid and a uint8 RGB grid.

Not ported
----------
- Persona morphing, the vortex coalesce effect and the Sparky/Vesper
  evaluators: this engine is the nebula persona only and ``render`` has no
  persona state.
- Satellites, communing overlays, ripples and ``reducedMotion``: none of them
  has a ``render`` argument, and all of them are separate TS subsystems.
- ``alpha``: the output contract carries only glyphs and RGB colours.
- ``theme``: the TS god's-eye field reads ``params.palette`` directly;
  ``themeColors`` is consulted only by the excluded morph, satellite and
  communing paths. It is accepted for signature parity and left unread.
- ``mouthOpenness`` and ``cheekGlow``: the TS god's-eye field never reads them
  (they drive Sparky/Vesper). ``smileCurve`` is used through
  ``excitedMoodWeight``.
- Phase identity, gaze and blink are absent from the signature. The phase is
  recovered by nearest match to ``face_phases.PHASE_PARAMS``; gaze, blink and
  speech syllable/vowel/cadence are reconstructed from ``t`` and that phase
  exactly as in ``phases.ts``, with ``speech_level`` supplying the
  ``talkBlend`` passed to ``computeSpeechEnvelope``.
- Blank cells: the TS plain-text frame emits a space without a colour; this
  returns ``params.palette.bg`` there.
- The character-persona stardust branch is inert for nebula
  (``characterWeight`` is 0).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .face_palettes import AvatarThemeColors
from .face_phases import NebulaPhase, PhaseParameters, PHASE_META, PHASE_ORDER, PHASE_PARAMS

TWO_PI = 2.0 * np.pi

_PARAM_KEYS = (
    "eyelid_openness", "brow_furrow", "pupil_radius", "swirl_speed",
    "swirl_twist", "turbulence", "breath_rate", "breath_amp",
    "ring_resonance", "flare_intensity", "sparkle_rate", "tremor",
    "luminance", "gaze_wander_amp", "gaze_wander_speed", "smile_curve",
    "mouth_openness", "cheek_glow", "idle_calm", "wonder_weight",
    "affection_weight", "melancholy_weight",
)


@dataclass(frozen=True)
class SpeechState:
    level: float
    syllable: float
    vowel_width: float
    cadence_phase: float


def _clamp(value: float, low: float, high: float) -> float:
    return low if value < low else high if value > high else value


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _smoothstep(edge0: float, edge1: float, x: np.ndarray) -> np.ndarray:
    if edge1 == edge0:
        return np.where(np.asarray(x) < edge0, 0.0, 1.0)
    u = np.clip((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return u * u * (3.0 - 2.0 * u)


def _gauss(distance: np.ndarray, width: float) -> np.ndarray:
    return np.exp(-np.square(distance / width))


def _hash2d(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    value = np.sin(x * 127.1 + y * 311.7) * 43758.5453123
    return value - np.floor(value)


def _cosmic_fbm(x: np.ndarray, y: np.ndarray, t: float) -> np.ndarray:
    a = np.sin(x * 2.3 + t * 0.7 + np.cos(y * 2.1 - t * 0.5))
    b = np.cos(y * 3.7 - t * 0.6 + np.sin(x * 3.1 + t * 0.8)) * 0.55
    c = np.sin((x + y) * 5.2 + t * 1.1) * 0.28
    return (a + b + c) / 1.83


def _infer_phase(params: PhaseParameters) -> NebulaPhase:
    best = PHASE_ORDER[0]
    best_distance = float("inf")
    for phase in PHASE_ORDER:
        candidate = PHASE_PARAMS[phase]
        distance = sum(
            (getattr(params, key) - getattr(candidate, key)) ** 2
            for key in _PARAM_KEYS
        )
        if distance < best_distance:
            best = phase
            best_distance = distance
    return best


def _eyelid_bounds(
    x: np.ndarray | float,
    openness: float,
    brow_furrow: float,
    breath_offset: float,
) -> tuple[np.ndarray | float, np.ndarray | float, np.ndarray | float]:
    u = np.clip(np.asarray(x) / 1.08, -1.0, 1.0)
    arch = np.maximum(0.0, 1.0 - u * u) ** 0.76
    effective_open = _clamp(openness + breath_offset * 0.45, 0.03, 1.05)
    upper_height = arch * (0.64 * effective_open)
    lower_height = arch * (0.56 * effective_open)
    if brow_furrow > 0:
        center_lift = np.exp(-u * u * 3.0)
        outer_droop = np.abs(u) ** 1.35 * arch
        upper_height = upper_height + brow_furrow * 0.11 * center_lift
        upper_height = upper_height - brow_furrow * 0.24 * outer_droop
        lower_height = lower_height * (1.0 - brow_furrow * 0.08)
    elif brow_furrow < 0:
        upper_height = upper_height + -brow_furrow * 0.22 * arch
        lower_height = lower_height + -brow_furrow * 0.14 * arch
    min_half_slit = 0.014 * arch
    upper = -np.maximum(min_half_slit, upper_height)
    lower = np.maximum(min_half_slit, lower_height)
    return upper, lower, arch


def _blink_factor(time: float, phase: NebulaPhase) -> float:
    if phase == "sleeping":
        wave = np.sin(time * 0.55) * np.sin(time * 0.23 + 1.1)
        return ((wave - 0.86) / 0.14) * 0.42 if wave > 0.86 else 0.0
    periods = {
        "idle": 5.8, "wonder": 7.4, "affection": 5.2, "melancholy": 6.8,
        "excited": 3.8, "overheating": 6.4, "thinking": 4.9,
    }
    durations = {
        "idle": 0.3, "melancholy": 0.42, "affection": 0.34,
        "excited": 0.2, "overheating": 0.16, "thinking": 0.26, "wonder": 0.26,
    }
    period = periods[phase]
    duration = durations[phase]
    cycle_index = int(np.floor(time / period))
    jitter = np.sin(cycle_index * 12.9898) * 0.45
    local_t = time - cycle_index * period - period * 0.55 - jitter
    if local_t < 0 or local_t > duration:
        return 0.0
    return float(np.sin((local_t / duration) * np.pi) ** 1.6)


def _autonomous_gaze(time: float, params: PhaseParameters) -> tuple[float, float]:
    phase = _infer_phase(params)
    w = params.gaze_wander_speed
    amp = params.gaze_wander_amp
    if phase == "idle":
        return np.sin(time * w * 0.5) * amp * 0.65, np.cos(time * w * 0.37) * amp * 0.35
    if phase == "thinking":
        saccade = np.tanh(np.sin(time * w * 0.62) * 2.1)
        return (
            saccade * amp + np.sin(time * w * 1.3) * amp * 0.25,
            -0.03 + np.cos(time * w * 0.47 + 0.8) * amp * 0.55,
        )
    if phase == "wonder":
        return (
            np.sin(time * w * 0.58) * amp * 0.95,
            -0.048 + np.sin(time * w * 0.36 + 0.6) * amp * 0.32,
        )
    if phase == "affection":
        return (
            np.sin(time * w * 0.6) * amp * 0.5,
            0.008 + np.cos(time * w * 0.45) * amp * 0.25,
        )
    if phase == "melancholy":
        return (
            np.sin(time * w * 0.45) * amp * 0.72,
            0.068 + np.sin(time * w * 0.3 + 1.1) * amp * 0.22,
        )
    if phase == "excited":
        return np.sin(time * w * 0.85) * amp, np.sin(time * w * 1.7) * amp * 0.48
    if phase == "overheating":
        return np.sin(time * w * 2.4) * amp * 0.45, np.cos(time * w * 1.9) * amp * 0.25
    return np.sin(time * w * 0.7) * amp, np.cos(time * w * 0.5) * amp * 0.5


def _speech_envelope(time: float, phase: NebulaPhase, talk_blend: float) -> SpeechState:
    blend = _clamp(talk_blend, 0.0, 1.0)
    if blend <= 0.001:
        return SpeechState(0.0, 0.0, 0.0, 0.0)
    cadences = {
        "idle": (6.8, 1.45, 0.72, 0.22),
        "thinking": (5.4, 1.15, 0.68, 0.34),
        "wonder": (4.9, 1.05, 0.74, 0.28),
        "affection": (5.8, 1.25, 0.76, 0.2),
        "melancholy": (3.9, 0.82, 0.54, 0.42),
        "sleeping": (3.2, 0.65, 0.42, 0.46),
        "excited": (10.6, 2.35, 1.0, 0.1),
        "overheating": (11.4, 2.4, 0.94, 0.16),
    }
    syllable_rate, phrase_rate, intensity_scale, pause_duty = cadences[phase]
    phrase_wave = 0.52 + 0.34 * np.sin(time * phrase_rate) + 0.24 * np.cos(time * phrase_rate * 0.57 + 1.4)
    phrase_gate = _smoothstep(pause_duty, pause_duty + 0.24, phrase_wave)
    raw_syllable = (
        0.5
        + 0.35 * np.sin(time * syllable_rate)
        + 0.22 * np.sin(time * syllable_rate * 1.73 + 0.9)
        + 0.14 * np.cos(time * syllable_rate * 2.41 - 0.5)
    )
    syllable = _clamp(float(raw_syllable), 0.0, 1.0) * phrase_gate
    level = _clamp((0.28 + 0.72 * syllable) * phrase_gate * intensity_scale * blend, 0.0, 1.0)
    vowel_width = np.sin(time * (syllable_rate * 0.58) + np.cos(time * 2.1)) * phrase_gate * blend
    return SpeechState(
        level,
        syllable * blend,
        float(vowel_width),
        time * (2.6 + syllable_rate * 0.32),
    )


def _rgb(color) -> np.ndarray:
    return np.array([color.r, color.g, color.b], dtype=np.float64)


def _lerp_rgb(color: np.ndarray, target, weight) -> np.ndarray:
    target_array = np.asarray(target, dtype=np.float64)
    scalar = np.asarray(weight, dtype=np.float64)
    if scalar.ndim == 0:
        return color + (target_array - color) * float(scalar)
    return color + (target_array - color) * scalar[..., None]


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
    cols = max(1, int(cols))
    rows = max(1, int(rows))
    t = float(t)
    phase = _infer_phase(params)
    ramp = np.array(list(PHASE_META[phase].glyph_ramp), dtype="<U1")
    talk_blend = _clamp(float(speech_level), 0.0, 1.0)
    envelope = _speech_envelope(t, phase, talk_blend)
    level = envelope.level
    syllable = envelope.syllable
    vowel_width = envelope.vowel_width
    cadence_phase = envelope.cadence_phase
    gaze_x, gaze_y = _autonomous_gaze(t, params)
    blink = _blink_factor(t, phase)

    idle_weight = _clamp(params.idle_calm, 0.0, 1.0)
    wonder_weight = _clamp(params.wonder_weight, 0.0, 1.0)
    affection_weight = _clamp(params.affection_weight, 0.0, 1.0)
    melancholy_weight = _clamp(params.melancholy_weight, 0.0, 1.0)
    overheat_weight = _clamp((params.brow_furrow - 0.25) / 0.55, 0.0, 1.0)

    aspect = max(float(cell_aspect), 1e-9)
    scale = max(min(cols / 2 * aspect, rows / 2) * 0.86, 1e-9)
    col_grid, row_grid = np.meshgrid(np.arange(cols, dtype=np.float64), np.arange(rows, dtype=np.float64))
    nx = ((col_grid - cols / 2) * aspect) / scale
    ny = (row_grid - rows / 2) / scale

    breath_wave = np.sin(t * params.breath_rate)
    breath_scale = 1.0 + breath_wave * params.breath_amp
    if abs(breath_scale) < 1e-9:
        breath_scale = 1e-9
    sx = nx / breath_scale
    sy = ny / breath_scale
    if params.tremor > 0.01:
        jitter_freq = t * 27.0
        sx = sx + np.sin(jitter_freq + ny * 9.3) * params.tremor * 0.022
        sy = sy + np.cos(jitter_freq * 1.17 + nx * 8.7) * params.tremor * 0.022

    cell_seed = _hash2d(col_grid, row_grid)
    r_base = np.hypot(sx, sy)

    star_val = np.zeros_like(sx)
    star_is_warm = np.zeros_like(sx, dtype=bool)
    star_inner_radius = 0.38
    if np.any(r_base > star_inner_radius):
        h = _hash2d(col_grid * 1.13, row_grid * 1.37)
        star_mask = (h > 0.966) & (r_base > star_inner_radius)
        twinkle = 0.6 + 0.4 * np.sin(t * (1.2 + h * 3.8) + h * 90.0)
        bright_tier = np.where(h > 0.991, 1.0, np.where(h > 0.98, 0.74, 0.46))
        star_val = np.where(star_mask, twinkle * bright_tier, 0.0)
        star_is_warm = _hash2d(row_grid * 2.17, col_grid * 1.91) > 0.48

    tilt_angle = -0.27
    cos_tilt = np.cos(tilt_angle)
    sin_tilt = np.sin(tilt_angle)
    tx = sx * cos_tilt - sy * sin_tilt
    ty = sx * sin_tilt + sy * cos_tilt
    ex = tx / _lerp(1.22, 1.15, idle_weight)
    ey = ty / _lerp(0.86, 0.92, idle_weight)
    re = np.hypot(ex, ey)

    lid_openness = _clamp(
        params.eyelid_openness * (1.0 - blink * 0.94) + level * 0.08 * talk_blend,
        0.04,
        1.04,
    )
    upper, lower, arch = _eyelid_bounds(
        sx, lid_openness, params.brow_furrow, breath_wave * params.breath_amp * 2.5,
    )
    eye_interior_dist = np.minimum(sy - upper, lower - sy)
    in_almond_x = np.abs(sx) < 1.14
    lid_feather = _lerp(0.13, 0.24, idle_weight)
    almond_mask = np.where(
        in_almond_x,
        np.clip((eye_interior_dist + lid_feather * 0.45) / lid_feather, 0.0, 1.0)
        * np.clip(arch * 2.4, 0.0, 1.0),
        0.0,
    )
    circular_eye_mask = _smoothstep(1.04, 0.42, re) * np.clip(1.0 - blink * 0.96, 0.0, 1.0)
    soft_round_blend = np.maximum(idle_weight, overheat_weight * 0.72) * (1.0 - blink)
    eye_mask = _lerp(almond_mask, np.maximum(almond_mask, circular_eye_mask * 0.96), soft_round_blend)

    lid_rim = np.zeros_like(sx)
    rim_region = in_almond_x & (arch > 0.04)
    if np.any(rim_region):
        upper_edge = _gauss(sy - upper, 0.068)
        lower_edge = _gauss(sy - lower, 0.075)
        rim_strength = _lerp(0.82, 0.18 + blink * 0.78, np.maximum(idle_weight, overheat_weight * 0.65))
        lid_rim = np.where(
            rim_region,
            np.maximum(upper_edge, lower_edge * 0.82) * arch * rim_strength,
            0.0,
        )

    base_angle = np.arctan2(ey, ex)
    swirl_spin = t * params.swirl_speed
    vortex_angle = base_angle + swirl_spin + params.swirl_twist / (re + 0.36)
    warp_x = np.cos(vortex_angle) * re
    warp_y = np.sin(vortex_angle) * re
    noise1 = _cosmic_fbm(warp_x * 1.65, warp_y * 1.65, t * (0.55 + params.swirl_speed * 0.55))
    noise2 = _cosmic_fbm(
        warp_x * 3.1 - noise1 * params.turbulence * 1.6,
        warp_y * 3.1 + noise1 * params.turbulence * 1.6,
        -t * (0.4 + params.swirl_speed * 0.4),
    )
    fine_cloud = _cosmic_fbm(ex * 4.4 + noise2 * 0.6, ey * 4.4 - noise1 * 0.6, t * 0.35)
    sleep_outer_atten = _lerp(0.62, 1.0, np.clip((lid_openness - 0.12) / 0.35, 0.0, 1.0))

    outer_cloud_radius = 0.81 + noise1 * 0.14 + fine_cloud * 0.07
    outer_blue_envelope = (
        _gauss(re - outer_cloud_radius, 0.29)
        * _smoothstep(0.38, 0.72, re + noise1 * 0.08)
        * (0.48 + 0.52 * np.maximum(0.0, noise1 * 0.65 + noise2 * 0.55 + 0.42))
        * (0.72 + 0.28 * np.sin(vortex_angle * 3.0 - re * 3.2 + noise1 * 2.0))
        * sleep_outer_atten
        * _lerp(0.96, 1.12, idle_weight)
    )
    outer_blue_tendrils = (
        _gauss(re - 1.02, 0.22)
        * np.maximum(
            0.0,
            0.42 + 0.58 * np.sin(base_angle * 7.0 + noise1 * 2.8 - re * 2.6) + fine_cloud * 0.35,
        ) ** 1.75
        * 0.52
        * sleep_outer_atten
    )

    ix = (sx - gaze_x) * cos_tilt - (sy - gaze_y) * sin_tilt
    iy = (sx - gaze_x) * sin_tilt + (sy - gaze_y) * cos_tilt
    ri = np.hypot(ix / 1.12, iy / 0.88)
    iris_angle = np.arctan2(iy / 0.88, ix / 1.12)

    orange_ring_target = _lerp(0.5, 0.49, idle_weight) + noise1 * _lerp(0.085, 0.068, idle_weight) + fine_cloud * 0.042
    orange_ring_width = _lerp(0.175, 0.168, idle_weight)
    orange_ring_band = _gauss(ri - orange_ring_target, orange_ring_width)
    iris_twist_factor = _lerp(0.55, 0.05, idle_weight)
    iris_twist_angle = (
        iris_angle
        + swirl_spin * _lerp(1.2, 0.18, idle_weight)
        + (params.swirl_twist * iris_twist_factor) / (ri + 0.22)
    )
    spoke_harmonic_a = np.sin(iris_twist_angle * 24.0 + noise1 * 1.1)
    spoke_harmonic_b = np.cos(iris_twist_angle * 39.0 - ri * 5.5 + noise2 * 0.9)
    radial_filaments = np.clip(0.56 + 0.3 * spoke_harmonic_a + 0.24 * spoke_harmonic_b, 0.12, 1.0) ** 1.2
    fiery_orange_ring = (
        orange_ring_band
        * (0.56 + 0.64 * radial_filaments)
        * (0.76 + 0.34 * np.maximum(0.0, noise2 + 0.35))
        * eye_mask
        * _lerp(1.18, 1.32, idle_weight)
    )
    cometary_spokes = np.clip(
        0.5 + 0.36 * np.sin(iris_angle * 32.0 + noise1 * 0.5) + 0.24 * np.cos(iris_angle * 51.0 - noise2 * 0.5),
        0.0,
        1.0,
    ) ** 1.65
    inner_golden_rim = (
        _gauss(ri + noise2 * 0.035 - 0.36, 0.075)
        * (0.48 + 0.72 * cometary_spokes)
        * eye_mask
        * _lerp(0.82, 1.06, idle_weight)
    )

    talk_pupil_pulse = syllable * 0.048 * talk_blend
    pupil_r = params.pupil_radius * (1.0 + breath_wave * 0.04) + talk_pupil_pulse
    cavity_floor = _lerp(0.28, 0.45, idle_weight)
    pupil_fade = np.clip((ri - pupil_r * 0.38) / (pupil_r * 0.45 + 0.02), cavity_floor, 1.0)
    inner_blue_cavity = (
        _gauss(ri - 0.22, 0.145)
        * (0.54 + 0.46 * cometary_spokes)
        * pupil_fade
        * eye_mask
        * _lerp(0.92, 1.15, idle_weight)
    )
    event_horizon_glow = _gauss(ri - pupil_r * 0.95, 0.055 + level * 0.022) * (
        _lerp(0.75, 0.55, idle_weight) + level * 0.65
    )

    cosmic_voice_rings = np.zeros_like(sx)
    cosmic_voice_wave = np.zeros_like(sx)
    if talk_blend > 0.02 and level > 0.04:
        wave_freq = _lerp(16.0, 24.0, params.turbulence * 0.5 + params.flare_intensity * 0.5)
        angular_jitter = (
            np.sin(iris_angle * 9.0 + t * 8.0) * params.brow_furrow * 0.65
            if params.brow_furrow > 0.25 else 0.0
        )
        radial_pulse = np.maximum(
            0.0, np.sin(ri * wave_freq - cadence_phase * 1.7 + angular_jitter),
        ) ** 3.5
        ring_env = _gauss(ri - 0.52, 0.45) * _smoothstep(pupil_r * 0.65, pupil_r * 1.15, ri)
        cosmic_voice_rings = radial_pulse * ring_env * level * talk_blend * 0.85
        raw_ix = sx - gaze_x
        raw_iy = sy - gaze_y
        voice_region = np.abs(raw_ix) < 0.72
        if np.any(voice_region):
            env_x = _smoothstep(0.72, 0.14, np.abs(raw_ix))
            amp_y = (0.03 + syllable * 0.13) * env_x
            harmonic = np.sin(raw_ix * (14.0 + vowel_width * 5.0) - cadence_phase * 2.2) * np.cos(
                raw_ix * 6.0 + t * 3.1,
            )
            wave_y = harmonic * amp_y
            cosmic_voice_wave = np.where(
                voice_region,
                _gauss(raw_iy - wave_y, 0.032)
                * env_x
                * level
                * talk_blend
                * (0.45 + 0.75 * eye_mask),
                0.0,
            )

    thought_wave = (
        params.ring_resonance
        * (0.5 + 0.5 * np.sin(ri * 30.0 - t * 2.6 + noise1 * 0.5)) ** 2.0
        * _gauss(ri - 0.34, 0.22)
        * 0.55
    )
    thought_nodes = np.zeros_like(sx)
    if params.ring_resonance > 0.55:
        node_weight = np.clip((params.ring_resonance - 0.55) / 0.4, 0.0, 1.0)
        for k in range(3):
            orbit_r = 0.36 + k * 0.14
            orbit_ang = t * (0.95 - k * 0.22) * (1 if k % 2 == 0 else -1) + k * 2.1
            node_x = gaze_x + np.cos(orbit_ang) * orbit_r
            node_y = gaze_y + np.sin(orbit_ang) * orbit_r * 0.78
            node_dist = np.hypot(sx - node_x, sy - node_y)
            thought_nodes = thought_nodes + _gauss(node_dist, 0.055) * node_weight * 0.95

    excited_mood_weight = np.clip(((params.smile_curve - 0.5) / 0.5) * (1.0 - affection_weight), 0.0, 1.0)
    flare_spikes = (
        np.maximum(
            0.0,
            np.sin(iris_angle * 12.0 - swirl_spin * 1.9 + noise2 * (2.2 + params.turbulence * 2.2)),
        ) ** 2.6
        * _gauss(ri - 0.56, 0.34)
        * params.flare_intensity
        * (0.58 + excited_mood_weight * 0.32)
    )
    excited_twinkles = np.zeros_like(sx)
    if excited_mood_weight > 0.2:
        glint_ang = iris_angle * 8.0 + t * 1.4
        excited_twinkles = (
            np.maximum(0.0, np.cos(glint_ang)) ** 16.0
            * _gauss(ri - 0.7, 0.4)
            * excited_mood_weight
            * 0.72
        )

    wonder_aurora = np.zeros_like(sx)
    wonder_stars = np.zeros_like(sx)
    if wonder_weight > 0.05:
        aurora_region = (sy < 0.25) & (sy > -1.25)
        if np.any(aurora_region):
            curtain_wave = np.sin(sx * 4.2 + t * 0.85 + noise1 * 1.6) * 0.5 + 0.5 * np.cos(
                sx * 7.8 - t * 0.65 + sy * 2.4,
            )
            curtain_band = _gauss(
                sy + 0.62 + np.sin(sx * 2.6 + t * 0.5) * 0.14, 0.34,
            ) * _smoothstep(1.38, 0.25, np.abs(sx))
            wonder_aurora = np.where(
                aurora_region,
                np.clip(curtain_wave * 0.65 + 0.35, 0.0, 1.0) ** 2.1
                * curtain_band
                * wonder_weight
                * 0.78,
                0.0,
            )
        wonder_stars = (
            _gauss(ri - 0.68, 0.26)
            * np.maximum(0.0, np.sin(iris_angle * 6.0 + t * 0.55)) ** 18.0
            * wonder_weight
            * 0.95
        )

    affection_glow = np.zeros_like(sx)
    affection_hearts = np.zeros_like(sx)
    if affection_weight > 0.05:
        heart_beat = 0.65 + 0.35 * np.maximum(0.0, np.sin(t * 2.2)) ** 2.0
        affection_glow = (
            _gauss(ri - 0.44, 0.28)
            * (0.35 + 0.65 * _gauss(sy + 0.08 * np.abs(sx) - 0.02, 0.36))
            * heart_beat
            * affection_weight
            * 0.56
        )
        heart_anchors = (
            (-0.78, 0.42, 1.05, 0.22, 0.1),
            (0.82, 0.38, 1.0, 0.25, 0.52),
            (-0.44, -0.35, 0.65, 0.19, 0.34),
            (0.48, -0.32, 0.68, 0.21, 0.78),
        )
        for i, (bx, y0, span, speed, phase_offset) in enumerate(heart_anchors):
            cycle = (t * speed + phase_offset) % 1.0
            hy = y0 - cycle * span
            hx = bx + np.sin(cycle * TWO_PI + i * 1.4) * 0.06
            fade = _smoothstep(0.0, 0.15, cycle) * _smoothstep(1.0, 0.72, cycle)
            dx = (sx - hx) / 0.068
            dy = -(sy - hy) / 0.068
            h_eq = np.power(dx * dx + dy * dy - 1.0, 3) - dx * dx * dy * dy * dy
            heart_value = np.where(h_eq < 0.45, _smoothstep(0.45, -0.35, h_eq) * fade * affection_weight, 0.0)
            affection_hearts = np.maximum(affection_hearts, heart_value * 1.12)

    melancholy_rain = np.zeros_like(sx)
    if melancholy_weight > 0.05:
        rain_columns = (-0.82, -0.54, -0.28, 0.04, 0.32, 0.58, 0.86)
        for i, rain_col in enumerate(rain_columns):
            rx = rain_col + np.sin(t * 0.6 + i * 1.7) * 0.025
            dx = np.abs(sx - rx)
            drop_cycle = (t * (0.28 + (i % 3) * 0.07) + i * 0.37) % 1.0
            drop_y = -0.55 + drop_cycle * 1.65
            tail_dist = drop_y - sy
            streak = (
                _gauss(dx, 0.024)
                * _smoothstep(0.24, 0.0, tail_dist)
                * _smoothstep(-0.04, 0.015, tail_dist)
                * _smoothstep(0.0, 0.12, drop_cycle)
                * _smoothstep(1.0, 0.82, drop_cycle)
            )
            in_range = (dx < 0.055) & (tail_dist > -0.04) & (tail_dist < 0.24)
            melancholy_rain = np.maximum(
                melancholy_rain,
                np.where(in_range, streak * melancholy_weight * 0.88, 0.0),
            )

    heat_steam_plumes = np.zeros_like(sx)
    thermal_pulse_waves = np.zeros_like(sx)
    cooling_mist_drops = np.zeros_like(sx)
    if overheat_weight > 0.05:
        thermal_pulse_waves = (
            (0.5 + 0.5 * np.sin(ri * 16.0 - t * 2.4 + noise1 * 0.9)) ** 2.4
            * _gauss(ri - 0.56, 0.34)
            * overheat_weight
            * (0.38 + level * 0.25)
        )
        plume_region = (sy < -0.26) & (sy > -1.24) & (np.abs(sx) < 0.88)
        if np.any(plume_region):
            for s in range(-2, 3):
                base_x = s * 0.34 + np.sin(sy * 5.2 + t * 2.8 + s * 1.4) * 0.075
                height_env = _smoothstep(-0.26, -0.52, sy) * _smoothstep(-1.24, -0.78, sy)
                rise_pulse = 0.55 + 0.45 * np.sin(sy * 4.5 + t * 3.1 + s * 1.9)
                plume = _gauss(sx - base_x, 0.048) * height_env * rise_pulse * overheat_weight
                heat_steam_plumes = np.maximum(heat_steam_plumes, np.where(plume_region, plume * 0.82, 0.0))
        drop_anchors = (
            (-0.74, -0.44, 0.56, 0.26, 0.15),
            (0.78, -0.36, 0.52, 0.29, 0.62),
            (0.56, -0.62, 0.44, 0.23, 0.38),
            (-0.52, -0.58, 0.42, 0.25, 0.84),
        )
        for i, (bx, y0, span, speed, phase_offset) in enumerate(drop_anchors):
            cycle = (t * speed + phase_offset) % 1.0
            drop_y = y0 + cycle * span
            drop_x = bx + np.sin(cycle * TWO_PI + i) * 0.025
            fade = _smoothstep(0.0, 0.14, cycle) * _smoothstep(1.0, 0.78, cycle)
            ddx = (sx - drop_x) / 0.048
            ddy = (sy - drop_y) / 0.074
            bead = np.exp(-(ddx * ddx + ddy * ddy)) * fade * overheat_weight
            cooling_mist_drops = np.maximum(cooling_mist_drops, bead * 1.05)

    star_dx = sx - gaze_x
    star_dy = sy - gaze_y
    star_dist = np.hypot(star_dx, star_dy)
    central_star_core = _gauss(star_dist, 0.044 + level * 0.018) * eye_mask * (0.98 + 0.12 * np.sin(t * 3.2))
    spike_reach = _lerp(0.14, 0.18, np.maximum(idle_weight, excited_mood_weight))
    horiz_spike = _gauss(star_dy, 0.015) * _gauss(star_dx, spike_reach) * eye_mask
    vert_spike = _gauss(star_dx, 0.015) * _gauss(star_dy, spike_reach * 0.88) * eye_mask
    diffraction_cross = np.maximum(horiz_spike, vert_spike) * _lerp(
        0.78, 1.12, np.maximum(idle_weight, excited_mood_weight),
    )
    catchlight = np.maximum(central_star_core, diffraction_cross)

    lid_veil = (
        (1.0 - eye_mask)
        * _gauss(re, 0.72)
        * (0.12 + 0.16 * np.maximum(0.0, noise1 + 0.4))
        * (0.55 + 0.45 * (1.0 - lid_openness))
        * (1.0 - idle_weight * 0.55)
    )
    lid_rim_weight = lid_rim * (0.28 + 0.38 * (1.0 - lid_openness))
    shimmer = 1.0 + np.sin(t * (3.5 + params.sparkle_rate * 6.5) + cell_seed * TWO_PI) * params.sparkle_rate * 0.14

    nebula_energy = (
        (
            outer_blue_envelope * 0.88
            + outer_blue_tendrils
            + fiery_orange_ring * 1.22
            + inner_golden_rim * 0.98
            + flare_spikes * (0.42 + 0.58 * eye_mask)
            + excited_twinkles
            + wonder_aurora
            + wonder_stars
            + affection_glow
            + affection_hearts
            + inner_blue_cavity * 0.98
            + event_horizon_glow * 0.65 * eye_mask
            + thought_wave
            + thought_nodes
            + melancholy_rain
            + thermal_pulse_waves
            + heat_steam_plumes
            + cooling_mist_drops
            + cosmic_voice_rings
            + cosmic_voice_wave * 1.15
            + lid_veil
            + lid_rim_weight
        )
        * params.luminance
        * shimmer
        + catchlight * (1.45 + wonder_weight * 0.25)
    )

    pal = params.palette
    cloud_color_warp = (
        noise1 * 0.105
        + noise2 * 0.075
        + fine_cloud * 0.055
        + (cometary_spokes - 0.5) * 0.08
        + (radial_filaments - 0.5) * 0.065
        + (cell_seed - 0.5) * 0.048
    )
    diffused_ri = ri + cloud_color_warp
    color = np.broadcast_to(_rgb(pal.outer_nebula), (rows, cols, 3)).copy()

    inner_blue_zone = _smoothstep(0.46, 0.18, diffused_ri) * eye_mask
    inner_blue_weight = np.clip(
        inner_blue_zone * (0.76 + inner_blue_cavity * 0.55) + thought_wave * 0.9 + cosmic_voice_rings * 0.55,
        0.0,
        1.0,
    )
    color = _lerp_rgb(color, _rgb(pal.iris), inner_blue_weight)

    inner_to_orange_fade = _smoothstep(0.22, 0.45, diffused_ri)
    outer_to_blue_fade = _smoothstep(0.86, 0.48, diffused_ri)
    orange_cloud_mask = inner_to_orange_fade * outer_to_blue_fade * eye_mask
    orange_ring_weight = np.clip(
        (
            fiery_orange_ring * 0.92
            + orange_cloud_mask * (0.58 + 0.34 * radial_filaments)
            + inner_golden_rim * 0.52
            + flare_spikes * 0.48
        )
        * _smoothstep(0.19, 0.39, diffused_ri),
        0.0,
        1.0,
    )
    color = _lerp_rgb(color, _rgb(pal.mid_swirl), orange_ring_weight)

    core_heat = np.clip(
        inner_golden_rim * 0.72
        + np.maximum(0.0, fiery_orange_ring - 0.85) * 0.85
        + central_star_core * 0.95
        + diffraction_cross * 0.55
        + thought_nodes * 0.95
        + excited_twinkles * 0.8
        + thermal_pulse_waves * 0.65
        + heat_steam_plumes * 0.55
        + cosmic_voice_wave * 1.1,
        0.0,
        1.0,
    )
    color = _lerp_rgb(color, _rgb(pal.core), core_heat)

    color = _lerp_rgb(
        color,
        (255.0, 222.0, 178.0),
        np.where(heat_steam_plumes > 0.2, np.clip(heat_steam_plumes * 0.85, 0.0, 0.88), 0.0),
    )
    color = _lerp_rgb(
        color,
        (108.0, 224.0, 255.0),
        np.where(cooling_mist_drops > 0.18, np.clip(cooling_mist_drops * 1.05, 0.0, 0.95), 0.0),
    )
    if wonder_weight > 0.05:
        aurora_tint = _lerp_rgb(
            np.array([84.0, 236.0, 242.0]),
            np.array([168.0, 142.0, 255.0]),
            0.5 + 0.5 * np.sin(sx * 3.1 + t),
        )
        color = _lerp_rgb(
            color,
            aurora_tint,
            np.where(wonder_aurora > 0.16, np.clip(wonder_aurora * 0.9, 0.0, 0.86), 0.0),
        )
        color = _lerp_rgb(
            color,
            (248.0, 252.0, 255.0),
            np.where(wonder_stars > 0.22, np.clip(wonder_stars, 0.0, 0.95), 0.0),
        )
    color = _lerp_rgb(
        color,
        (255.0, 138.0, 168.0),
        np.where(affection_hearts > 0.18, np.clip(affection_hearts * 1.05, 0.0, 0.96), 0.0),
    )
    color = _lerp_rgb(
        color,
        (158.0, 204.0, 255.0),
        np.where(melancholy_rain > 0.16, np.clip(melancholy_rain * 0.95, 0.0, 0.92), 0.0),
    )

    lid_blend = np.where(
        (lid_veil > 0.08) & (eye_mask < 0.45),
        np.clip((1.0 - eye_mask) * 0.58, 0.0, 0.74),
        0.0,
    )
    color = _lerp_rgb(color, _rgb(pal.lid_tint), lid_blend)
    rim_target = _lerp_rgb(_rgb(pal.iris), _rgb(pal.mid_swirl), 0.5)
    color = _lerp_rgb(
        color,
        rim_target,
        np.where(lid_rim_weight > 0.16, np.clip(lid_rim_weight * 0.75, 0.0, 0.7), 0.0),
    )
    color = _lerp_rgb(
        color,
        _rgb(pal.catchlight),
        np.where(catchlight > 0.22, np.clip(catchlight, 0.0, 1.0), 0.0),
    )

    force_glyph = np.full((rows, cols), " ", dtype="<U1")
    force_glyph = np.where(cosmic_voice_wave > 0.62, np.where(syllable > 0.6, "=", "~"), force_glyph)
    force_glyph = np.where(heat_steam_plumes > 0.34, "~", force_glyph)
    force_glyph = np.where(cooling_mist_drops > 0.44, np.where(cooling_mist_drops > 0.74, "0", "o"), force_glyph)
    force_glyph = np.where(melancholy_rain > 0.36, np.where(melancholy_rain > 0.62, "|", ":"), force_glyph)
    force_glyph = np.where(wonder_stars > 0.55, "+", force_glyph)
    force_glyph = np.where(affection_hearts > 0.58, np.where(affection_hearts > 0.85, "*", "+"), force_glyph)
    vertical_dominant = np.abs(star_dy) > np.abs(star_dx) * 1.5
    horizontal_dominant = np.abs(star_dx) > np.abs(star_dy) * 1.5
    cross_glyph = np.where(horizontal_dominant, "-", np.where(vertical_dominant, "|", "+"))
    force_glyph = np.where(diffraction_cross > 0.42, cross_glyph, force_glyph)
    force_glyph = np.where(central_star_core > 0.7, "@", force_glyph)

    star_visibility = _smoothstep(0.22, 0.08, nebula_energy)
    visible_star = star_val * star_visibility
    final_intensity = np.maximum(nebula_energy, visible_star * 0.72)
    blank = final_intensity < 0.085

    star_dominates = (visible_star > nebula_energy) & (nebula_energy < 0.16)
    star_color = np.where(
        star_is_warm[..., None],
        np.array([255.0, 224.0, 182.0]),
        _lerp_rgb(_rgb(pal.iris), _rgb(pal.catchlight), 0.65),
    )
    color = _lerp_rgb(color, star_color, np.where(star_dominates, _smoothstep(0.16, 0.08, nebula_energy), 0.0))

    star_glyph = np.where(visible_star > 0.68, "+", np.where(visible_star > 0.46, "·", "."))
    star_takes_glyph = star_dominates & (nebula_energy < 0.12)
    above_floor = np.maximum(0.0, final_intensity - 0.075)
    tone_mapped = 1.0 - np.exp(-above_floor * 1.65)
    normalized = np.clip(tone_mapped + (cell_seed - 0.5) * 0.045, 0.02, 0.999)
    ramp_index = np.clip(np.floor(normalized * len(ramp)).astype(int), 1, len(ramp) - 1)
    glyphs = np.where(force_glyph != " ", force_glyph, ramp[ramp_index])
    glyphs = np.where(star_takes_glyph, star_glyph, glyphs)
    glyphs = np.where(blank, " ", glyphs)

    colors = np.where(blank[..., None], _rgb(pal.bg), color)
    colors = np.floor(np.clip(colors, 0.0, 255.0) + 0.5).astype(np.uint8)
    return glyphs.astype("<U1"), colors
