"""Text colours for the standalone HUD, taken from Faraday's one palette.

`faraday_ops/palette.py` is the source. The HUD is a standard-library script
that must also run on its own (`python ui/cli_hud/nebula_hud.py`), so this
module puts the checkout on `sys.path` and adapts the tokens to the `(R, G, B)`
tuples the ANSI renderer paints with. No hex value is written here: a colour
that is not in the palette does not belong on a Faraday surface.

The HUD also paints an ink backing behind its text rows. The art can be the only
thing on screen and a terminal background is unknown, so the bar, caption and
key hint cannot rely on the void behind them being dark.
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from faraday_ops.palette import EMBER, INK, MUTED, TEXT, rgb

# The art is the bright thing; the words around it are the console's own tokens.
BACKING = rgb(INK)
TITLE_TEXT = rgb(MUTED)
CAPTION_TEXT = rgb(EMBER)
HINT_TEXT = rgb(MUTED)
BODY_TEXT = rgb(TEXT)
