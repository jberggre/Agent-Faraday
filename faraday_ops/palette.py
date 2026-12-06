"""Faraday's one palette.

Every surface that draws Faraday's words reads its colours from here: the
terminal console (`faraday_ops/tui/theme.py`), the standalone HUD
(`ui/cli_hud/`), and the web workbench (`web/workbench/workbench.css`, held to
these values by `tests/test_theme_contrast.py`).

The palette is tuned for text that is not always on its own background. With a
transparent terminal, an ambient HUD or a translucent web shell, the desktop or
page behind can be anything; every text colour here clears WCAG AA on the ink
with headroom, and every surface gives its words an ink backing rather than
relying on the void behind them being dark.
"""
from __future__ import annotations

# Deep navy body, slate structure, and one high-contrast accent.
INK = "#070B16"
PANEL = "#0B132B"
PANEL_RAISED = "#101B35"
BORDER = "#24405F"
MUTED = "#A9BDD8"
TEXT = "#F1F7FF"
BRIGHT = "#FFFFFF"
ACCENT = "#63E6FF"
ACCENT_LIGHT = "#B8F2FF"
ACCENT_SOFT = "#193A50"
WARNING = "#FFD08F"
DANGER = "#FF97A8"
SUCCESS = "#86F0C6"
VIOLET = "#C4B5FD"
# Faraday's warm voice: the nebula's own ember, used for captions and the brand
# line on the standalone HUD. Bright enough to be body text, not a highlight.
EMBER = "#FFB066"

# A green tone for branch/feature markers in the TUI emblem mask.
BRANCH = "#5A6577"

# The Faraday Eye colours.
EYE_BLUE = "#4FC3F7"
EYE_ORANGE = "#FF8A65"

# How much ink stays behind the text when a surface is see-through. Enough to
# read a paragraph over a lit wallpaper, little enough that the art shows.
SCRIM = "86%"


def rgb(colour: str) -> tuple[int, int, int]:
    """One palette token as the (R, G, B) tuple an ANSI renderer needs."""
    value = colour.lstrip("#")
    return (int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16))
