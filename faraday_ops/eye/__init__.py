"""`faraday eye`: Faraday's living Nebula, drawn behind or beside the console.

`choose.py` picks how to draw it on this machine, `run.py` is the process loop
(listener -> mood board -> renderer -> backend) and `cells.py` is the
in-terminal fallback. Every backend implements `Backend`.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    import numpy as np

BACKENDS = ("underlay", "image", "cells")


class Backend(Protocol):
    """Where a frame goes. `glyphs` is rows x cols of `<U1`, `colours` is
    rows x cols x 3 uint8; the backend decides how to show them."""

    def start(self, cols_hint: int, rows_hint: int) -> bool:
        """Claim the output. False (never an exception) when that is impossible."""
        ...

    def draw(self, glyphs: "np.ndarray", colours: "np.ndarray") -> None: ...

    def visible(self) -> bool:
        """False while there is nothing to draw on (minimised, off screen)."""
        ...

    def size(self) -> tuple[int, int]:
        """(cols, rows) of the glyph grid this backend shows right now."""
        ...

    def close(self) -> None: ...

# A backend may also define `alive() -> bool`: False once what it draws on is gone
# for good (the terminal window was closed). The loop then ends.
