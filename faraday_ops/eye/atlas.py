"""A glyph-atlas painter in plain numpy, for the underlays that have no cairo.

The Windows and macOS underlays draw the way the X11 one does: every ramp
character is rasterised once into a small alpha tile, and a frame is a table
lookup of those tiles through the grid plus one blend with the cell colours.
There is no per-cell text call.

The tiles come from the X11 backend's cairo atlas when pycairo is importable;
otherwise they are density tiles (an ordered dither whose coverage follows the
glyph's place in the ramp). Density tiles keep the picture right in tone but
are not the font's shapes, and they have only been run here, on Linux.
"""
from __future__ import annotations

from typing import Literal

import numpy as np

from faraday_ops.eye.x11 import BACKGROUND, CELL_H, CELL_W, GLYPHS

_BAYER4 = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]])


def density_tiles() -> np.ndarray:
    """(len(GLYPHS), CELL_H, CELL_W) uint8 alpha tiles; coverage rises along the ramp."""
    reps = (CELL_H // 4 + 1, CELL_W // 4 + 1)
    threshold = np.tile(_BAYER4, reps)[:CELL_H, :CELL_W]  # 0..15
    top = len(GLYPHS) - 1
    tiles = np.zeros((len(GLYPHS), CELL_H, CELL_W), dtype=np.uint8)
    for i in range(1, len(GLYPHS)):
        tiles[i] = np.where(threshold < round(16 * i / top), 255, 0)
    return tiles


def font_tiles() -> np.ndarray:
    """The cairo atlas of the X11 backend when pycairo is there, else density tiles."""
    try:
        from faraday_ops.eye.x11 import FramePainter

        return np.array(FramePainter(rgba=True)._tiles)
    except Exception:  # noqa: BLE001 - no pycairo (or no GTK stack): density tiles
        return density_tiles()


class AtlasPainter:
    """(glyphs, colours) -> an h x w x 4 uint8 frame, opaque, as BGRA or RGBA.

    The first frame into a buffer is painted whole. After that only the cells
    whose glyph changed, or whose colour changed under an inked glyph, are
    rewritten (about 14% of cells per frame on the helix field), so a buffer
    that persists between frames (a DIB section, or the painter's own) must not
    be written to by anyone else. A different buffer, size or grid starts over.
    """

    def __init__(self, order: Literal["bgra", "rgba"] = "bgra", tiles: np.ndarray | None = None) -> None:
        self._bgr = order == "bgra"
        self._tiles = font_tiles() if tiles is None else tiles
        self._lut = np.zeros(128, dtype=np.intp)  # code point -> atlas index (0 = blank)
        for i, ch in enumerate(GLYPHS):
            self._lut[ord(ch)] = i
        self._bg = np.array(BACKGROUND[::-1] if self._bgr else BACKGROUND, dtype=np.int32)
        self._last: np.ndarray | None = None  # the buffer the previous frame went into
        self._own: np.ndarray | None = None
        self._prev_index: np.ndarray | None = None
        self._prev_colours: np.ndarray | None = None

    def _blocks(self, index: np.ndarray, colours: np.ndarray) -> np.ndarray:
        """n x CELL_H x CELL_W x 3: each cell's tile blended over the background."""
        alpha = self._tiles[index].astype(np.int32)
        alpha += alpha >> 7  # 0..256, so full coverage is exact under the shift below
        rgb = colours[..., ::-1] if self._bgr else colours
        spread = rgb.astype(np.int32)[:, None, None, :] - self._bg
        return (self._bg + ((spread * alpha[..., None]) >> 8)).astype(np.uint8)

    def paint(
        self,
        glyphs: np.ndarray,
        colours: np.ndarray,
        width: int = 0,
        height: int = 0,
        out: np.ndarray | None = None,
    ) -> np.ndarray:
        """Draw one frame exactly `width` x `height` px (the grid's own size when
        0; a bigger grid is cropped to whole cells, a smaller one leaves a
        margin in the background colour). `out` is the h x w x 4 buffer to fill
        (its shape is the size); without it the painter's own buffer is used and
        returned, and is overwritten by the next frame."""
        rows, cols = glyphs.shape
        if out is not None:
            height, width = out.shape[:2]
        else:
            width, height = width or cols * CELL_W, height or rows * CELL_H
            if self._own is None or self._own.shape[:2] != (height, width):
                self._own = np.empty((height, width, 4), dtype=np.uint8)
            out = self._own
        rows, cols = min(rows, height // CELL_H), min(cols, width // CELL_W)
        codes = np.ascontiguousarray(glyphs[:rows, :cols], dtype="<U1").view(np.uint32)
        index = self._lut[np.minimum(codes, 127)]
        colours = colours[:rows, :cols]
        prev = self._prev_index
        if out is self._last and prev is not None and prev.shape == index.shape:
            dirty = (index != prev) | ((index != 0) & (colours != self._prev_colours).any(axis=-1))
        else:
            out[...] = (*self._bg, 255)
            dirty = index != 0  # the rest is already background
        self._last, self._prev_index, self._prev_colours = out, index, colours.copy()
        r, c = np.nonzero(dirty)
        if len(r):
            cells = out[: rows * CELL_H, : cols * CELL_W].reshape(rows, CELL_H, cols, CELL_W, 4)
            cells[r, :, c, :, :3] = self._blocks(index[r, c], colours[r, c])
            cells[r, :, c, :, 3] = 255
        return out
