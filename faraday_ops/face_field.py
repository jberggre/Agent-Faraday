"""FaceField -- a Field wrapper for Nebula/Sparky/Vesper art.

Wraps the three face engines (``face_nebula``, ``face_sparky``, ``face_vesper``)
and exposes the same array contract as ``HelixField`` so every backend (underlay,
image, cells) works without change:

- ``step(dt)`` -- advance time by dt seconds
- ``cells()`` -- return ``(glyphs ndarray '<U1' (rows, cols), colours uint8
  (rows, cols, 3))`` for the current frame
- ``set_mood(name)`` -- set the mood (maps to a phase via MOOD_PHASE_MAP)
- ``ripple()`` -- trigger a ripple effect
- ``set_persona(name)`` -- switch between nebula / sparky / vesper
- ``set_satellites(names: list[str])`` -- satellite names for overlay

The face renders as the **default** layer. The old Helix field stays selectable
through the eye's ``helix`` setting (see ``face_settings``), not via ``persona``.

Phase easing: when the phase changes, parameters are interpolated over ~1 s so
the face does not jump between states.
"""
from __future__ import annotations

import math
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np

from .face_phases import (
    NebulaPhase,
    PersonaId,
    PhaseParameters,
    MOOD_PHASE_MAP,
    PHASE_ORDER,
    PERSONA_ORDER,
    PHASE_PARAMS,
)
from .face_palettes import DEFAULT_PALETTE_ID, ColorPaletteId, resolve_avatar_theme
from .face_overlay import CommuneCache, SatelliteOverlay, CommuneOverlay

if TYPE_CHECKING:
    pass

# --------------------------------------------------------------------------- #
# Phase easing -- interpolate between two PhaseParameters over a duration
# --------------------------------------------------------------------------- #

_EASE_DURATION = 1.0  # seconds

# The only glyphs kitty, x11 and the atlas (macOS/Windows) can render.
ATLAS_GLYPHS = " .`',:;-~=+<>*/{}%#@"
_ATLAS_MAP = {
    "·": ".", "o": "+", "O": "%", "0": "#", "&": "%", "$": "%",
    "x": "*", "|": ";", "^": "~", "(": "{", ")": "}", "\\": "/",
    "U": "=", "V": "=", "◉": "@", "●": "@", "◎": "%", "○": "%",
    "▪": "*", "✦": "@", "✧": "*", "⊹": "*", "⋆": "@",
}


def _atlas_char(glyph: str) -> str:
    """Map one glyph into the pixel backends' 20-character atlas."""
    if glyph in ATLAS_GLYPHS:
        return glyph
    if glyph in _ATLAS_MAP:
        return _ATLAS_MAP[glyph]
    if unicodedata.category(glyph).startswith("Z"):
        return " "
    return "."


def _lerp(a: float, b: float, t: float) -> float:
    """Linearly interpolate a to b clamped to [0, 1]."""
    return a + (b - a) * max(0.0, min(1.0, t))


def _ease_params(from_p: PhaseParameters, to_p: PhaseParameters, t: float) -> PhaseParameters:
    """Interpolate two PhaseParameters; discrete palette switches at halfway."""
    if t <= 0.0:
        return _phase_params_copy(from_p)
    if t >= 1.0:
        return _phase_params_copy(to_p)
    f = _phase_params_to_dict(from_p)
    to = _phase_params_to_dict(to_p)
    return PhaseParameters(
        eyelid_openness=_lerp(f["eyelid_openness"], to["eyelid_openness"], t),
        brow_furrow=_lerp(f["brow_furrow"], to["brow_furrow"], t),
        pupil_radius=_lerp(f["pupil_radius"], to["pupil_radius"], t),
        swirl_speed=_lerp(f["swirl_speed"], to["swirl_speed"], t),
        swirl_twist=_lerp(f["swirl_twist"], to["swirl_twist"], t),
        turbulence=_lerp(f["turbulence"], to["turbulence"], t),
        breath_rate=_lerp(f["breath_rate"], to["breath_rate"], t),
        breath_amp=_lerp(f["breath_amp"], to["breath_amp"], t),
        ring_resonance=_lerp(f["ring_resonance"], to["ring_resonance"], t),
        flare_intensity=_lerp(f["flare_intensity"], to["flare_intensity"], t),
        sparkle_rate=_lerp(f["sparkle_rate"], to["sparkle_rate"], t),
        tremor=_lerp(f["tremor"], to["tremor"], t),
        luminance=_lerp(f["luminance"], to["luminance"], t),
        gaze_wander_amp=_lerp(f["gaze_wander_amp"], to["gaze_wander_amp"], t),
        gaze_wander_speed=_lerp(f["gaze_wander_speed"], to["gaze_wander_speed"], t),
        smile_curve=_lerp(f["smile_curve"], to["smile_curve"], t),
        mouth_openness=_lerp(f["mouth_openness"], to["mouth_openness"], t),
        cheek_glow=_lerp(f["cheek_glow"], to["cheek_glow"], t),
        idle_calm=_lerp(f["idle_calm"], to["idle_calm"], t),
        wonder_weight=_lerp(f["wonder_weight"], to["wonder_weight"], t),
        affection_weight=_lerp(f["affection_weight"], to["affection_weight"], t),
        melancholy_weight=_lerp(f["melancholy_weight"], to["melancholy_weight"], t),
        palette=to_p.palette if t >= 0.5 else from_p.palette,
    )


def _phase_params_to_dict(p: PhaseParameters) -> dict:
    """Convert a PhaseParameters dataclass to a flat dict of its scalar fields."""
    return {
        "eyelid_openness": p.eyelid_openness,
        "brow_furrow": p.brow_furrow,
        "pupil_radius": p.pupil_radius,
        "swirl_speed": p.swirl_speed,
        "swirl_twist": p.swirl_twist,
        "turbulence": p.turbulence,
        "breath_rate": p.breath_rate,
        "breath_amp": p.breath_amp,
        "ring_resonance": p.ring_resonance,
        "flare_intensity": p.flare_intensity,
        "sparkle_rate": p.sparkle_rate,
        "tremor": p.tremor,
        "luminance": p.luminance,
        "gaze_wander_amp": p.gaze_wander_amp,
        "gaze_wander_speed": p.gaze_wander_speed,
        "smile_curve": p.smile_curve,
        "mouth_openness": p.mouth_openness,
        "cheek_glow": p.cheek_glow,
        "idle_calm": p.idle_calm,
        "wonder_weight": p.wonder_weight,
        "affection_weight": p.affection_weight,
        "melancholy_weight": p.melancholy_weight,
    }


def _phase_params_copy(p: PhaseParameters) -> PhaseParameters:
    """Return a shallow copy of a PhaseParameters dataclass."""
    return PhaseParameters(
        eyelid_openness=p.eyelid_openness,
        brow_furrow=p.brow_furrow,
        pupil_radius=p.pupil_radius,
        swirl_speed=p.swirl_speed,
        swirl_twist=p.swirl_twist,
        turbulence=p.turbulence,
        breath_rate=p.breath_rate,
        breath_amp=p.breath_amp,
        ring_resonance=p.ring_resonance,
        flare_intensity=p.flare_intensity,
        sparkle_rate=p.sparkle_rate,
        tremor=p.tremor,
        luminance=p.luminance,
        gaze_wander_amp=p.gaze_wander_amp,
        gaze_wander_speed=p.gaze_wander_speed,
        smile_curve=p.smile_curve,
        mouth_openness=p.mouth_openness,
        cheek_glow=p.cheek_glow,
        idle_calm=p.idle_calm,
        wonder_weight=p.wonder_weight,
        affection_weight=p.affection_weight,
        melancholy_weight=p.melancholy_weight,
        palette=p.palette,
    )


# --------------------------------------------------------------------------- #
# Ripple
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Ripple:
    t: float
    strength: float = 1.0


# --------------------------------------------------------------------------- #
# FaceField
# --------------------------------------------------------------------------- #

class FaceField:
    """A field wrapper for the Nebula/Sparky/Vesper face renderer.

    Matches the HelixField API exactly:
      - ``cols``, ``rows`` -- dimensions
      - ``step(dt)`` -- advance time by dt seconds
      - ``cells()`` -> (glyphs ndarray '<U1' (rows, cols), colours uint8
        (rows, cols, 3))
      - ``set_mood(name)`` -- set the mood
      - ``ripple()`` -- trigger a ripple effect
      - ``set_persona(name)`` -- switch persona
      - ``set_satellites(names)`` -- satellite names for overlay
    """

    def __init__(
        self,
        cols: int,
        rows: int,
        *,
        persona: PersonaId = "nebula",
        palette_id: ColorPaletteId = DEFAULT_PALETTE_ID,
        state_dir: str | None = None,
        atlas_safe: bool = False,
        commune_counter: Callable[[], int] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        cols, rows = max(1, int(cols)), max(1, int(rows))
        self.cols, self.rows = cols, rows
        self.persona: PersonaId = persona
        self.palette_id = palette_id
        self.atlas_safe = atlas_safe

        # Phase tracking with easing
        self._phase: NebulaPhase = "idle"
        self._target_phase: NebulaPhase = "idle"
        self._from_params = _phase_params_copy(PHASE_PARAMS["idle"])
        self._target_params = _phase_params_copy(PHASE_PARAMS["idle"])
        self._ease_progress: float = 1.0  # 1.0 = fully at target
        self.mood: str = "idle"

        # Time
        self.t = 0.0

        # Ripple state
        self._ripples: list[Ripple] = []

        # Overlay state
        self._sat_names: list[str] = []
        self._sat_overlay = SatelliteOverlay()
        self._commune_cache = CommuneCache(
            state_dir=state_dir, clock=clock, count_fn=commune_counter
        )
        self._commune_overlay = CommuneOverlay()
        self._helix_field: Any | None = None

    @property
    def phase(self) -> NebulaPhase:
        return self._phase

    @property
    def params(self) -> PhaseParameters:
        """The current interpolated phase parameters."""
        return _ease_params(self._from_params, self._target_params, self._ease_progress)

    def _set_phase(self, phase: NebulaPhase) -> None:
        """Set the target phase; easing starts from the current blend."""
        if phase == self._target_phase:
            return
        self._from_params = self.params
        self._target_params = _phase_params_copy(PHASE_PARAMS[phase])
        self._phase = phase
        self._target_phase = phase
        self._ease_progress = 0.0

    def set_mood(self, name: str) -> None:
        """Set the mood; maps to a phase via MOOD_PHASE_MAP."""
        self.mood = name
        if self._helix_field is not None and name in MOOD_PHASE_MAP:
            self._helix_field.set_mood(name)
        mapped = MOOD_PHASE_MAP.get(name, "idle")
        if mapped in PHASE_ORDER:
            self._set_phase(mapped)

    def set_persona(self, persona: PersonaId) -> None:
        """Set the active persona (nebula, sparky, vesper)."""
        if persona in PERSONA_ORDER:
            self.persona = persona

    def set_satellites(self, names: list[str]) -> None:
        """Set satellite names for overlay rendering."""
        self._sat_names = list(names)

    def ripple(self) -> None:
        """Trigger a ripple effect."""
        self._ripples.append(Ripple(t=self.t))
        if len(self._ripples) > 4:
            self._ripples = self._ripples[-4:]

    def step(self, dt: float) -> None:
        """Advance time by dt seconds."""
        self.t += dt

        # Advance phase easing
        if self._ease_progress < 1.0:
            self._ease_progress = min(1.0, self._ease_progress + dt / _EASE_DURATION)

        # Update satellites (cached names)
        self._sat_overlay.set_satellites(self._sat_names)
        self._sat_overlay.step(self.t, self._phase)
        if self.persona == "helix" and self._helix_field is not None:
            self._helix_field.step(dt)

        # Check communing (cached per second)
        is_active, _count = self._commune_cache.get()
        self._commune_overlay.set_active(is_active)

        # Update ripples
        self._ripples = [r for r in self._ripples if self.t - r.t < 3.0]

    def cells(self) -> tuple[np.ndarray, np.ndarray]:
        """Return (glyphs ndarray '<U1' (rows, cols), colours uint8 (rows, cols, 3))."""
        # Dispatch to the correct engine by persona
        if self.persona == "helix":
            return self._render_helix()

        glyphs, colours = self._render_face()

        # Apply ripple effects
        if self._ripples:
            glyphs, colours = self._apply_ripples(glyphs, colours)

        # Apply satellite overlay
        glyphs, colours = self._sat_overlay.render_overlay(
            glyphs, colours, self.t, self._phase
        )

        # Apply communing overlay
        glyphs, colours = self._commune_overlay.render_overlay(
            glyphs, colours, self.t
        )

        if self.atlas_safe:
            tokens, inverse = np.unique(glyphs, return_inverse=True)
            mapped = np.fromiter(
                (_atlas_char(token) for token in tokens),
                dtype="<U1",
                count=len(tokens),
            )
            glyphs = mapped[inverse].reshape(glyphs.shape)

        return glyphs, colours

    def _render_face(self) -> tuple[np.ndarray, np.ndarray]:
        """Render the face using the appropriate engine."""
        eased = self.params
        theme = resolve_avatar_theme(self.palette_id)

        if self.persona == "nebula":
            from .face_nebula import render as nebula_render
            return nebula_render(
                eased, cols=self.cols, rows=self.rows, t=self.t,
                theme=theme,
            )
        elif self.persona == "sparky":
            from .face_sparky import render as sparky_render
            return sparky_render(
                eased, cols=self.cols, rows=self.rows, t=self.t,
                theme=theme,
            )
        elif self.persona == "vesper":
            from .face_vesper import render as vesper_render
            return vesper_render(
                eased, cols=self.cols, rows=self.rows, t=self.t,
                theme=theme,
            )
        else:
            # Unknown persona falls back to nebula
            from .face_nebula import render as nebula_render
            return nebula_render(
                eased, cols=self.cols, rows=self.rows, t=self.t,
                theme=theme,
            )

    def _render_helix(self) -> tuple[np.ndarray, np.ndarray]:
        """Legacy Helix rendering path, kept for callers constructing persona='helix'."""
        if self._helix_field is None:
            from ui.cli_hud.helix import HelixField
            self._helix_field = HelixField(self.cols, self.rows)
            self._helix_field.set_mood(self.mood)
        return self._helix_field.cells()

    def _apply_ripples(
        self, glyphs: np.ndarray, colours: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray]:
        """Apply ripple effects to the glyph/color output."""
        if not self._ripples:
            return glyphs, colours

        rows, cols = glyphs.shape
        centre_row, centre_col = rows // 2, cols // 2
        max_radius = min(rows, cols) * 0.4

        new_colours = colours.copy()

        for ripple in self._ripples:
            age = self.t - ripple.t
            radius = age * max_radius / 3.0
            strength = ripple.strength * math.exp(-age * 1.5)

            if strength < 0.01:
                continue

            ring_width = max_radius * 0.15
            for row in range(rows):
                dy = row - centre_row
                for col in range(cols):
                    dx = col - centre_col
                    dist = math.sqrt(dx * dx + dy * dy)
                    if abs(dist - radius) < ring_width:
                        new_colours[row, col, 0] = min(255, int(new_colours[row, col, 0] * (1 + strength * 0.5)))
                        new_colours[row, col, 1] = min(255, int(new_colours[row, col, 1] * (1 + strength * 0.5)))
                        new_colours[row, col, 2] = min(255, int(new_colours[row, col, 2] * (1 + strength * 0.5)))

        return glyphs, new_colours
