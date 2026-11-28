"""Tests for faraday_ops.face_palettes — palette definitions and resolution."""
from __future__ import annotations

from faraday_ops.face_palettes import (
    PALETTE_ORDER,
    DEFAULT_PALETTE_ID,
    PALETTES,
    resolve_avatar_theme,
)


class TestPaletteOrder:
    def test_four_presets(self):
        assert len(PALETTE_ORDER) == 4

    def test_expected_ids(self):
        assert set(PALETTE_ORDER) == {"classic", "supernova", "deep-space", "aurora"}

    def test_default_is_classic(self):
        assert DEFAULT_PALETTE_ID == "classic"


class TestPalettes:
    def test_all_presets_present(self):
        assert set(PALETTES.keys()) == set(PALETTE_ORDER)

    def test_each_preset_has_required_fields(self):
        for pid in PALETTE_ORDER:
            preset = PALETTES[pid]
            assert hasattr(preset, "id")
            assert hasattr(preset, "label")
            assert hasattr(preset, "description")
            assert hasattr(preset, "colors")
            assert hasattr(preset, "avatar_theme")

    def test_classic_colors_match_helix(self):
        """Classic palette primary_deep should match Helix Nebula's deep blue."""
        classic = PALETTES["classic"]
        assert classic.avatar_theme.primary_deep.r == 28
        assert classic.avatar_theme.primary_deep.g == 88
        assert classic.avatar_theme.primary_deep.b == 210


class TestResolveAvatarTheme:
    def test_resolve_known_palette(self):
        theme = resolve_avatar_theme("classic")
        assert theme.core_glow.r > 250

    def test_resolve_unknown_returns_classic(self):
        """Unknown palette falls back to classic."""
        theme = resolve_avatar_theme("nonexistent")
        assert theme == PALETTES["classic"].avatar_theme

    def test_resolve_all_presets(self):
        for pid in PALETTE_ORDER:
            theme = resolve_avatar_theme(pid)
            assert theme is not None
            assert hasattr(theme, "core_glow")
