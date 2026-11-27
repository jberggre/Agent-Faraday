"""The in-terminal fallback: the eye as coloured characters.

It works on any truecolor terminal, over SSH and with no display, which is why
it is the backend every other one falls back to. The console's own art column
is this same fallback inside the console, so no process is spawned for it.
"""
from __future__ import annotations

import shutil
import sys
from typing import TYPE_CHECKING, TextIO

if TYPE_CHECKING:
    import numpy as np

ESC = "\x1b"
ENTER = f"{ESC}[?1049h{ESC}[?25l{ESC}[2J"  # alternate screen, hide cursor, clear
LEAVE = f"{ESC}[0m{ESC}[?25h{ESC}[?1049l"


def render(glyphs: "np.ndarray", colours: "np.ndarray") -> str:
    """One frame as ANSI text; a colour change is only emitted when it changes."""
    rows: list[str] = []
    for row_g, row_c in zip(glyphs, colours, strict=True):
        out: list[str] = []
        last = None
        for ch, rgb in zip(row_g, row_c, strict=True):
            if ch == " ":
                out.append(" ")
                continue
            key = (int(rgb[0]), int(rgb[1]), int(rgb[2]))
            if key != last:
                out.append(f"{ESC}[38;2;{key[0]};{key[1]};{key[2]}m")
                last = key
            out.append(str(ch))
        rows.append("".join(out) + f"{ESC}[0m")
    return f"{ESC}[H" + "\n".join(rows)


class CellsBackend:
    def __init__(self, out: TextIO | None = None) -> None:
        self._out = out if out is not None else sys.stdout
        self._open = False

    def start(self, cols_hint: int, rows_hint: int) -> bool:
        try:
            if not self._out.isatty():
                return False
            self._out.write(ENTER)
            self._out.flush()
        except (OSError, ValueError):
            return False
        self._open = True
        return True

    def draw(self, glyphs: "np.ndarray", colours: "np.ndarray") -> None:
        if not self._open:
            return
        try:
            self._out.write(render(glyphs, colours))
            self._out.flush()
        except (OSError, ValueError):
            self._open = False

    def visible(self) -> bool:
        return self._open

    def size(self) -> tuple[int, int]:
        cols, rows = shutil.get_terminal_size((80, 24))
        return cols, rows

    def close(self) -> None:
        if not self._open:
            return
        self._open = False
        try:
            self._out.write(LEAVE)
            self._out.flush()
        except (OSError, ValueError):
            pass
