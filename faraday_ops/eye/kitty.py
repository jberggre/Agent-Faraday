"""The eye as an image under the terminal's text (the kitty graphics protocol).

Works in kitty, Ghostty and WezTerm. The Helix grid is rasterised with a small
Pillow glyph atlas (one alpha tile per ramp character, tinted per cell) into an
RGBA frame that is sent with a negative z-index, so the terminal draws it under
its text and under the default background.

This backend writes to its own stdout, so it belongs to `faraday eye --backend
image` running in the foreground of its own terminal. The console never starts
it: a detached child would race Textual's own output on the same terminal.

Not verified against a real kitty, Ghostty or WezTerm yet: the tests cover the
protocol bytes and the atlas only.
"""
from __future__ import annotations

import atexit
import base64
import contextlib
import functools
import os
import shutil
import sys
import time
import zlib
from collections.abc import Callable
from typing import TYPE_CHECKING, BinaryIO

import numpy as np

if TYPE_CHECKING:
    from PIL import ImageFont

ESC = "\x1b"
GRAPHICS_Z = -1073741824  # below the text and below cell backgrounds
CHUNK = 4096  # the protocol's limit for one escape's payload
QUERY_TIMEOUT_S = 0.2
RAMP = " .`',:;-~=+<>*/{}%#@"  # the field's ramp (same as x11.GLYPHS)
FALLBACK_CELL = (8, 16)  # px, when the terminal does not report its size
_PROBE_ID = 31

MAX_PIXELS = 360_000  # the most pixels one transmitted frame may have
UNFOCUSED_PERIOD_S = 1.0  # a terminal that lost focus is drawn once a second
# alternate screen, hide cursor, clear, report focus in/out (DECSET 1004)
ENTER = f"{ESC}[?1049h{ESC}[?25l{ESC}[?1004h{ESC}[2J{ESC}[H"
LEAVE = f"{ESC}[?1004l{ESC}[0m{ESC}[?25h{ESC}[?1049l"
FOCUS_IN, FOCUS_OUT = f"{ESC}[I".encode(), f"{ESC}[O".encode()


def parse_focus(data: bytes, focused: bool) -> bool:
    """The focus state after reading `data`: the last focus report in it wins."""
    last_in, last_out = data.rfind(FOCUS_IN), data.rfind(FOCUS_OUT)
    if last_in < 0 and last_out < 0:
        return focused
    return last_in > last_out


def tile_size(cols: int, rows: int, cell_w: int, cell_h: int) -> tuple[int, int]:
    """Pixels per cell actually rasterised: the cell size, scaled down (keeping
    its shape) until the whole frame fits `MAX_PIXELS`. The placement's c=/r=
    stretches the image back over the cells."""
    total = cols * rows * cell_w * cell_h
    if total <= MAX_PIXELS:
        return cell_w, cell_h
    scale = (MAX_PIXELS / total) ** 0.5
    return max(1, int(cell_w * scale)), max(1, int(cell_h * scale))


# -- protocol bytes -----------------------------------------------------------


def _apc(control: str, payload: bytes = b"") -> bytes:
    return f"{ESC}_G{control}".encode() + (b";" + payload if payload else b"") + f"{ESC}\\".encode()


def encode_frame(
    rgba: "bytes | memoryview", w: int, h: int, image_id: int,
    *, cols: int = 0, rows: int = 0, compress: bool = False,
) -> bytes:
    """Transmit and place one RGBA frame under the text, in 4096-byte chunks.

    The first chunk carries the keys; every chunk but the last has `m=1`. `C=1`
    leaves the cursor alone, and `cols`/`rows` (when given) stretch the image to
    exactly that many cells. `compress` zlib-deflates the pixels (`o=z`)."""
    data = zlib.compress(rgba, 1) if compress else rgba
    payload = base64.standard_b64encode(data)
    keys = f"a=T,f=32,s={w},v={h},i={image_id},p=1,z={GRAPHICS_Z},q=2,C=1"
    if cols and rows:
        keys += f",c={cols},r={rows}"
    if compress:
        keys += ",o=z"
    chunks = [payload[i : i + CHUNK] for i in range(0, len(payload), CHUNK)] or [b""]
    out = []
    for n, chunk in enumerate(chunks):
        more = 1 if n < len(chunks) - 1 else 0
        out.append(_apc(f"{keys},m={more}" if n == 0 else f"m={more}", chunk))
    return b"".join(out)


def delete_image(image_id: int) -> bytes:
    """Remove the image and free its data (`d=I`)."""
    return _apc(f"a=d,d=I,i={image_id},q=2")


def supports_kitty_graphics(query: Callable[[bytes, float], bytes]) -> bool:
    """Ask the terminal. `query(bytes, timeout_s)` writes them to the terminal and
    returns what it answered within the timeout. A graphics query is followed by a
    device-attributes request so that a terminal without graphics still answers."""
    probe = _apc(f"a=q,i={_PROBE_ID},s=1,v=1,t=d,f=24,q=0", b"AAAA") + f"{ESC}[c".encode()
    try:
        reply = query(probe, QUERY_TIMEOUT_S)
    except Exception:  # noqa: BLE001 - no answer is "no"
        return False
    return f"{ESC}_Gi={_PROBE_ID};OK".encode() in (reply or b"")


def tty_query(data: bytes, timeout_s: float) -> bytes:
    """Write `data` to the controlling terminal and read its reply (up to the
    device-attributes answer or `timeout_s`). Terminal modes are always restored.
    POSIX only: elsewhere it returns nothing, which reads as "not supported"."""
    try:
        import select
        import termios
    except ImportError:
        return b""
    try:
        fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
    except OSError:
        return b""
    try:
        saved = termios.tcgetattr(fd)
    except termios.error:
        os.close(fd)
        return b""
    reply = b""
    try:
        raw = termios.tcgetattr(fd)
        raw[3] &= ~(termios.ECHO | termios.ICANON)
        raw[6][termios.VMIN], raw[6][termios.VTIME] = 0, 0
        termios.tcsetattr(fd, termios.TCSANOW, raw)
        termios.tcflush(fd, termios.TCIFLUSH)
        os.write(fd, data)
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            ready, _, _ = select.select([fd], [], [], max(0.0, deadline - time.monotonic()))
            if not ready:
                break
            reply += os.read(fd, 4096)
            if reply.rstrip().endswith(b"c") and b"[?" in reply:  # the DA reply ends it
                break
    except OSError:
        pass
    finally:
        with contextlib.suppress(termios.error, OSError):
            termios.tcsetattr(fd, termios.TCSAFLUSH, saved)
        os.close(fd)
    return reply


# -- the glyph atlas ------------------------------------------------------------

_FONTS = ("DejaVuSansMono.ttf", "Menlo.ttc", "Consolas.ttf", "LiberationMono-Regular.ttf",
          "NotoSansMono-Regular.ttf", "cour.ttf")


def _font(size: int) -> "ImageFont.FreeTypeFont | ImageFont.ImageFont":
    # Pillow's FreeType must load before anything imports Gtk (the x11
    # underlay, gi.repository): Gtk brings in the system libfreetype, and a
    # Pillow FreeType loaded after it binds to that copy and draws blank glyphs.
    # x11.py and tests/conftest.py preload it for that reason.
    from PIL import ImageFont

    for name in _FONTS:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


@functools.lru_cache(maxsize=4)
def atlas(cell_w: int, cell_h: int) -> np.ndarray:
    """One alpha tile per ramp character: uint8 (len(RAMP), cell_h, cell_w).
    Cached per cell size, so a resize that keeps the cell size costs nothing."""
    from PIL import Image, ImageDraw

    font = _font(max(4, round(min(cell_h * 0.95, cell_w / 0.6))))
    tiles = np.zeros((len(RAMP), cell_h, cell_w), dtype=np.uint8)
    for i, ch in enumerate(RAMP):
        if ch == " ":
            continue
        tile = Image.new("L", (cell_w, cell_h), 0)
        ImageDraw.Draw(tile).text((cell_w / 2, cell_h / 2), ch, fill=255, font=font, anchor="mm")
        tiles[i] = np.asarray(tile)
    tiles.setflags(write=False)
    return tiles


_LUT = np.zeros(128, dtype=np.intp)  # code point -> atlas index (0 = blank)
for _i, _ch in enumerate(RAMP):
    _LUT[ord(_ch)] = _i


def rasterise(glyphs: np.ndarray, colours: np.ndarray, cell_w: int, cell_h: int) -> np.ndarray:
    """The grid as an RGBA frame, (rows*cell_h, cols*cell_w, 4) uint8: each cell's
    tile is the alpha and the cell's colour is the tint (transparent elsewhere)."""
    rows, cols = glyphs.shape
    codes = np.ascontiguousarray(glyphs, dtype="<U1").view(np.uint32).reshape(rows, cols)
    tiles = atlas(cell_w, cell_h)[_LUT[np.minimum(codes, 127)]]  # rows, cols, ch, cw
    frame = np.empty((rows, cell_h, cols, cell_w, 4), dtype=np.uint8)
    frame[..., :3] = colours[:, None, :, None, :]
    frame[..., 3] = tiles.transpose(0, 2, 1, 3)
    return frame.reshape(rows * cell_h, cols * cell_w, 4)


# -- the backend ------------------------------------------------------------------


def cell_pixels(fd: int) -> tuple[int, int]:
    """(width, height) of one cell in px from TIOCGWINSZ, else 8x16."""
    try:
        import fcntl
        import struct
        import termios

        rows, cols, xpix, ypix = struct.unpack(
            "HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8)
        )
        if rows and cols and xpix and ypix:
            return max(1, xpix // cols), max(1, ypix // rows)
    except (ImportError, OSError, ValueError):
        pass
    return FALLBACK_CELL


class KittyImage:
    """Backend for a terminal that speaks the kitty graphics protocol. Writes to
    its own stdout, which must be a terminal."""

    def __init__(
        self, out: BinaryIO | None = None, fd: int | None = None, in_fd: int | None = None
    ) -> None:
        self._out = out
        self._fd = fd
        self._in_fd = in_fd
        self._open = False
        self._id = (os.getpid() & 0x7FFFFFFF) or 1
        self._cell = FALLBACK_CELL
        self._grid = (0, 0)
        self._saved: list | None = None
        self._clock = time.monotonic
        self._focused = True
        self._last_draw = -1e9
        self._last_frame: bytes | None = None
        self._in_tail = b""

    def _stdout(self) -> tuple[BinaryIO, int]:
        if self._out is not None:
            return self._out, self._fd if self._fd is not None else -1
        return sys.stdout.buffer, sys.stdout.fileno()

    def start(self, cols_hint: int, rows_hint: int) -> bool:
        try:
            out, fd = self._stdout()
            if fd < 0 or not os.isatty(fd):
                return False
            self._cell = cell_pixels(fd)
            self._quiet_input()
            out.write(ENTER.encode())
            out.flush()
        except (OSError, ValueError, AttributeError):
            self._restore_input()
            return False
        self._open = True
        atexit.register(self.close)
        return True

    def _stdin_fd(self) -> int:
        if self._in_fd is not None:
            return self._in_fd
        try:
            return sys.stdin.fileno()
        except Exception:
            if self._fd is not None and self._fd >= 0:
                return self._fd
            raise

    def _quiet_input(self) -> None:
        """No echo of typed keys over the picture; Ctrl+C still stops the eye."""
        try:
            import termios

            fd = self._stdin_fd()
            saved = termios.tcgetattr(fd)
            raw = termios.tcgetattr(fd)
            raw[3] &= ~(termios.ECHO | termios.ICANON)
            termios.tcsetattr(fd, termios.TCSADRAIN, raw)
            self._saved = [fd, saved]
        except Exception:  # noqa: BLE001 - no termios, not a tty, termios.error
            self._saved = None

    def _restore_input(self) -> None:
        saved, self._saved = self._saved, None
        if saved:
            with contextlib.suppress(Exception):
                import termios

                termios.tcsetattr(saved[0], termios.TCSADRAIN, saved[1])

    def size(self) -> tuple[int, int]:
        cols, rows = shutil.get_terminal_size((80, 24))
        return cols, rows

    def _read_input(self) -> bytes:
        """What the terminal has sent since last time (focus reports), without waiting."""
        try:
            import select

            fd = self._stdin_fd()
            data = b""
            while select.select([fd], [], [], 0)[0]:
                chunk = os.read(fd, 256)
                if not chunk:
                    break
                data += chunk
            return data
        except Exception:  # noqa: BLE001 - no stdin, no select on this platform
            return b""

    def visible(self) -> bool:
        """Terminals cannot report minimise, so this follows focus: a terminal that
        lost focus is shown once a second rather than at the full rate."""
        if not self._open:
            return False
        data = self._in_tail + self._read_input()
        if data.endswith((b"\x1b", b"\x1b[")):
            cut = 1 if data.endswith(b"\x1b") else 2
            self._in_tail = data[-cut:]
            data = data[:-cut]
        else:
            self._in_tail = b""
        self._focused = parse_focus(data, self._focused)
        return self._focused or self._clock() - self._last_draw >= UNFOCUSED_PERIOD_S

    def draw(self, glyphs: np.ndarray, colours: np.ndarray) -> None:
        if not self._open:
            return
        rows, cols = glyphs.shape
        try:
            out, fd = self._stdout()
            self._last_draw = self._clock()
            new_cell = cell_pixels(fd) if fd >= 0 else FALLBACK_CELL
            if new_cell != self._cell:
                self._cell = new_cell
                self._last_frame = None
            key = glyphs.tobytes() + colours.tobytes()
            if (cols, rows) == self._grid and key == self._last_frame:
                return  # nothing changed: the picture on screen is right
            self._last_frame = key
            if (cols, rows) != self._grid:
                # New size: forget the old picture, re-read the cell size, start over.
                if self._grid != (0, 0):
                    out.write(delete_image(self._id) + f"{ESC}[2J".encode())
                self._cell = new_cell
                self._grid = (cols, rows)
            cw, ch = tile_size(cols, rows, *self._cell)
            frame = rasterise(glyphs, colours, cw, ch)
            out.write(f"{ESC}[H".encode())
            out.write(encode_frame(memoryview(frame).cast("B"), cols * cw, rows * ch, self._id,
                                   cols=cols, rows=rows, compress=True))
            out.flush()
        except (OSError, ValueError):
            self._open = False

    def close(self) -> None:
        if not self._open:
            return
        self._open = False
        try:
            out, _ = self._stdout()
            out.write(delete_image(self._id) + LEAVE.encode())
            out.flush()
        except (OSError, ValueError):
            pass
        self._restore_input()
        with contextlib.suppress(Exception):
            atexit.unregister(self.close)


def create() -> KittyImage:
    return KittyImage()
