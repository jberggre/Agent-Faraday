"""Vesper — celestial stardust owl face, ported from `.nebula-src/src/nebula/vesper.ts`.

``render`` evaluates one frame on the terminal cell grid using the shared phase
parameters, avatar theme, and the field/cell mapping from ``field.ts``. It is a
pure function: the same arguments always produce the same arrays, and all noise
comes from fixed trigonometric seeds rather than global random state.

Not ported
----------
- Persona morphs and cross-fades: the signature accepts one ``PhaseParameters``
  instance, so there is no ``fromPersona``/``morphProgress`` to blend.
- Satellite overlays, communing huddle and interactive ripples: the signature
  has no state for them; ``rippleBoost`` is therefore zero and no overlay
  character can take precedence over the face.
- ``reducedMotion``: there is no motion flag in the signature; the full motion
  scale is always used, as in the default prototype state.
- The prototype's phase-keyed blink and gaze oscillators and its speech envelope
  are selected from the dominant phase encoded in ``PhaseParameters`` and
  evaluated as in ``phases.ts``; ``speech_level`` supplies the prototype's
  ``talkBlend``.
"""
from __future__ import annotations

import math

import numpy as np

from faraday_ops.face_palettes import AvatarThemeColors
from faraday_ops.face_phases import PHASE_META, PhaseParameters

_PLUME_CYAN = np.array((84.0, 222.0, 244.0))
_GOLD_BRIGHT = np.array((255.0, 186.0, 64.0))
_HOT_CORAL = np.array((255.0, 82.0, 36.0))
_SLEEP_VIOLET = np.array((132.0, 122.0, 226.0))
_STAR_WHITE = np.array((248.0, 252.0, 255.0))
_DEEP_SLEEP = np.array((52.0, 46.0, 120.0))
_PINK_GOLD = np.array((255.0, 142.0, 172.0))
_PALE_GOLD = np.array((172.0, 204.0, 250.0))
_DREAM_GOLD = np.array((196.0, 186.0, 248.0))
_HOT_DEEP_GOLD = np.array((184.0, 52.0, 26.0))
_HEART_PINK = np.array((255.0, 136.0, 170.0))
_ROSY_CHEEK = np.array((255.0, 132.0, 168.0))
_TEAR_BLUE = np.array((142.0, 214.0, 255.0))
_SWEAT_CYAN = np.array((64.0, 226.0, 255.0))
_WARM_STAR = np.array((255.0, 224.0, 182.0))

_PHASES = (
    "idle", "thinking", "wonder", "affection",
    "excited", "melancholy", "overheating", "sleeping",
)
_SPEECH_CADENCES = {
    "idle": (6.8, 1.45, 0.72, 0.22),
    "thinking": (5.4, 1.15, 0.68, 0.34),
    "wonder": (4.9, 1.05, 0.74, 0.28),
    "affection": (5.8, 1.25, 0.76, 0.20),
    "excited": (10.6, 2.35, 1.00, 0.10),
    "melancholy": (3.9, 0.82, 0.54, 0.42),
    "overheating": (11.4, 2.40, 0.94, 0.16),
    "sleeping": (3.2, 0.65, 0.42, 0.46),
}
_SPEECH_RATES = {phase: cadence[0] for phase, cadence in _SPEECH_CADENCES.items()}
_BLINK_SHAPES = {
    "idle": (5.8, 0.30), "thinking": (4.9, 0.26), "wonder": (7.4, 0.26),
    "affection": (5.2, 0.34), "excited": (3.8, 0.20), "melancholy": (6.8, 0.42),
    "overheating": (6.4, 0.16), "sleeping": (0.0, 0.0),
}


def _clamp(values, low: float, high: float):
    return np.clip(values, low, high)


def _smoothstep(edge0, edge1, values):
    low = np.asarray(edge0)
    high = np.asarray(edge1)
    samples = np.asarray(values)
    width = high - low
    degenerate = width == 0.0
    safe_width = np.where(degenerate, 1.0, width)
    t = _clamp((samples - low) / safe_width, 0.0, 1.0)
    t = np.where(degenerate, np.where(samples < low, 0.0, 1.0), t)
    return t * t * (3.0 - 2.0 * t)


def _blend(first, second, amount):
    return first + (second - first) * np.asarray(amount, dtype=float)[..., None]


def _as_field(rgb: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    return np.broadcast_to(rgb, shape + (3,)).copy()


def _rgb(value) -> np.ndarray:
    return np.array((value.r, value.g, value.b), dtype=float)


def _hash2d(x, y):
    value = np.sin(x * 127.1 + y * 311.7) * 43758.5453123
    return value - np.floor(value)


def _cosmic_fbm(x, y, t: float):
    a = np.sin(x * 2.3 + t * 0.7 + np.cos(y * 2.1 - t * 0.5))
    b = np.cos(y * 3.7 - t * 0.6 + np.sin(x * 3.1 + t * 0.8)) * 0.55
    c = np.sin((x + y) * 5.2 + t * 1.1) * 0.28
    return (a + b + c) / 1.83


def _feather_noise(x, y, t: float):
    a = np.sin(x * 3.8 + t * 1.4 + np.cos(y * 3.4 - t * 1.1))
    b = np.cos(y * 5.2 - t * 1.3 + np.sin(x * 4.5 + t * 1.5)) * 0.55
    return (a + b) / 1.55


def _phase_weights(params: PhaseParameters) -> dict[str, float]:
    idle = _clamp(params.idle_calm, 0.0, 1.0)
    wonder = _clamp(params.wonder_weight, 0.0, 1.0)
    affection = _clamp(params.affection_weight, 0.0, 1.0)
    melancholy = _clamp(params.melancholy_weight, 0.0, 1.0)
    sleep = _clamp((0.35 - params.eyelid_openness) / 0.22, 0.0, 1.0)
    overheat = _clamp((params.brow_furrow - 0.2) / 0.6, 0.0, 1.0)
    excited = _clamp(
        ((params.smile_curve - 0.45) / 0.5) * (1.0 - affection), 0.0, 1.0,
    )
    thinking = _clamp(
        (1.0 - idle) * (1.0 - sleep) * (1.0 - overheat)
        * (1.0 - excited * 0.85) * (1.0 - wonder)
        * (1.0 - affection) * (1.0 - melancholy),
        0.0, 1.0,
    )
    return {
        "idle": float(idle), "thinking": float(thinking), "wonder": float(wonder),
        "affection": float(affection), "excited": float(excited),
        "melancholy": float(melancholy), "overheating": float(overheat),
        "sleeping": float(sleep),
    }


def _blink_for_phase(t: float, phase: str) -> float:
    if phase == "sleeping":
        wave = math.sin(t * 0.55) * math.sin(t * 0.23 + 1.1)
        return ((wave - 0.86) / 0.14) * 0.42 if wave > 0.86 else 0.0
    period, duration = _BLINK_SHAPES[phase]
    cycle = math.floor(t / period)
    jitter = math.sin(cycle * 12.9898) * 0.45
    local = t - cycle * period - period * 0.55 - jitter
    if 0.0 <= local <= duration:
        return math.sin(local / duration * math.pi) ** 1.6
    return 0.0


def _gaze_for_phase(t: float, params: PhaseParameters, phase: str) -> tuple[float, float]:
    speed, amp = params.gaze_wander_speed, params.gaze_wander_amp
    if phase == "idle":
        return math.sin(t * speed * 0.5) * amp * 0.65, math.cos(t * speed * 0.37) * amp * 0.35
    if phase == "thinking":
        saccade = math.tanh(math.sin(t * speed * 0.62) * 2.1)
        return (
            saccade * amp + math.sin(t * speed * 1.3) * amp * 0.25,
            -0.03 + math.cos(t * speed * 0.47 + 0.8) * amp * 0.55,
        )
    if phase == "wonder":
        return (
            math.sin(t * speed * 0.58) * amp * 0.95,
            -0.048 + math.sin(t * speed * 0.36 + 0.6) * amp * 0.32,
        )
    if phase == "affection":
        return math.sin(t * speed * 0.6) * amp * 0.5, 0.008 + math.cos(t * speed * 0.45) * amp * 0.25
    if phase == "melancholy":
        return (
            math.sin(t * speed * 0.45) * amp * 0.72,
            0.068 + math.sin(t * speed * 0.3 + 1.1) * amp * 0.22,
        )
    if phase == "excited":
        return math.sin(t * speed * 0.85) * amp, math.sin(t * speed * 1.7) * amp * 0.48
    if phase == "overheating":
        return math.sin(t * speed * 2.4) * amp * 0.45, math.cos(t * speed * 1.9) * amp * 0.25
    return math.sin(t * speed * 0.7) * amp, math.cos(t * speed * 0.5) * amp * 0.5


def _speech_envelope(t: float, phase: str, talk_blend: float):
    blend = min(max(float(talk_blend), 0.0), 1.0)
    if blend <= 0.001:
        return 0.0, 0.0, 0.0, 0.0
    syllable_rate, phrase_rate, intensity_scale, pause_duty = _SPEECH_CADENCES[phase]
    phrase_wave = (
        0.52 + 0.34 * math.sin(t * phrase_rate)
        + 0.24 * math.cos(t * phrase_rate * 0.57 + 1.4)
    )
    phrase_gate = float(_smoothstep(pause_duty, pause_duty + 0.24, phrase_wave))
    raw_syllable = (
        0.5 + 0.35 * math.sin(t * syllable_rate)
        + 0.22 * math.sin(t * syllable_rate * 1.73 + 0.9)
        + 0.14 * math.cos(t * syllable_rate * 2.41 - 0.5)
    )
    syllable = min(max(raw_syllable, 0.0), 1.0) * phrase_gate
    level = min(
        max((0.28 + 0.72 * syllable) * phrase_gate * intensity_scale * blend, 0.0), 1.0,
    )
    vowel = math.sin(t * (syllable_rate * 0.58) + math.cos(t * 2.1)) * phrase_gate * blend
    cadence = t * (2.6 + syllable_rate * 0.32)
    return level, syllable * blend, vowel, cadence


def _derived_state(params: PhaseParameters, t: float, speech_level: float):
    weights = _phase_weights(params)
    dominant = max(_PHASES, key=lambda phase: weights[phase])
    gaze_x, gaze_y = _gaze_for_phase(t, params, dominant)
    blink = _blink_for_phase(t, dominant)
    level, syllable, vowel, cadence = _speech_envelope(t, dominant, speech_level)
    return dominant, gaze_x, gaze_y, blink, level, syllable, vowel, cadence


def _starfield(sx, sy, col_grid, row_grid, t: float, palette):
    r_base = np.hypot(sx, sy)
    h = _hash2d(col_grid * 1.13, row_grid * 1.37)
    star = np.zeros_like(sx)
    warm = np.zeros_like(sx, dtype=bool)
    is_star = (r_base > 0.26) & (h > 0.954)
    if is_star.any():
        twinkle = 0.6 + 0.4 * np.sin(t * (1.2 + h * 3.8) + h * 90.0)
        tier = np.where(h > 0.991, 1.0, np.where(h > 0.98, 0.74, 0.46))
        fade = _smoothstep(0.35, 0.78, r_base)
        star = np.where(is_star, twinkle * tier * (0.45 + 0.55 * fade), 0.0)
        warm = is_star & (_hash2d(row_grid * 2.17, col_grid * 1.91) > 0.48)
    is_dust = (r_base > 0.68) & (r_base < 1.55) & (h > 0.89) & ~is_star
    if is_dust.any():
        dust = _cosmic_fbm(sx * 2.2, sy * 2.2, t * 0.25)
        envelope = np.exp(-(((r_base - 1.05) / 0.38) ** 2))
        value = (0.11 + 0.08 * dust) * envelope
        star = np.where(is_dust & (dust > 0.15), value, star)
        warm = np.where(is_dust & (dust > 0.15), np.sin(np.arctan2(sy, sx) * 2 + dust * 2) > 0, warm)
    star_colour = _blend(_rgb(palette.iris), _rgb(palette.catchlight), 0.65)
    return star, warm, star_colour


def _beak(x, y, t: float, weights, level: float, syllable: float, vowel: float):
    overheat = weights["overheating"]
    wonder = weights["wonder"]
    sleep = weights["sleeping"]
    excited = weights["excited"]
    pant = overheat * (0.045 + 0.025 * math.sin(t * 6.2))
    wonder_open = wonder * (0.052 + 0.008 * math.sin(t * 1.5))
    talk_amp = 0.045 if sleep > 0.5 else 0.115 if excited > 0.4 else 0.088
    talk_jaw = syllable * talk_amp
    open_amount = max(
        pant, wonder_open, talk_jaw + excited * 0.038 * 0.45,
    )
    region = (np.abs(x) < 0.17) & (y > -0.015) & (y < 0.345 + open_amount)
    upper_region = region & (y >= 0.005) & (y <= 0.285)
    upper_width = np.where(
        y < 0.135,
        0.012 + 0.103 * _clamp((y - 0.025) / 0.11, 0.0, 1.0),
        0.115 - 0.101 * _clamp((y - 0.135) / 0.13, 0.0, 1.0),
    )
    edge = np.abs(x) - upper_width
    in_upper = _smoothstep(0.028, -0.018, edge)
    rim = np.exp(-((edge / 0.024) ** 2))
    glow = np.where(upper_region, np.maximum(in_upper * 0.95, rim * 1.15), 0.0)
    tip = np.where(upper_region, np.exp(-(((np.hypot(x, y - 0.265)) / 0.034) ** 2)), 0.0)
    interior = np.zeros_like(x)
    if open_amount > 0.016:
        lower_top = 0.155
        lower_tip = 0.265 + open_amount
        lower_region = region & (y > lower_top) & (y < lower_tip + 0.03)
        progress = _clamp((y - lower_top) / np.maximum(0.04, lower_tip - lower_top), 0.0, 1.0)
        half_width = 0.092 * (1.0 + vowel * 0.18) + (0.014 - 0.092 * (1.0 + vowel * 0.18)) * progress
        lower_edge = np.abs(x) - half_width
        lower_rim = np.exp(-((lower_edge / 0.024) ** 2)) * _smoothstep(0.0, 0.15, progress)
        glow = np.maximum(glow, np.where(lower_region, lower_rim * 1.12, 0.0))
        mouth_region = (
            lower_region & (np.abs(x) < half_width * 0.85)
            & (y > 0.185) & (y < lower_tip - 0.015)
        )
        interior = np.where(
            mouth_region,
            (0.55 + level * 0.7 + overheat * 0.45)
            * _smoothstep(half_width, half_width * 0.35, np.abs(x)),
            0.0,
        )
    return glow, tip, interior, open_amount


def render(
    params: PhaseParameters, *, t: float, cols: int, rows: int,
    theme: AvatarThemeColors, speech_level: float = 0.0,
    cell_aspect: float = 0.5,
) -> tuple[np.ndarray, np.ndarray]:
    """Render one Vesper frame as ``(glyphs, colours)`` arrays.

    ``glyphs`` has dtype ``<U1`` and shape ``(rows, cols)``; ``colours`` has
    dtype ``uint8`` and shape ``(rows, cols, 3)``. ``t`` is in seconds and
    ``cell_aspect`` is terminal cell width divided by cell height.
    """
    width, height = max(1, int(cols)), max(1, int(rows))
    shape = (height, width)
    aspect = float(cell_aspect) if float(cell_aspect) > 0.0 else 0.5
    scale = min(width * aspect / 2.0, height / 2.0) * 0.86
    row_grid, col_grid = np.mgrid[0:height, 0:width]
    ny = (row_grid - height / 2.0) / scale
    nx = (col_grid - width / 2.0) * aspect / scale
    cell_seed = _hash2d(col_grid, row_grid)

    now = float(t)
    breath_wave = math.sin(now * params.breath_rate)
    breath_scale = 1.0 + breath_wave * params.breath_amp
    if abs(breath_scale) < 1e-9:
        breath_scale = 1e-9
    sx = nx / breath_scale
    sy = ny / breath_scale
    if params.tremor > 0.01:
        jitter = now * 27.0
        sx = sx + np.sin(jitter + ny * 9.3) * params.tremor * 0.022
        sy = sy + np.cos(jitter * 1.17 + nx * 8.7) * params.tremor * 0.022

    star, star_warm, star_colour = _starfield(sx, sy, col_grid, row_grid, now, params.palette)
    dominant, gaze_x, gaze_y, blink, level, syllable, vowel, cadence = _derived_state(
        params, now, speech_level,
    )
    weights = _phase_weights(params)
    idle = weights["idle"]
    thinking = weights["thinking"]
    wonder = weights["wonder"]
    affection = weights["affection"]
    excited = weights["excited"]
    melancholy = weights["melancholy"]
    overheat = weights["overheating"]
    sleep = weights["sleeping"]

    head_tilt = (
        thinking * (0.11 + 0.03 * math.sin(now * 0.9))
        + affection * math.sin(now * 1.1) * 0.065
        - melancholy * 0.075
        + excited * math.sin(now * 3.2) * 0.035
        + level * math.sin(cadence * 0.65) * 0.025
    )
    cos_tilt, sin_tilt = math.cos(head_tilt), math.sin(head_tilt)
    talk_bob = level * (0.012 + excited * 0.018 + overheat * 0.012) * math.sin(cadence * 0.85)
    bob_amp = (
        (0.014 + (0.026 - 0.014) * float(np.clip(excited + affection * 0.3, 0.0, 1.0)))
        * (1.0 - overheat * 0.5) * (1.0 - idle * 0.5) * (1.0 - melancholy * 0.45)
    )
    shifted_y = sy - math.sin(now * params.breath_rate) * bob_amp - talk_bob - melancholy * 0.032
    pivot = 0.16
    rx = sx * cos_tilt - (shifted_y - pivot) * sin_tilt
    ry = sx * sin_tilt + (shifted_y - pivot) * cos_tilt + pivot
    head_blend = _smoothstep(0.62, 0.12, shifted_y)
    x = sx + (rx - sx) * head_blend
    y = shifted_y + (ry - shifted_y) * head_blend

    f_noise = _feather_noise(
        x * 1.5, y * 1.5, now * (0.35 + params.swirl_speed * 0.55 + level * 0.3),
    )

    plume_mid = _rgb(theme.primary_idle)
    plume_deep_base = _rgb(theme.primary_deep)
    plume_cyan_base = _rgb(theme.core_glow)
    gold_bright_base = _rgb(theme.secondary_bright)
    gold_deep_base = _rgb(theme.secondary_deep)
    plume_blue = _blend(plume_mid, _SLEEP_VIOLET, sleep * 0.48 + melancholy * 0.42)
    plume_blue = _blend(plume_blue, plume_cyan_base, excited * 0.35 + wonder * 0.42)
    plume_deep = _blend(plume_deep_base, _DEEP_SLEEP, sleep * 0.5 + melancholy * 0.45)
    accent_gold = _blend(gold_bright_base, _HOT_CORAL, overheat * 0.52)
    accent_gold = _blend(accent_gold, _PINK_GOLD, affection * 0.62)
    accent_gold = _blend(accent_gold, _PALE_GOLD, melancholy * 0.55)
    accent_gold = _blend(accent_gold, _DREAM_GOLD, sleep * 0.45)
    deep_gold = _blend(gold_deep_base, _HOT_DEEP_GOLD, overheat * 0.56)

    radial = np.hypot(x, y)
    theta = np.arctan2(y, x)
    swirl_angle = theta + now * (0.07 + params.swirl_speed * 0.24) + 0.42 / (radial + 0.45)
    dust_a = _feather_noise(
        np.cos(swirl_angle) * radial * 1.5,
        np.sin(swirl_angle) * radial * 1.5,
        now * 0.28,
    )
    dust_b = _feather_noise(x * 2.6 - dust_a * 0.5, y * 2.6 + dust_a * 0.5, -now * 0.22)
    dust_band = np.exp(-(((radial - (1.02 + dust_a * 0.13)) / 0.34) ** 2)) * _smoothstep(
        0.58, 0.88, radial,
    )
    nebula_dust = (
        dust_band
        * _clamp(
            0.5 + 0.36 * np.sin(swirl_angle * 3.0 - radial * 3.8 + dust_b * 2.0) + 0.25 * dust_a,
            0.16, 1.0,
        )
        * (0.24 + 0.12 * (1.0 - sleep * 0.45))
    )
    dust_gold_mix = _clamp(
        0.4 + 0.48 * np.sin(theta * 2.0 - radial * 3.1 + dust_a * 2.2 + now * 0.35), 0.0, 1.0,
    )

    head_x = x / 0.78
    head_y = (y + 0.1) / 0.66
    head_r = np.hypot(head_x, head_y)
    head_mask = _smoothstep(1.06, 0.74, head_r + f_noise * 0.035)
    head_outline = np.exp(-(((head_r - 0.96 + f_noise * 0.032) / 0.11) ** 2)) * _smoothstep(
        0.45, 0.08, y,
    )

    body_t = _clamp((y - 0.24) / 0.7, 0.0, 1.0)
    shoulder = (0.68 + 0.24 * np.sin(body_t * math.pi * 0.85)) * (1.0 + excited * 0.06)
    bx = np.abs(x) / shoulder
    body_fade = _smoothstep(1.0, 0.68, y) * _smoothstep(0.18, 0.34, y)
    body_region = (y > 0.2) & (y < 1.02) & (np.abs(x) < 1.1)
    in_body = _smoothstep(1.08, 0.74, bx + f_noise * 0.04) * body_fade * body_region
    feather_wave = np.sin(x * 16.5 + np.floor(y * 12.0) * 1.55) * 0.5 + 0.5
    row_wave = np.sin((y + feather_wave * 0.038 - level * 0.015) * 26.0) * 0.5 + 0.5
    chest_scallops = (
        in_body * row_wave ** 2.2 * _smoothstep(0.88, 0.18, bx)
        * (0.32 + 0.18 * (1.0 - sleep * 0.5) + level * 0.16)
    )
    body_feathers = in_body * (0.16 + 0.1 * np.maximum(f_noise + 0.3, 0.0))
    body_outline = (
        np.exp(-(((bx - 0.96 + f_noise * 0.04) / 0.12) ** 2)) * body_fade * 0.66 * body_region
    )

    side_sign = np.where(x < 0.0, -1.0, 1.0)
    abs_x = np.abs(x)
    tuft_angle = (
        0.72 + excited * 0.36 + wonder * 0.42 - affection * 0.22
        - melancholy * 0.62 - sleep * 0.56 - overheat * 0.74
        + thinking * np.where(side_sign > 0.0, 0.32, -0.16)
        + np.sin(now * (2.6 + excited * 3.5) + side_sign * 0.9)
        * (0.03 + excited * 0.05 + level * 0.07)
    )
    tuft_length = (
        0.48 + excited * 0.14 + wonder * 0.15 - melancholy * 0.06
        - sleep * 0.12 - overheat * 0.04 + thinking * np.where(side_sign > 0.0, 0.08, -0.02)
    )
    rel_x, rel_y = abs_x - 0.42, y + 0.48
    along = rel_x * np.cos(tuft_angle) + rel_y * -np.sin(tuft_angle)
    perp = -rel_x * -np.sin(tuft_angle) + rel_y * np.cos(tuft_angle)
    u = _clamp(along / tuft_length, 0.0, 1.0)
    curve = u * u * (0.055 + (-0.04 - 0.055) * overheat)
    half_width = 0.125 + (0.024 - 0.125) * u ** 0.85
    strand = 0.72 + 0.28 * np.sin(perp * 38.0 + along * 14.0 + f_noise * 1.8)
    length_env = _smoothstep(-0.06, 0.06, along) * _smoothstep(
        tuft_length + 0.08, tuft_length - 0.04, along,
    )
    tuft_core = np.exp(-(((perp - curve) / half_width) ** 2)) * length_env * strand
    tuft_region = (
        (abs_x > 0.2) & (abs_x < 1.15) & (y < -0.18) & (y > -1.12)
        & (along > -0.08) & (along < tuft_length + 0.12)
    )
    ear_tufts = np.where(tuft_region, tuft_core * 1.05, 0.0)
    tuft_tip = np.where(tuft_region, tuft_core * _smoothstep(0.45, 0.92, u), 0.0)

    left_disc = np.hypot((x + 0.28) / 0.365, (y + 0.08) / 0.365)
    right_disc = np.hypot((x - 0.28) / 0.365, (y + 0.08) / 0.365)
    smooth_k = 0.18
    union = _clamp(0.5 + 0.5 * (right_disc - left_disc) / smooth_k, 0.0, 1.0)
    disc_field = right_disc + (left_disc - right_disc) * union - smooth_k * union * (1.0 - union)
    ex = x - side_sign * 0.295
    ey = y + 0.11
    disc_angle = np.arctan2(ey, ex)
    radial_disc = 0.62 + 0.38 * np.sin(disc_angle * 22.0 + f_noise * 1.5)
    disc_rim = (
        np.exp(-(((disc_field - 0.98 + f_noise * 0.025) / 0.088) ** 2))
        * radial_disc * (0.88 + excited * 0.22)
    )
    disc_interior = _smoothstep(1.02, 0.65, disc_field) * (0.14 + 0.08 * radial_disc)
    crest_distance = np.abs(y - (-0.28 + np.abs(x) * 0.56))
    brow_crest = np.where(
        np.abs(x) < 0.34,
        np.exp(-((crest_distance / 0.044) ** 2)) * _smoothstep(0.34, 0.04, np.abs(x))
        * (0.74 + thinking * 0.24),
        0.0,
    )

    eye_open = _clamp(
        params.eyelid_openness * (1.0 - blink * 0.95) + level * excited * 0.05, 0.04, 1.08,
    )
    big_eye = max(excited, wonder)
    eye_width = 0.205 + (0.236 - 0.205) * big_eye
    eye_norm = _clamp(ex / eye_width, -1.0, 1.0)
    eye_arch = np.maximum(0.0, 1.0 - eye_norm * eye_norm) ** 0.72
    upper = -eye_arch * (0.195 + (0.234 - 0.195) * big_eye) * eye_open
    lower = eye_arch * (0.185 + (0.218 - 0.185) * big_eye) * eye_open
    if idle > 0.05:
        upper = upper + idle * 0.02 * eye_arch
    if thinking > 0.1:
        lower = lower - thinking * 0.042 * eye_arch
        upper = upper + np.where(side_sign < 0.0, thinking * 0.03 * eye_arch, 0.0)
    outer_droop = _clamp(ex * side_sign / eye_width, -1.0, 1.0)
    if melancholy > 0.05:
        upper = upper + melancholy * (0.048 + 0.062 * outer_droop) * eye_arch
    if overheat > 0.05:
        upper = upper + overheat * (0.055 + 0.072 * outer_droop) * eye_arch
        lower = lower - overheat * 0.025 * eye_arch

    near_eye = np.abs(ex) < eye_width
    crescent_y = 0.038 * (1.0 - eye_norm * eye_norm)
    sleep_line = np.where(
        (sleep > 0.15) & near_eye,
        np.exp(-(((ey - crescent_y) / 0.032) ** 2)) * eye_arch * sleep,
        0.0,
    )
    happy_y = -0.062 * (1.0 - eye_norm * eye_norm) + 0.028
    happy_line = np.where(
        (affection > 0.15) & near_eye,
        np.exp(-(((ey - happy_y) / 0.034) ** 2)) * _smoothstep(1.0, 0.64, np.abs(eye_norm))
        * affection * 1.26,
        0.0,
    )
    closed_blend = _clamp(sleep + affection * 0.94, 0.0, 1.0)
    eye_depth = np.minimum(ey - upper, lower - ey)
    eye_mask = np.where(
        near_eye & (closed_blend < 0.88),
        _clamp((eye_depth + 0.015) / 0.034, 0.0, 1.0)
        * _clamp(eye_arch * 2.5, 0.0, 1.0) * (1.0 - closed_blend * 0.94),
        0.0,
    )
    eye_rim = np.where(
        near_eye & (eye_arch > 0.08),
        np.maximum(
            np.exp(-(((ey - upper) / 0.028) ** 2)),
            np.exp(-(((ey - lower) / 0.028) ** 2)) * 0.88,
        ) * eye_arch * (1.0 - closed_blend * 0.88),
        0.0,
    )

    external_focus = 0.0
    pupil_x = _clamp(
        gaze_x * 0.42 + thinking * 0.032 * (1.0 - external_focus), -0.075, 0.075,
    )
    pupil_y = _clamp(
        gaze_y * 0.34
        + (-thinking * 0.026 - wonder * 0.024 + melancholy * 0.038) * (1.0 - external_focus),
        -0.06, 0.06,
    )
    px, py = ex - pupil_x, ey - pupil_y
    pupil_dist = np.hypot(px, py)
    pupil_r = 0.068 + (0.11 - 0.068) * _clamp((params.pupil_radius - 0.1) / 0.16, 0.0, 1.0)
    spokes = 0.76 + 0.24 * np.sin(np.arctan2(py, px) * 14.0 + now * 0.9)
    iris_glow = (
        eye_mask * spokes
        * (0.55 + 0.65 * np.exp(-(((pupil_dist - pupil_r * 1.25) / 0.065) ** 2)))
        * _smoothstep(pupil_r * 0.68, pupil_r * 1.02, pupil_dist)
    )
    catch_a = np.hypot(px + 0.032, py + 0.032)
    catch_b = np.hypot(px - 0.028, py - 0.022)
    catchlight = np.maximum(
        np.exp(-((catch_a / (0.03 + (0.04 - 0.03) * wonder)) ** 2)) * (1.48 + wonder * 0.28),
        np.exp(-((catch_b / (0.018 + (0.026 - 0.018) * (wonder + melancholy * 0.6))) ** 2))
        * (0.9 + wonder * 0.4 + melancholy * 0.3),
    ) * eye_mask
    star_weight = max(excited, wonder)
    if star_weight > 0.2:
        star_h = np.exp(-((py / 0.018) ** 2)) * np.exp(-((px / 0.086) ** 2))
        star_v = np.exp(-((px / 0.018) ** 2)) * np.exp(-((py / 0.086) ** 2))
        catchlight = np.maximum(
            catchlight, np.maximum(star_h, star_v) * eye_mask * star_weight * 1.44,
        )
    pupil_void = (
        eye_mask * _smoothstep(pupil_r * 0.94, pupil_r * 0.56, pupil_dist)
        * (1.0 - _clamp(catchlight, 0.0, 1.0))
    )

    beak_glow, beak_tip, beak_mouth, beak_open = _beak(
        x, y, now, weights, level, syllable, vowel,
    )
    cheek_left = np.hypot((x + 0.48) / 0.15, (y - 0.13) / 0.105)
    cheek_right = np.hypot((x - 0.48) / 0.15, (y - 0.13) / 0.105)
    cheek_glow = (
        np.exp(-(cheek_left ** 2) * 1.6) + np.exp(-(cheek_right ** 2) * 1.6)
    ) * (params.cheek_glow * 0.75 + overheat * 0.4 + level * 0.2) * 0.58

    constellation = np.zeros_like(x)
    constellations = (
        (0.78, -0.92, 0.045), (0.96, -0.82, 0.058), (1.08, -0.98, 0.072),
    )
    if thinking > 0.2:
        for index, (cx, cy, radius) in enumerate(constellations):
            bob = math.sin(now * 2.1 + index * 1.3) * 0.02
            dist = np.hypot(x - cx, y - (cy + bob))
            twinkle = 0.7 + 0.3 * math.sin(now * 3.4 + index * 1.9)
            constellation = constellation + np.exp(-((dist / radius) ** 2)) * twinkle * thinking * 1.05

    sparkles = np.zeros_like(x)
    if excited > 0.2:
        for cx, cy, phase in (
            (-0.96, -0.66, 0.3), (0.98, -0.62, 1.9), (-0.98, 0.18, 3.4),
            (0.98, 0.24, 4.7), (0.0, -0.94, 2.5),
        ):
            twinkle = (0.5 + 0.5 * math.sin(now * 4.5 + phase + level * 2.0)) ** 1.6
            dx, dy = np.abs(x - cx), np.abs(y - cy)
            arm = 0.11 * twinkle + 0.02
            horizontal = np.exp(-((dy / 0.024) ** 2)) * np.exp(-((dx / arm) ** 2))
            vertical = np.exp(-((dx / 0.024) ** 2)) * np.exp(-((dy / arm) ** 2))
            sparkles = sparkles + np.maximum(horizontal, vertical) * twinkle * excited * 0.95

    crown = np.zeros_like(x)
    if wonder > 0.15:
        for cx, cy, phase in (
            (-0.78, -0.92, 0.4), (-0.34, -1.04, 1.8), (0.0, -1.08, 2.9),
            (0.36, -1.04, 4.1), (0.8, -0.9, 5.2),
        ):
            bob = math.sin(now * 1.5 + phase) * 0.025
            twinkle = (0.55 + 0.45 * math.sin(now * 3.1 + phase)) ** 1.4
            dx, dy = np.abs(x - cx), np.abs(y - (cy + bob))
            arm = 0.095 * twinkle + 0.02
            cross = np.maximum(
                np.exp(-((dy / 0.02) ** 2)) * np.exp(-((dx / arm) ** 2)),
                np.exp(-((dx / 0.02) ** 2)) * np.exp(-((dy / arm) ** 2)),
            )
            crown = np.maximum(crown, cross * twinkle * wonder * 1.08)

    hearts = np.zeros_like(x)
    if affection > 0.15:
        for index, (bx, y0, span, speed, phase, size) in enumerate((
            (-0.84, 0.14, 0.84, 0.26, 0.18, 0.068),
            (0.84, 0.2, 0.88, 0.29, 0.62, 0.07),
            (0.0, -0.58, 0.56, 0.23, 0.4, 0.06),
        )):
            cycle = (now * speed + phase) % 1.0
            heart_y = y0 - cycle * span
            heart_x = bx + math.sin(cycle * math.pi * 2.0 + index * 1.5) * 0.05
            fade = _smoothstep(0.0, 0.16, cycle) * _smoothstep(1.0, 0.72, cycle)
            dx, dy = (x - heart_x) / size, -(y - heart_y) / size
            equation = (dx * dx + dy * dy - 1.0) ** 3 - dx * dx * dy ** 3
            hearts = np.maximum(
                hearts, np.where(equation < 0.42, _smoothstep(0.42, -0.32, equation) * fade * affection * 1.15, 0.0),
            )

    tears = np.zeros_like(x)
    tear_glint = np.zeros_like(x)
    if melancholy > 0.15:
        for index, (bx, y0, span, speed, phase) in enumerate((
            (-0.42, 0.04, 0.34, 0.3, 0.15), (0.42, 0.04, 0.34, 0.3, 0.64),
        )):
            cycle = (now * speed + phase) % 1.0
            drop_y = y0 + cycle * cycle * span
            fade = _smoothstep(0.0, 0.12, cycle) * _smoothstep(1.0, 0.8, cycle)
            tdx, tdy = x - bx, y - drop_y
            region = (np.abs(tdx) < 0.09) & (tdy > -0.11) & (tdy < 0.08)
            bulb = np.exp(-((tdx / 0.044) ** 2) - (tdy / 0.048) ** 2) * fade * melancholy
            tail_width = 0.032 + (0.008 - 0.032) * _clamp(-tdy / 0.095, 0.0, 1.0)
            tail = np.where(
                (tdy < 0.0) & (tdy > -0.1),
                np.exp(-((tdx / tail_width) ** 2)) * fade * melancholy * 0.85,
                0.0,
            )
            tears = np.maximum(tears, np.where(region, np.maximum(bulb * 1.38, tail * 1.12), 0.0))
            glint_dist = np.hypot(tdx + 0.014, tdy + 0.012)
            tear_glint = np.maximum(
                tear_glint, np.where(region, np.exp(-((glint_dist / 0.02) ** 2)) * fade * melancholy, 0.0),
            )

    heat = np.zeros_like(x)
    sweat = np.zeros_like(x)
    sweat_tail = np.zeros_like(x)
    sweat_glint = np.zeros_like(x)
    if overheat > 0.1:
        heat_region = (y < -0.58) & (y > -1.06) & (np.abs(x) < 0.7)
        for index, base in enumerate((-0.42, 0.0, 0.42)):
            wave_x = base + np.sin(y * 17.0 + now * 5.0 + index * 2.1) * 0.04
            envelope = _smoothstep(-1.05, -0.88, y) * _smoothstep(-0.58, -0.7, y)
            plume = np.exp(-(((x - wave_x) / 0.025) ** 2)) * envelope
            heat = np.maximum(heat, np.where(heat_region, plume * overheat * 0.78, 0.0))
        for base_x, start_y, travel, speed, phase, scale in (
            (-0.56, -0.44, 0.22, 0.54, 0.12, 1.32),
            (0.58, -0.34, 0.24, 0.6, 0.58, 1.28),
            (-0.66, 0.06, 0.2, 0.52, 0.36, 1.12),
            (0.66, 0.1, 0.2, 0.56, 0.82, 1.1),
        ):
            cycle = (now * speed + phase) % 1.0
            life = _smoothstep(0.0, 0.1, cycle) * _smoothstep(1.0, 0.85, cycle)
            drop_y = start_y + cycle * cycle * travel
            dx, dy = (x - base_x) / scale, (y - drop_y) / scale
            region = (np.abs(dx) < 0.14) & (dy > -0.17) & (dy < 0.1)
            bulb_dist = np.hypot(dx / 0.06, dy / 0.062)
            bulb = np.exp(-(bulb_dist ** 2) * 1.35) * life * overheat
            tail_progress = _clamp(-dy / 0.14, 0.0, 1.0)
            tail_width = 0.046 + (0.01 - 0.046) * tail_progress
            tail = np.where(
                (dy < 0.0) & (dy > -0.15),
                np.exp(-((dx / tail_width) ** 2)) * (1.0 - tail_progress * 0.3) * life * overheat,
                0.0,
            )
            drop = np.where(region, np.maximum(bulb * 1.4, tail * 1.2), 0.0)
            best = drop > sweat
            sweat = np.maximum(sweat, drop)
            sweat_tail = np.where(best, np.where(tail > bulb, tail, 0.0), sweat_tail)
            glint_dist = np.hypot(dx + 0.02, dy + 0.016)
            sweat_glint = np.maximum(
                sweat_glint, np.where(region, np.exp(-((glint_dist / 0.024) ** 2)) * life * overheat, 0.0),
            )

    hoot_arcs = np.zeros_like(x)
    talk_blend = min(max(float(speech_level), 0.0), 1.0)
    if talk_blend > 0.02 and level > 0.05:
        arc_region = (abs_x > 0.82) & (abs_x < 1.38) & (np.abs(y - 0.04) < 0.56)
        wave_dist = np.hypot(abs_x - 0.74, (y - 0.04) * 1.2)
        angle_mask = _smoothstep(0.56, 0.16, np.abs(y - 0.04))
        frequency = 15.0 + (24.0 - 15.0) * (excited * 0.5 + overheat * 0.5)
        traveling = np.maximum(0.0, np.sin(wave_dist * frequency - cadence * 1.6)) ** 3.2
        envelope = np.exp(-(((wave_dist - 0.32) / 0.24) ** 2))
        hoot_arcs = np.where(
            arc_region, traveling * envelope * angle_mask * level * talk_blend * 0.94, 0.0,
        )

    energy = (
        nebula_dust
        + head_mask * (0.14 + 0.07 * np.maximum(f_noise + 0.3, 0.0))
        + head_outline * 0.68
        + body_feathers + body_outline
        + chest_scallops * (1.0 + affection * 0.35)
        + ear_tufts
        + disc_interior
        + disc_rim * (0.94 + affection * 0.2)
        + brow_crest * 0.85
        + iris_glow * 1.2
        + eye_rim * 0.88
        + sleep_line * 1.05
        + happy_line * 1.18
        + beak_glow * 1.15
        + beak_mouth * 0.85
        + cheek_glow
        + constellation + sparkles + crown + hearts
        + tears * 1.2 + tear_glint * 0.85
        + heat + sweat * 1.22 + sweat_glint * 0.88
        + hoot_arcs + catchlight
    )
    shimmer = (
        1.0 + np.sin(now * (3.2 + params.sparkle_rate * 5.8) + cell_seed * math.tau)
        * params.sparkle_rate * 0.12
    )
    energy = np.maximum(0.0, (energy - pupil_void * 0.95) * params.luminance * shimmer)

    color = _as_field(plume_deep, shape)
    color = _blend(
        color, plume_blue,
        _clamp(head_outline + body_outline + chest_scallops * 1.8 + 0.25, 0.0, 1.0),
    )
    dust_colour = _blend(
        _blend(plume_deep, plume_blue, 0.5),
        _blend(deep_gold, accent_gold, 0.55),
        dust_gold_mix,
    )
    color = _blend(
        color,
        dust_colour,
        np.where(
            nebula_dust > 0.04,
            _clamp(nebula_dust * 2.1 * (1.0 - head_mask * 0.65), 0.0, 0.82),
            0.0,
        ),
    )
    disc_colour = _blend(accent_gold, _PLUME_CYAN, sleep * 0.35 + wonder * 0.28)
    color = _blend(
        color,
        disc_colour,
        np.where(
            (disc_rim > 0.12) | (brow_crest > 0.14),
            _clamp(disc_rim * 0.92 + brow_crest * 0.85, 0.0, 0.92),
            0.0,
        ),
    )
    tuft_colour = _blend(
        plume_blue, accent_gold, _clamp(tuft_tip * 1.3 + excited * 0.25 + wonder * 0.35, 0.0, 1.0),
    )
    color = _blend(
        color, tuft_colour,
        np.where(ear_tufts > 0.12, _clamp(ear_tufts * 0.95, 0.0, 0.96), 0.0),
    )
    scallop_colour = _blend(
        _PLUME_CYAN, accent_gold, 0.32 + affection * 0.45 + 0.25 * np.sin(x * 5.0 + y * 4.0),
    )
    color = _blend(
        color, scallop_colour,
        np.where(chest_scallops > 0.12, _clamp(chest_scallops * 1.4, 0.0, 0.82), 0.0),
    )
    cheek_colour = _blend(
        _blend(deep_gold, accent_gold, 0.72), _ROSY_CHEEK, affection * 0.75,
    )
    color = _blend(
        color, cheek_colour,
        np.where(cheek_glow > 0.08, _clamp(cheek_glow * 1.6, 0.0, 0.9), 0.0),
    )
    eye_colour = _blend(
        _blend(accent_gold, _PLUME_CYAN, excited * 0.32 + wonder * 0.4 + sleep * 0.55),
        _STAR_WHITE, np.where(happy_line > 0.15, 0.32, 0.16),
    )
    color = _blend(
        color,
        eye_colour,
        np.where(
            (iris_glow > 0.12) | (sleep_line > 0.15) | (happy_line > 0.15),
            _clamp(iris_glow + sleep_line + happy_line, 0.0, 0.96),
            0.0,
        ),
    )
    beak_colour = _blend(_GOLD_BRIGHT, _STAR_WHITE, beak_tip * 0.45)
    color = _blend(
        color, beak_colour,
        np.where(beak_glow > 0.12, _clamp(beak_glow, 0.0, 0.98), 0.0),
    )
    vocal_colour = _blend(
        _HOT_CORAL, _PLUME_CYAN, level * 0.65 * (1.0 - overheat * 0.6) + wonder * 0.5,
    )
    color = _blend(
        color, vocal_colour,
        np.where(beak_mouth > 0.12, _clamp(beak_mouth, 0.0, 0.94), 0.0),
    )
    star_tint = np.where((crown > sparkles)[..., None], _PLUME_CYAN, _GOLD_BRIGHT)
    stars = constellation + sparkles + crown
    color = _blend(
        color, _blend(star_tint, _STAR_WHITE, 0.58),
        np.where(
            (constellation > 0.12) | (sparkles > 0.12) | (crown > 0.12),
            _clamp(stars, 0.0, 0.98), 0.0,
        ),
    )
    color = _blend(
        color, _HEART_PINK,
        np.where(hearts > 0.14, _clamp(hearts * 1.1, 0.0, 0.98), 0.0),
    )
    tear_colour = _blend(_TEAR_BLUE, _STAR_WHITE, _clamp(tear_glint * 1.15, 0.0, 0.9))
    color = _blend(
        color, tear_colour,
        np.where(tears > 0.12, _clamp(tears * 1.25, 0.0, 0.98), 0.0),
    )
    arc_colour = _blend(_PLUME_CYAN, accent_gold, 0.45 + overheat * 0.4)
    color = _blend(
        color, arc_colour,
        np.where(hoot_arcs > 0.12, _clamp(hoot_arcs * 1.2, 0.0, 0.92), 0.0),
    )
    color = _blend(
        color, _blend(_GOLD_BRIGHT, _HOT_CORAL, 0.55),
        np.where(heat > 0.12, _clamp(heat * 1.1, 0.0, 0.95), 0.0),
    )
    drop_colour = _blend(_SWEAT_CYAN, _STAR_WHITE, _clamp(sweat_glint * 1.1, 0.0, 0.88))
    color = _blend(
        color, drop_colour,
        np.where(sweat > 0.12, _clamp(sweat * 1.3, 0.0, 0.98), 0.0),
    )
    color = _blend(
        color, _STAR_WHITE,
        np.where(catchlight > 0.28, _clamp(catchlight, 0.0, 1.0), 0.0),
    )

    star_visibility = _smoothstep(0.22, 0.08, energy)
    visible_star = star * star_visibility
    final_energy = np.maximum(energy, visible_star * 0.72)
    star_tint_mask = (visible_star > energy) & (energy < 0.16)
    color = _blend(
        color,
        np.where(star_warm[..., None], _WARM_STAR, star_colour),
        np.where(star_tint_mask, _smoothstep(0.16, 0.08, energy), 0.0),
    )

    ramp = PHASE_META[dominant].glyph_ramp
    glyph_table = np.array(list(ramp), dtype="<U1")
    tone = 1.0 - np.exp(-np.maximum(0.0, final_energy - 0.075) * 1.65)
    normalized = _clamp(tone + (cell_seed - 0.5) * 0.045, 0.02, 0.999)
    glyph_index = _clamp(
        np.floor(normalized * len(ramp)), 1, len(ramp) - 1,
    ).astype(int)
    glyphs = glyph_table[glyph_index]

    star_glyph = np.where(
        visible_star > 0.68, "+", np.where(visible_star > 0.46, "·", "."),
    )
    glyphs = np.where(
        (chest_scallops > 0.38) & (body_feathers > 0.12), "^", glyphs,
    )
    glyphs = np.where(heat > 0.42, "~", glyphs)
    glyphs = np.where(hoot_arcs > 0.45, np.where(x < 0.0, "(", ")"), glyphs)
    glyphs = np.where(
        (sparkles > 0.55) | (constellation > 0.65) | (crown > 0.52), "+", glyphs,
    )
    glyphs = np.where(beak_mouth > 0.52, np.where(syllable > 0.55, "O", "o"), glyphs)
    glyphs = np.where((beak_tip > 0.58) & (beak_open < 0.03), "V", glyphs)
    glyphs = np.where(catchlight > 0.38, "*", glyphs)
    glyphs = np.where(
        catchlight > 0.72,
        np.where((excited > 0.4) | (wonder > 0.4), "+", "@"),
        glyphs,
    )
    glyphs = np.where(hearts > 0.58, np.where(hearts > 0.86, "*", "+"), glyphs)
    glyphs = np.where(
        happy_line > 0.62,
        np.where(
            np.abs(eye_norm) < 0.32, "^", np.where(eye_norm < 0.0, "/", "\\"),
        ),
        glyphs,
    )
    glyphs = np.where(
        (sweat > 0.52) | (tears > 0.55),
        np.where(tears > sweat, "o", "0"),
        glyphs,
    )
    glyphs = np.where(sweat_tail > 0.42, "|", glyphs)
    glyphs = np.where(
        (sweat_glint > 0.55) | (tear_glint > 0.52), "*", glyphs,
    )
    glyphs = np.where(
        (visible_star > energy) & (energy < 0.12), star_glyph, glyphs,
    )

    empty = final_energy < 0.085
    glyphs = np.where(empty, " ", glyphs)
    colors = np.floor(np.clip(color, 0.0, 255.0) + 0.5).astype(np.uint8)
    bg = np.array((params.palette.bg.r, params.palette.bg.g, params.palette.bg.b))
    colors = np.where(empty[..., None], np.clip(np.floor(bg + 0.5), 0, 255), colors).astype(np.uint8)
    return glyphs.astype("<U1"), colors
