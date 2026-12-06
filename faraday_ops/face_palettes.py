"""Color palettes for the Nebula/Sparky/Vesper face renderer.

Ported from `.nebula-src/src/nebula/palettes.ts`. Defines four preset palettes
(classic, supernova, deep-space, aurora) plus a custom palette type. Each
palette has avatar theme colors (primary/secondary deep/bright/idle + core glow).

The Classic palette is the default and matches the original Helix Nebula's deep-
blue / fiery-orange look.

Pure data module — no imports beyond stdlib.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ColorPaletteId = Literal["classic", "supernova", "deep-space", "aurora", "custom"]


@dataclass(frozen=True)
class RGB:
    r: float
    g: float
    b: float


@dataclass(frozen=True)
class CustomPaletteHex:
    primary: str  # hex string, e.g. "#F59E0B"
    secondary: str
    core: str


@dataclass(frozen=True)
class AvatarThemeColors:
    primary_deep: RGB
    primary_bright: RGB
    primary_idle: RGB
    secondary_deep: RGB
    secondary_bright: RGB
    secondary_idle: RGB
    core_glow: RGB


@dataclass(frozen=True)
class ColorPalettePreset:
    id: ColorPaletteId
    label: str
    description: str
    colors: CustomPaletteHex
    avatar_theme: AvatarThemeColors


# --------------------------------------------------------------------------- #
# Palette definitions (ported from palettes.ts)
# --------------------------------------------------------------------------- #

PALETTE_ORDER: list[ColorPaletteId] = ["classic", "supernova", "deep-space", "aurora"]
DEFAULT_PALETTE_ID: ColorPaletteId = "classic"

CLASSIC_CUSTOM_HEX = CustomPaletteHex(
    primary="#F59E0B", secondary="#38BDF8", core="#FFFFFF",
)

PALETTES: dict[ColorPaletteId, ColorPalettePreset] = {
    "classic": ColorPalettePreset(
        id="classic", label="Classic",
        description="Deep blue & fiery orange — the original Helix Nebula look.",
        colors=CLASSIC_CUSTOM_HEX,
        avatar_theme=AvatarThemeColors(
            primary_deep=RGB(28, 88, 210), primary_bright=RGB(64, 184, 252),
            primary_idle=RGB(140, 190, 240), secondary_deep=RGB(248, 138, 42),
            secondary_bright=RGB(255, 200, 80), secondary_idle=RGB(255, 230, 160),
            core_glow=RGB(255, 242, 214),
        ),
    ),
    "supernova": ColorPalettePreset(
        id="supernova", label="Supernova",
        description="Warm reds & solar yellows — a blazing stellar explosion.",
        colors=CustomPaletteHex(primary="#EF4444", secondary="#FBBF24", core="#FEF3C7"),
        avatar_theme=AvatarThemeColors(
            primary_deep=RGB(239, 68, 68), primary_bright=RGB(251, 191, 36),
            primary_idle=RGB(254, 202, 202), secondary_deep=RGB(245, 158, 11),
            secondary_bright=RGB(253, 224, 71), secondary_idle=RGB(254, 243, 199),
            core_glow=RGB(254, 243, 199),
        ),
    ),
    "deep-space": ColorPalettePreset(
        id="deep-space", label="Deep Space",
        description="Cosmic purples & cyans — the void between stars.",
        colors=CustomPaletteHex(primary="#8B5CF6", secondary="#22D3EE", core="#E0E7FF"),
        avatar_theme=AvatarThemeColors(
            primary_deep=RGB(139, 92, 246), primary_bright=RGB(167, 139, 250),
            primary_idle=RGB(196, 181, 253), secondary_deep=RGB(34, 211, 238),
            secondary_bright=RGB(103, 232, 249), secondary_idle=RGB(186, 230, 253),
            core_glow=RGB(224, 231, 255),
        ),
    ),
    "aurora": ColorPalettePreset(
        id="aurora", label="Aurora",
        description="Northern lights — greens, teals, and magenta streaks.",
        colors=CustomPaletteHex(primary="#10B981", secondary="#EC4899", core="#D1FAE5"),
        avatar_theme=AvatarThemeColors(
            primary_deep=RGB(16, 185, 129), primary_bright=RGB(52, 211, 153),
            primary_idle=RGB(167, 243, 208), secondary_deep=RGB(236, 72, 153),
            secondary_bright=RGB(244, 114, 182), secondary_idle=RGB(251, 207, 232),
            core_glow=RGB(209, 250, 229),
        ),
    ),
}


def resolve_avatar_theme(palette_id: ColorPaletteId) -> AvatarThemeColors:
    """Return the avatar theme colors for a given palette."""
    preset = PALETTES.get(palette_id, PALETTES["classic"])
    return preset.avatar_theme
