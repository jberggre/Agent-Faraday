"""The FARADAY block-letter wordmark for the console top bar.

Replaces the bare-mode inline wordmark (commit 0aa5706) with a reusable
widget that renders each line in its own colour, bold.
"""

from __future__ import annotations

from rich.text import Text
from textual.widgets import Static

from .. import theme

# The original block-letter FARADAY from commit 0aa5706 (4 lines, 39 columns).
WORDMARK: tuple[str, ...] = (
    r" ___   _   ___    _   ___    _  __   __",
    r"| __| /_\ | _ \  /_\ |   \  /_\ \ \ / /",
    r"| _| / _ \|   / / _ \| |) |/ _ \ \ V / ",
    r"|_| /_/ \_\_|_\/_/ \_\___//_/ \_\ |_|  ",
)

# One colour per line: ice blue, electric blue, ember, hot orange.
WORDMARK_COLORS: tuple[str, ...] = (
    theme.ACCENT_LIGHT,
    "#3B9EFF",
    theme.EMBER,
    "#FF7A1A",
)

# Terminals narrower than this hide the wordmark entirely.
COMPACT_MIN_WIDTH = 73


class WordmarkWidget(Static):
    """Render the FARADAY block wordmark, one coloured line per row."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__("", **kwargs)

    def render(self) -> Text:
        return Text("\n").join(
            Text(line, style=f"bold {color}") for line, color in zip(WORDMARK, WORDMARK_COLORS)
        )
