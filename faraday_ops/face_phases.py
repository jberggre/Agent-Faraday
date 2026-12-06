"""Phase definitions for the Nebula/Sparky/Vesper face renderer.

Ported from `.nebula-src/src/nebula/phases.ts`. Each phase carries 20 scalar
parameters that control eyelid, pupil, swirl, turbulence, breathing, ring
resonance, flare, sparkle, tremor, luminance, gaze wander, smile curve, mouth
openness, cheek glow, idle calm, and per-phase weights (wonder/affection/melancholy).

The palette is embedded in each phase's ``PhaseParameters``.

Mood → Phase mapping: the existing Helix moods map to the closest prototype
phase so the face renderer can produce a coherent look for every mood Faraday
reports.

Pure data module — no imports beyond stdlib.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

# --------------------------------------------------------------------------- #
# Types
# --------------------------------------------------------------------------- #

NebulaPhase = Literal[
    "idle",
    "thinking",
    "wonder",
    "affection",
    "excited",
    "melancholy",
    "overheating",
    "sleeping",
]

PersonaId = Literal["nebula", "sparky", "vesper"]

PHASE_ORDER: list[NebulaPhase] = [
    "idle",
    "thinking",
    "wonder",
    "affection",
    "excited",
    "melancholy",
    "overheating",
    "sleeping",
]

PERSONA_ORDER: list[PersonaId] = ["nebula", "sparky", "vesper"]

# --------------------------------------------------------------------------- #
# PhaseMeta — labels, glyph ramps, accent colours
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class PhaseMeta:
    id: NebulaPhase
    label: str
    subtitle: str
    sparky_subtitle: str
    vesper_subtitle: str
    glyph_ramp: str
    accent_hex: str


PHASE_META: dict[NebulaPhase, PhaseMeta] = {
    "idle": PhaseMeta(
        id="idle", label="Idle", subtitle="Quiet waking stillness",
        sparky_subtitle="Awake and at ease", vesper_subtitle="Quiet starlight perch",
        glyph_ramp=" .·:;-=+*#O@", accent_hex="#F59E0B",
    ),
    "thinking": PhaseMeta(
        id="thinking", label="Thinking", subtitle="Contemplative orbital resonance",
        sparky_subtitle="Curious electric pondering", vesper_subtitle="Wise nocturnal pondering",
        glyph_ramp=" .·:;~-=+*#%@", accent_hex="#38BDF8",
    ),
    "wonder": PhaseMeta(
        id="wonder", label="Wonder", subtitle="Wide-eyed cosmic awe",
        sparky_subtitle="Starstruck & full of awe", vesper_subtitle="Gazing upon distant constellations",
        glyph_ramp=" .·:+*oO#@", accent_hex="#67E8F9",
    ),
    "affection": PhaseMeta(
        id="affection", label="Affection", subtitle="Warm luminous devotion",
        sparky_subtitle="Glowing with heartfelt warmth", vesper_subtitle="Cozy feathered tenderness",
        glyph_ramp=" .·:~=+*oO@", accent_hex="#FB7185",
    ),
    "excited": PhaseMeta(
        id="excited", label="Excited", subtitle="Radiant starburst cascade",
        sparky_subtitle="High-voltage joyful spark", vesper_subtitle="Starlit ruffled delight",
        glyph_ramp=" .·:+*x%&$#@", accent_hex="#2DD4BF",
    ),
    "melancholy": PhaseMeta(
        id="melancholy", label="Melancholy", subtitle="Wistful stardust longing",
        sparky_subtitle="Tender & softly homesick", vesper_subtitle="Quiet rain beneath pale moons",
        glyph_ramp=" .,:;-~=+oO@", accent_hex="#818CF8",
    ),
    "overheating": PhaseMeta(
        id="overheating", label="Overheating", subtitle="Running hot & radiating steam",
        sparky_subtitle="Flustered & sweating in the heat", vesper_subtitle="Ruffled & panting in the heat",
        glyph_ramp=" .·:~=-+*oO#@", accent_hex="#F97316",
    ),
    "sleeping": PhaseMeta(
        id="sleeping", label="Sleeping", subtitle="Quiet cosmic slumber",
        sparky_subtitle="Low-power standby dream", vesper_subtitle="Tucked in feathered slumber",
        glyph_ramp=" .,-·:~=*+oO@", accent_hex="#A78BFA",
    ),
}

# --------------------------------------------------------------------------- #
# PhaseParameters — the 20 scalar knobs + palette
# --------------------------------------------------------------------------- #

@dataclass
class RGB:
    r: float = 0.0
    g: float = 0.0
    b: float = 0.0


@dataclass
class PhasePalette:
    bg: RGB = field(default_factory=RGB)
    outer_nebula: RGB = field(default_factory=RGB)
    mid_swirl: RGB = field(default_factory=RGB)
    iris: RGB = field(default_factory=RGB)
    core: RGB = field(default_factory=RGB)
    catchlight: RGB = field(default_factory=RGB)
    lid_tint: RGB = field(default_factory=RGB)


@dataclass
class PhaseParameters:
    eyelid_openness: float = 0.0
    brow_furrow: float = 0.0
    pupil_radius: float = 0.0
    swirl_speed: float = 0.0
    swirl_twist: float = 0.0
    turbulence: float = 0.0
    breath_rate: float = 0.0
    breath_amp: float = 0.0
    ring_resonance: float = 0.0
    flare_intensity: float = 0.0
    sparkle_rate: float = 0.0
    tremor: float = 0.0
    luminance: float = 0.0
    gaze_wander_amp: float = 0.0
    gaze_wander_speed: float = 0.0
    smile_curve: float = 0.0
    mouth_openness: float = 0.0
    cheek_glow: float = 0.0
    idle_calm: float = 0.0
    wonder_weight: float = 0.0
    affection_weight: float = 0.0
    melancholy_weight: float = 0.0
    palette: PhasePalette = field(default_factory=PhasePalette)


# --------------------------------------------------------------------------- #
# PHASE_PARAMS — the eight phase definitions (ported from phases.ts)
# --------------------------------------------------------------------------- #

PHASE_PARAMS: dict[NebulaPhase, PhaseParameters] = {
    "idle": PhaseParameters(
        eyelid_openness=0.84, brow_furrow=0.0, pupil_radius=0.17,
        swirl_speed=0.065, swirl_twist=0.18, turbulence=0.16,
        breath_rate=0.6, breath_amp=0.016, ring_resonance=0.0,
        flare_intensity=0.04, sparkle_rate=0.16, tremor=0.0,
        luminance=0.98, gaze_wander_amp=0.038, gaze_wander_speed=0.26,
        smile_curve=0.12, mouth_openness=0.03, cheek_glow=0.12,
        idle_calm=1.0, wonder_weight=0.0, affection_weight=0.0, melancholy_weight=0.0,
        palette=PhasePalette(
            bg=RGB(4, 6, 14), outer_nebula=RGB(28, 88, 210),
            mid_swirl=RGB(248, 138, 42), iris=RGB(64, 184, 252),
            core=RGB(255, 242, 214), catchlight=RGB(255, 252, 245),
            lid_tint=RGB(22, 52, 118),
        ),
    ),
    "thinking": PhaseParameters(
        eyelid_openness=0.66, brow_furrow=0.1, pupil_radius=0.155,
        swirl_speed=0.4, swirl_twist=1.75, turbulence=0.24,
        breath_rate=0.88, breath_amp=0.025, ring_resonance=1.0,
        flare_intensity=0.22, sparkle_rate=0.34, tremor=0.0,
        luminance=0.98, gaze_wander_amp=0.13, gaze_wander_speed=0.58,
        smile_curve=-0.06, mouth_openness=0.04, cheek_glow=0.22,
        idle_calm=0.0, wonder_weight=0.0, affection_weight=0.0, melancholy_weight=0.0,
        palette=PhasePalette(
            bg=RGB(5, 7, 15), outer_nebula=RGB(36, 108, 228),
            mid_swirl=RGB(246, 132, 38), iris=RGB(82, 204, 255),
            core=RGB(255, 196, 96), catchlight=RGB(255, 250, 240),
            lid_tint=RGB(30, 60, 124),
        ),
    ),
    "wonder": PhaseParameters(
        eyelid_openness=1.0, brow_furrow=-0.22, pupil_radius=0.25,
        swirl_speed=0.24, swirl_twist=1.15, turbulence=0.26,
        breath_rate=0.72, breath_amp=0.032, ring_resonance=0.32,
        flare_intensity=0.38, sparkle_rate=0.88, tremor=0.0,
        luminance=1.1, gaze_wander_amp=0.12, gaze_wander_speed=0.42,
        smile_curve=0.24, mouth_openness=0.44, cheek_glow=0.38,
        idle_calm=0.0, wonder_weight=1.0, affection_weight=0.0, melancholy_weight=0.0,
        palette=PhasePalette(
            bg=RGB(4, 7, 16), outer_nebula=RGB(42, 104, 234),
            mid_swirl=RGB(102, 224, 244), iris=RGB(152, 242, 255),
            core=RGB(255, 246, 214), catchlight=RGB(255, 255, 255),
            lid_tint=RGB(34, 72, 148),
        ),
    ),
    "affection": PhaseParameters(
        eyelid_openness=0.72, brow_furrow=-0.14, pupil_radius=0.22,
        swirl_speed=0.22, swirl_twist=0.82, turbulence=0.2,
        breath_rate=0.92, breath_amp=0.036, ring_resonance=0.18,
        flare_intensity=0.28, sparkle_rate=0.62, tremor=0.0,
        luminance=1.06, gaze_wander_amp=0.06, gaze_wander_speed=0.38,
        smile_curve=0.84, mouth_openness=0.16, cheek_glow=1.0,
        idle_calm=0.0, wonder_weight=0.0, affection_weight=1.0, melancholy_weight=0.0,
        palette=PhasePalette(
            bg=RGB(8, 5, 13), outer_nebula=RGB(146, 68, 176),
            mid_swirl=RGB(252, 132, 148), iris=RGB(255, 196, 132),
            core=RGB(255, 244, 228), catchlight=RGB(255, 252, 248),
            lid_tint=RGB(92, 42, 108),
        ),
    ),
    "excited": PhaseParameters(
        eyelid_openness=1.0, brow_furrow=-0.26, pupil_radius=0.255,
        swirl_speed=1.08, swirl_twist=2.35, turbulence=0.52,
        breath_rate=2.45, breath_amp=0.048, ring_resonance=0.25,
        flare_intensity=1.0, sparkle_rate=1.0, tremor=0.03,
        luminance=1.14, gaze_wander_amp=0.14, gaze_wander_speed=1.85,
        smile_curve=1.08, mouth_openness=0.68, cheek_glow=1.0,
        idle_calm=0.0, wonder_weight=0.0, affection_weight=0.0, melancholy_weight=0.0,
        palette=PhasePalette(
            bg=RGB(6, 7, 15), outer_nebula=RGB(240, 68, 112),
            mid_swirl=RGB(252, 178, 44), iris=RGB(42, 232, 210),
            core=RGB(255, 250, 218), catchlight=RGB(255, 255, 252),
            lid_tint=RGB(114, 40, 78),
        ),
    ),
    "melancholy": PhaseParameters(
        eyelid_openness=0.58, brow_furrow=0.04, pupil_radius=0.195,
        swirl_speed=0.1, swirl_twist=0.58, turbulence=0.15,
        breath_rate=0.52, breath_amp=0.03, ring_resonance=0.12,
        flare_intensity=0.08, sparkle_rate=0.28, tremor=0.0,
        luminance=0.86, gaze_wander_amp=0.045, gaze_wander_speed=0.24,
        smile_curve=-0.44, mouth_openness=0.06, cheek_glow=0.14,
        idle_calm=0.0, wonder_weight=0.0, affection_weight=0.0, melancholy_weight=1.0,
        palette=PhasePalette(
            bg=RGB(4, 6, 14), outer_nebula=RGB(44, 72, 162),
            mid_swirl=RGB(102, 138, 214), iris=RGB(154, 204, 248),
            core=RGB(226, 240, 255), catchlight=RGB(236, 246, 255),
            lid_tint=RGB(28, 46, 102),
        ),
    ),
    "overheating": PhaseParameters(
        eyelid_openness=0.76, brow_furrow=0.82, pupil_radius=0.175,
        swirl_speed=0.56, swirl_twist=1.45, turbulence=0.46,
        breath_rate=2.35, breath_amp=0.044, ring_resonance=0.24,
        flare_intensity=0.42, sparkle_rate=0.52, tremor=0.06,
        luminance=1.04, gaze_wander_amp=0.06, gaze_wander_speed=0.95,
        smile_curve=-0.42, mouth_openness=0.46, cheek_glow=0.92,
        idle_calm=0.0, wonder_weight=0.0, affection_weight=0.0, melancholy_weight=0.0,
        palette=PhasePalette(
            bg=RGB(10, 6, 12), outer_nebula=RGB(214, 78, 86),
            mid_swirl=RGB(255, 138, 48), iris=RGB(255, 204, 96),
            core=RGB(255, 248, 228), catchlight=RGB(255, 252, 242),
            lid_tint=RGB(108, 46, 64),
        ),
    ),
    "sleeping": PhaseParameters(
        eyelid_openness=0.15, brow_furrow=-0.02, pupil_radius=0.21,
        swirl_speed=0.12, swirl_twist=0.95, turbulence=0.11,
        breath_rate=0.48, breath_amp=0.055, ring_resonance=0.16,
        flare_intensity=0.06, sparkle_rate=0.12, tremor=0.0,
        luminance=0.72, gaze_wander_amp=0.025, gaze_wander_speed=0.22,
        smile_curve=0.32, mouth_openness=0.14, cheek_glow=0.22,
        idle_calm=0.0, wonder_weight=0.0, affection_weight=0.0, melancholy_weight=0.0,
        palette=PhasePalette(
            bg=RGB(4, 5, 11), outer_nebula=RGB(64, 48, 114),
            mid_swirl=RGB(106, 116, 192), iris=RGB(182, 172, 248),
            core=RGB(228, 235, 255), catchlight=RGB(218, 228, 252),
            lid_tint=RGB(36, 30, 68),
        ),
    ),
}

# --------------------------------------------------------------------------- #
# Mood → Phase mapping (one-way: Helix mood → prototype phase)
# --------------------------------------------------------------------------- #

MOOD_PHASE_MAP: dict[str, NebulaPhase] = {
    "idle": "idle",
    "listening": "wonder",
    "thinking": "thinking",
    "working": "thinking",
    "speaking": "affection",
    "pleased": "excited",
    "concerned": "melancholy",
    "alert": "overheating",
    "sleeping": "sleeping",
}

# Reverse: which Helix moods map to each phase (for validation)
PHASE_MOODS: dict[NebulaPhase, list[str]] = {p: [] for p in PHASE_ORDER}
for mood, phase in MOOD_PHASE_MAP.items():
    PHASE_MOODS[phase].append(mood)
