"""Satellite computation for the Nebula face renderer.

Satellites represent open Git worktrees in the workspace. Each satellite orbits
the avatar with a 3D position (x, y, z) where z encodes depth behind/in front
of the avatar plane. Trail points form a stardust tail.

MAX_SATELLITES = 5 — more than that is too noisy at character-cell resolution.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal

SatelliteKind = Literal["moon", "ringed", "probe"]
MAX_SATELLITES = 5


@dataclass
class SatelliteState:
    id: int
    kind: SatelliteKind
    x: float
    y: float
    z: float  # -1 behind .. +1 in front
    vx: float
    vy: float
    radius: float
    angle: float
    base_color: tuple[float, float, float]
    highlight_color: tuple[float, float, float]
    trail: list[tuple[float, float, float]] = field(default_factory=list)
    focus_glow: float = 0.0


@dataclass
class SatelliteInteraction:
    focused_index: int
    focus_strength: float
    target_gaze_x: float
    target_gaze_y: float
    moon_x: float
    moon_y: float
    moon_z: float
    interaction_phase: float
    kind: Literal["glance", "scan", "play", "cool", "dream"]


def compute_satellites(
    time: float,
    count: int,
    phase: str,
) -> list[SatelliteState]:
    """Compute satellite positions for the given time and count.

    `count` is clamped to MAX_SATELLITES. Returns empty list when count is 0.
    Each satellite orbits at a different radius and speed; z encodes depth.
    """
    if count <= 0:
        return []
    n = min(count, MAX_SATELLITES)
    sats: list[SatelliteState] = []
    base_colors = [
        (140, 200, 255),   # moon: soft blue
        (255, 180, 60),    # ringed: warm gold
        (180, 120, 255),   # probe: purple
    ]
    highlight_colors = [
        (200, 230, 255),
        (255, 220, 120),
        (220, 180, 255),
    ]
    for i in range(n):
        kind: SatelliteKind = ["moon", "ringed", "probe"][i % 3]
        radius = 0.6 + i * 0.15
        speed = 0.3 + i * 0.08
        angle = time * speed + i * (2 * math.pi / n)
        x = math.cos(angle) * radius
        y = math.sin(angle) * radius * 0.6  # elliptical orbit
        z = math.sin(angle * 1.3 + i) * 0.5  # depth oscillation
        vx = -math.sin(angle) * speed * radius
        vy = math.cos(angle) * speed * radius * 0.6
        trail: list[tuple[float, float, float]] = []
        for t in range(5):
            ta = angle - (t + 1) * 0.15
            tx = math.cos(ta) * radius
            ty = math.sin(ta) * radius * 0.6
            tz = math.sin(ta * 1.3 + i) * 0.5
            trail.append((tx, ty, tz))
        sats.append(SatelliteState(
            id=i, kind=kind, x=x, y=y, z=z,
            vx=vx, vy=vy, radius=radius, angle=angle,
            base_color=base_colors[i % 3],
            highlight_color=highlight_colors[i % 3],
            trail=trail,
        ))
    return sats


def compute_satellite_interaction(
    time: float,
    satellites: list[SatelliteState],
    phase: str,
) -> SatelliteInteraction | None:
    """Compute satellite interaction if there's an active focus window.

    Returns None when no satellites are present or the phase doesn't warrant
    interaction (e.g., sleeping).
    """
    if not satellites:
        return None
    if phase in ("sleeping",):
        return None
    # Periodic focus: every ~4 seconds, pick a satellite to interact with
    cycle = time % 8.0
    if cycle < 1.5:
        idx = int(time * 0.7) % len(satellites)
        sat = satellites[idx]
        strength = min(1.0, cycle / 1.5)
        kinds: list[Literal["glance", "scan", "play", "cool", "dream"]] = [
            "glance", "scan", "play", "cool", "dream"
        ]
        kind = kinds[int(time * 0.3) % len(kinds)]
        return SatelliteInteraction(
            focused_index=idx,
            focus_strength=strength,
            target_gaze_x=sat.x * strength,
            target_gaze_y=sat.y * strength,
            moon_x=sat.x,
            moon_y=sat.y,
            moon_z=sat.z,
            interaction_phase=cycle / 1.5,
            kind=kind,
        )
    return None
