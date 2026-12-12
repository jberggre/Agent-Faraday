"""The X11 underlay: the eye in its own window, directly beneath the terminal.

The owner's terminal is translucent, so a window kept just below it, with the
same position and size, shows through as the terminal's background. That window

- is undecorated, never takes focus, is not in the taskbar or pager, and has an
  empty input shape, so every click lands on whatever is under it;
- follows the terminal: python-xlib listens for the terminal's StructureNotify
  and PropertyChange events (moves, resizes, unmap, minimise, destroy) and for
  the root's stacking list, and restacks the eye just below the terminal with
  `_NET_RESTACK_WINDOW` (a plain ConfigureWindow with a sibling is refused for a
  managed window, because the window manager owns its stacking);
- is cloaked (an empty XShape bounding region) whenever it is not directly
  below the terminal, including the moment it is mapped, so its opaque
  background never covers the terminal's text;
- only goes under a terminal: the nearest window-owning ancestor must be a
  known terminal emulator (WM_CLASS) or a see-through window;
- is drawn from a glyph atlas made once with cairo (`FramePainter`), straight
  into an MIT-SHM segment shown with XShmPutImage (`ShmBlitter`, ctypes);
  without MIT-SHM a GdkPixbuf goes through GTK instead.

GTK 3 and pycairo come from the system's `/usr/lib/python3/dist-packages`
(the project venv has neither); that path is on `sys.path` only while `_gtk()`
imports them. No event loop runs: the eye's frame
loop pumps GTK and X events from `visible()` and `draw()`.
"""
from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
import functools
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from typing import Any, NamedTuple

import numpy as np

CELL_W, CELL_H = 5, 9  # px; the prototype's 5.2 x 9.1 cell (cw, cw * 1.75)
FONT_PX = 8.5  # the prototype draws at 0.95 of the cell height
FONT_FAMILY = "monospace"
BACKGROUND = (5, 6, 11)  # #05060b
GLYPHS = " .`',:;-~=+<>*/{}%#@"  # the field's RAMP; stars and the dwarf use these too
DIST_PACKAGES = "/usr/lib/python3/dist-packages"

# EWMH and X constants used here (the numbers are fixed by the protocols).
_PAGER = 2  # source indication: a pager-like client, which window managers obey


# -- finding the terminal's window -------------------------------------------


def parent_pid(pid: int) -> int | None:
    """The parent of `pid` from /proc, or from `ps` where there is no /proc (XQuartz on a Mac)."""
    if pid <= 0:
        return None
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as fh:
            stat = fh.read()
    except FileNotFoundError:
        try:
            out = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True,
                                 text=True, timeout=2, check=False).stdout
            return int(out.strip())
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
    except OSError:
        return None
    try:
        return int(stat.rsplit(")", 1)[1].split()[1])  # the name may contain ")"
    except (IndexError, ValueError):
        return None


# WM_CLASS fragments (lower case) of terminal emulators. Matching by visual is
# useless: browsers, Electron apps and chat clients all use 32-bit ARGB windows.
TERMINAL_CLASSES = (
    "gnome-terminal", "kgx", "ptyxis", "kitty", "alacritty", "wezterm", "ghostty",
    "xterm", "konsole", "tilix", "terminator", "xfce4-terminal", "urxvt", "rxvt",
)
_OPAQUE = 0xFFFFFFFF


def looks_like_terminal(wm_class: tuple[str, str] | None, opacity: int | None) -> bool:
    """A known terminal by WM_CLASS, or any window made see-through with
    `_NET_WM_WINDOW_OPACITY` (an eye beneath an opaque app would never show)."""
    if wm_class:
        ident = " ".join(wm_class).lower()
        if any(name in ident for name in TERMINAL_CLASSES):
            return True
    return opacity is not None and opacity < _OPAQUE


def find_terminal_window(
    pid: int,
    windows: Iterable[tuple[int, int]],
    *,
    parent_of: Callable[[int], int | None] = parent_pid,
    prefer: int | None = None,
    is_terminal: Callable[[int], bool] = lambda _window: True,
) -> int | None:
    """The terminal window of the nearest process in `pid`'s ancestry that owns
    a window, or None when that nearest owner is not a terminal.

    `windows` is (window_id, _NET_WM_PID) pairs. The search stops at the first
    window owner: an editor or app started from a terminal must not put the eye
    under that terminal. A terminal server that owns several windows
    (gnome-terminal-server) cannot be told apart by pid; then `prefer` (the
    active window) wins if it is one of them, else the first.
    """
    owned: dict[int, list[int]] = {}
    for window, owner in windows:
        if owner > 0:
            owned.setdefault(owner, []).append(window)
    seen: set[int] = set()
    current: int | None = pid
    while current is not None and current > 0 and current not in seen:
        seen.add(current)
        if current in owned:
            candidates = [w for w in owned[current] if is_terminal(w)]
            if not candidates:
                return None
            return prefer if prefer in candidates else candidates[0]
        current = parent_of(current)
    return None


def _cardinals(window: Any, atom: int) -> list[int]:
    from Xlib import X

    prop = window.get_full_property(atom, X.AnyPropertyType)
    return list(prop.value) if prop is not None else []


def terminal_window(parent_pid: int | None = None) -> int | None:
    """The X11 window of the terminal this process runs in, or None."""
    return find_terminal(parent_pid)[0]


def find_terminal(parent_pid: int | None = None) -> tuple[int | None, str]:
    """(window, why): the terminal this process runs in, and when there is none,
    a reason `faraday eye --doctor` can print.

    Walks up from `parent_pid` (or this process) against `_NET_WM_PID` of the
    window manager's client list, and accepts only a terminal window (see
    `looks_like_terminal`). `WINDOWID` is not trusted: under tmux, screen or a
    nested terminal it names the wrong window or none.
    """
    if not os.environ.get("DISPLAY"):
        return None, "no display"
    try:
        from Xlib import display as xdisplay
    except ImportError:
        return None, "python-xlib is not installed"
    try:
        disp = xdisplay.Display()
    except Exception:  # noqa: BLE001 - no server, no auth: no window
        return None, "cannot open the X display"
    try:
        root = disp.screen().root
        atom = disp.intern_atom
        pairs, classes = [], {}
        for wid in _cardinals(root, atom("_NET_CLIENT_LIST")):
            with contextlib.suppress(Exception):  # a window can vanish mid-walk
                window = disp.create_resource_object("window", wid)
                pids = _cardinals(window, atom("_NET_WM_PID"))
                if pids:
                    pairs.append((wid, int(pids[0])))
                    opacity = _cardinals(window, atom("_NET_WM_WINDOW_OPACITY"))
                    classes[wid] = (window.get_wm_class(), opacity[0] if opacity else None)
        active = _cardinals(root, atom("_NET_ACTIVE_WINDOW"))
        start = parent_pid or os.getpid()
        found = find_terminal_window(
            start, pairs, prefer=active[0] if active else None,
            is_terminal=lambda w: looks_like_terminal(*classes.get(w, (None, None))),
        )
        if found is not None:
            return found, ""
        owner = find_terminal_window(start, pairs)
        if owner is None:
            return None, "no window found for this terminal"
        wm_class = classes.get(owner, (None, None))[0]
        name = wm_class[1] if wm_class else f"window {owner:#x}"
        return None, f"the nearest window is {name}, not a terminal"
    except Exception:  # noqa: BLE001 - a probe never raises
        return None, "the window search failed"
    finally:
        with contextlib.suppress(Exception):
            disp.close()


# -- GTK, imported only when a window is made --------------------------------


class _Toolkit(NamedTuple):
    Gtk: Any
    Gdk: Any
    GdkX11: Any
    GdkPixbuf: Any
    GLib: Any
    cairo: Any


@functools.lru_cache(maxsize=1)
def _gtk() -> _Toolkit | None:
    """GTK 3 and pycairo, or None. Only plain pycairo and GdkPixbuf cross the
    boundary: GTK hands no cairo context to Python, so the gi-cairo bridge
    (python3-gi-cairo, absent on the owner's machine) is not needed."""
    added = DIST_PACKAGES not in sys.path and os.path.isdir(DIST_PACKAGES)
    if added:
        sys.path.append(DIST_PACKAGES)  # appended: the venv's own packages win
    try:
        # Order matters when Pillow is in the same process (the kitty atlas):
        # Gtk loads the system libfreetype, and a Pillow FreeType module first
        # loaded after it binds to that copy and renders blank glyphs. Load
        # Pillow's FreeType before Gtk when Pillow is installed.
        with contextlib.suppress(ImportError):
            from PIL import ImageFont

            ImageFont.core  # the attribute imports PIL._imagingft
        import cairo
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        gi.require_version("GdkX11", "3.0")
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import Gdk

        if os.environ.get("DISPLAY") and hasattr(Gdk, "set_allowed_backends"):
            with contextlib.suppress(Exception):
                Gdk.set_allowed_backends("x11")
        from gi.repository import GdkPixbuf, GdkX11, GLib, Gtk
    except (ImportError, ValueError):
        return None
    finally:
        # Only gi and cairo come from there; nothing else in the process should
        # start resolving system packages (paramiko, ...) because of the eye.
        if added:
            sys.path.remove(DIST_PACKAGES)
    return _Toolkit(Gtk, Gdk, GdkX11, GdkPixbuf, GLib, cairo)


def gtk_available() -> bool:
    return _gtk() is not None


# -- drawing ----------------------------------------------------------------


class FramePainter:
    """Turns (glyphs, colours) into 32-bit pixels: RGBA (what a GdkPixbuf takes)
    or, with `rgba=False`, BGRx (what an X11 ZPixmap of depth 24 takes).

    Each ramp character is drawn once by cairo, with a cached `ScaledFont`, into
    a 5x9 alpha tile. A frame keeps an alpha mask of the whole grid and rewrites
    only the cells whose glyph changed (about 4% per frame at 15 fps); the cell
    colours go into a cols x rows surface that cairo scales up (nearest) and
    paints through the mask: two cairo calls per frame. For RGBA, red and blue
    are swapped on the way in, so cairo's ARGB32 memory (B, G, R, A) reads as
    R, G, B, A and needs no reordering.
    """

    def __init__(self, rgba: bool = True, transparent: bool = False, backdrop: float = 0.0) -> None:
        self._rgba = rgba
        # How opaque the dark layer under the art is, 0 to 1. Only a transparent window has one: an
        # opaque window is already painted BACKGROUND. 0 leaves the desktop fully visible.
        self._backdrop = min(1.0, max(0.0, float(backdrop)))
        # Transparent: the field is cleared to alpha 0 instead of BACKGROUND, so
        # a 32-bit window shows whatever is behind it. The frame is then cairo's
        # premultiplied ARGB32 in cairo's own B, G, R order (so only valid with
        # `rgba=False`); a GdkPixbuf wants straight alpha, so it goes through
        # `straight_alpha` before `pixbuf_of`.
        self._transparent = bool(transparent)
        gtk = _gtk()
        if gtk is None:
            raise RuntimeError("pycairo is not importable")
        self._cairo = gtk.cairo
        self._lut = np.zeros(128, dtype=np.intp)  # code point -> atlas index (0 = blank)
        for i, ch in enumerate(GLYPHS):
            self._lut[ord(ch)] = i
        self._tiles = self._atlas()
        self._grid = (0, 0)
        self._rows_buf: np.ndarray | None = None  # what self.frame is a view of
        self._prev: np.ndarray | None = None
        self.frame = np.zeros((0, 0, 4), dtype=np.uint8)
        self.surface: Any = None
        self._external = False

    def _atlas(self) -> np.ndarray:
        cairo = self._cairo
        face = cairo.ToyFontFace(FONT_FAMILY)
        options = cairo.FontOptions()
        options.set_antialias(cairo.ANTIALIAS_GRAY)
        options.set_hint_style(cairo.HINT_STYLE_SLIGHT)
        font = cairo.ScaledFont(face, cairo.Matrix(xx=FONT_PX, yy=FONT_PX), cairo.Matrix(), options)
        ascent = font.extents()[0]
        tiles = np.zeros((len(GLYPHS), CELL_H, CELL_W), dtype=np.uint8)
        stride = cairo.ImageSurface.format_stride_for_width(cairo.FORMAT_A8, CELL_W)
        for i, ch in enumerate(GLYPHS):
            if ch == " ":
                continue
            buf = np.zeros((CELL_H, stride), dtype=np.uint8)
            surf = cairo.ImageSurface.create_for_data(buf, cairo.FORMAT_A8, CELL_W, CELL_H, stride)
            ctx = cairo.Context(surf)
            ctx.set_scaled_font(font)
            advance = font.text_extents(ch)[4]
            ctx.move_to((CELL_W - advance) / 2, round((CELL_H - FONT_PX) / 2 + ascent * 0.92))
            ctx.show_text(ch)
            surf.flush()
            tiles[i] = buf[:, :CELL_W]
        return tiles

    def set_backdrop(self, alpha: float) -> None:
        self._backdrop = min(1.0, max(0.0, float(alpha)))

    def invalidate(self) -> None:
        """Rebuild the whole glyph mask on the next frame."""
        self._prev = None

    def _resize_grid(self, cols: int, rows: int) -> None:
        cairo = self._cairo
        gw, gh = cols * CELL_W, rows * CELL_H
        a8 = cairo.ImageSurface.format_stride_for_width(cairo.FORMAT_A8, gw)
        self._mask_buf = np.zeros((gh, a8), dtype=np.uint8)
        self._mask = cairo.ImageSurface.create_for_data(self._mask_buf, cairo.FORMAT_A8, gw, gh, a8)
        self._mask_cells = self._mask_buf[:, :gw].reshape(rows, CELL_H, cols, CELL_W)
        self._col_buf = np.zeros((rows, cols, 4), dtype=np.uint8)
        self._col_buf[..., 3] = 255
        self._col = cairo.ImageSurface.create_for_data(
            self._col_buf, cairo.FORMAT_ARGB32, cols, rows, cols * 4
        )
        self._pattern = cairo.SurfacePattern(self._col)
        self._pattern.set_filter(cairo.FILTER_NEAREST)
        self._pattern.set_matrix(cairo.Matrix(xx=1 / CELL_W, yy=1 / CELL_H))
        self._grid = (cols, rows)
        self.invalidate()

    def _bind(self, rows_buf: np.ndarray, width: int, height: int) -> None:
        """Draw into `rows_buf` (height x stride bytes) from now on."""
        stride = rows_buf.shape[1]
        self.frame = rows_buf[:height, : width * 4].reshape(height, width, 4)
        self.surface = self._cairo.ImageSurface.create_for_data(
            rows_buf, self._cairo.FORMAT_ARGB32, width, height, stride
        )
        self._rows_buf = rows_buf

    def paint(
        self,
        glyphs: np.ndarray,
        colours: np.ndarray,
        width: int = 0,
        height: int = 0,
        out: np.ndarray | None = None,
    ) -> np.ndarray:
        """Draw one frame (at least `width` x `height` px, the margin in the
        background colour) and return it as height x width x 4. `out`, when
        given, is the height x stride byte buffer to draw into (shared memory);
        otherwise the painter keeps its own."""
        rows, cols = glyphs.shape
        if (cols, rows) != self._grid:
            self._resize_grid(cols, rows)
        width, height = max(cols * CELL_W, width), max(rows * CELL_H, height)
        if out is not None:
            if out is not self._rows_buf:
                self._bind(out, width, height)
        elif self._rows_buf is None or self.frame.shape[:2] != (height, width) or self._external:
            self._bind(np.zeros((height, width * 4), dtype=np.uint8), width, height)
        self._external = out is not None
        codes = np.ascontiguousarray(glyphs, dtype="<U1").view(np.uint32)
        index = self._lut[np.minimum(codes, 127)]
        if self._prev is None:
            self._mask_cells[...] = self._tiles[index].transpose(0, 2, 1, 3)
        else:
            r, c = np.nonzero(index != self._prev)
            if len(r):
                self._mask_cells[r, :, c, :] = self._tiles[index[r, c]]
        self._prev = index
        if self._rgba:
            self._col_buf[..., :3] = colours  # R, G, B where cairo expects B, G, R: see above
        else:
            self._col_buf[..., :3] = colours[..., ::-1]
        self._mask.mark_dirty()
        self._col.mark_dirty()
        cairo = self._cairo
        ctx = cairo.Context(self.surface)
        ctx.set_operator(cairo.OPERATOR_SOURCE)
        if self._transparent:
            r, g, b = (c / 255 for c in BACKGROUND)
            ctx.set_source_rgba(r, g, b, self._backdrop)  # alpha 0 is the old fully clear field
        else:
            bg = BACKGROUND[::-1] if self._rgba else BACKGROUND  # swapped too
            ctx.set_source_rgb(bg[0] / 255, bg[1] / 255, bg[2] / 255)
        ctx.paint()
        ctx.set_operator(cairo.OPERATOR_OVER)
        ctx.set_source(self._pattern)
        ctx.mask_surface(self._mask, 0, 0)
        self.surface.flush()
        return self.frame


def straight_alpha(frame: np.ndarray) -> np.ndarray:
    """cairo's premultiplied B, G, R, A frame as the straight R, G, B, A a
    GdkPixbuf takes. Clear pixels stay clear; opaque ones are unchanged."""
    wide = frame.astype(np.uint16)
    alpha = np.maximum(wide[..., 3:4], 1)
    out = np.empty_like(frame)
    out[..., :3] = np.minimum(255, wide[..., 2::-1] * 255 // alpha).astype(np.uint8)
    out[..., 3] = frame[..., 3]
    return out


def pixbuf_of(frame: np.ndarray) -> Any:
    """A GdkPixbuf holding a copy of an RGBA frame (h x w x 4, C-contiguous)."""
    tk = _gtk()
    height, width = frame.shape[:2]
    return tk.GdkPixbuf.Pixbuf.new_from_bytes(  # type: ignore[union-attr]
        tk.GLib.Bytes.new(frame.tobytes()), tk.GdkPixbuf.Colorspace.RGB,  # type: ignore[union-attr]
        True, 8, width, height, width * 4,
    )


class _XImage(ctypes.Structure):
    """The leading fields of Xlib's XImage (the rest is never touched)."""

    _fields_ = [
        ("width", ctypes.c_int), ("height", ctypes.c_int), ("xoffset", ctypes.c_int),
        ("format", ctypes.c_int), ("data", ctypes.c_void_p), ("byte_order", ctypes.c_int),
        ("bitmap_unit", ctypes.c_int), ("bitmap_bit_order", ctypes.c_int),
        ("bitmap_pad", ctypes.c_int), ("depth", ctypes.c_int), ("bytes_per_line", ctypes.c_int),
        ("bits_per_pixel", ctypes.c_int),
    ]


class _ShmSegment(ctypes.Structure):
    _fields_ = [("shmseg", ctypes.c_ulong), ("shmid", ctypes.c_int),
                ("shmaddr", ctypes.c_void_p), ("readOnly", ctypes.c_int)]


_X_ERRORS: list[int] = []


class ShmBlitter:
    """Puts BGRx frames into a window through MIT-SHM shared memory.

    python-xlib has no MIT-SHM, and sending a 1214x841 frame with its PutImage
    costs 6.5 ms of CPU; here the painter draws straight into the shared
    segment and a frame costs one small request. libX11 and libXext are used
    through ctypes on a connection of their own. Raises RuntimeError when the
    server has no MIT-SHM (a remote display); the caller then uses a pixbuf.
    """

    def __init__(self, xid: int, depth: int) -> None:
        find = ctypes.util.find_library
        names = (find("X11"), find("Xext"), find("c"))
        if not all(names):
            raise RuntimeError("libX11, libXext or libc not found")
        self._x = x = ctypes.CDLL(names[0])
        self._xext = xext = ctypes.CDLL(names[1])
        self._libc = libc = ctypes.CDLL(names[2], use_errno=True)
        vp = ctypes.c_void_p
        x.XOpenDisplay.restype = vp
        x.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x.XDefaultScreen.argtypes = [vp]
        x.XDefaultVisual.restype = vp
        x.XDefaultVisual.argtypes = [vp, ctypes.c_int]
        x.XDefaultDepth.argtypes = [vp, ctypes.c_int]
        x.XCreateGC.restype = vp
        x.XCreateGC.argtypes = [vp, ctypes.c_ulong, ctypes.c_ulong, vp]
        x.XFreeGC.argtypes = [vp, vp]
        x.XSync.argtypes = [vp, ctypes.c_int]
        x.XFlush.argtypes = [vp]
        x.XFree.argtypes = [vp]
        x.XCloseDisplay.argtypes = [vp]
        self._handler = ctypes.CFUNCTYPE(ctypes.c_int, vp, vp)(self._on_error)
        x.XSetErrorHandler.restype = vp
        x.XSetErrorHandler.argtypes = [vp]
        xext.XShmQueryExtension.argtypes = [vp]
        xext.XShmCreateImage.restype = ctypes.POINTER(_XImage)
        xext.XShmCreateImage.argtypes = [vp, vp, ctypes.c_uint, ctypes.c_int, vp,
                                         ctypes.POINTER(_ShmSegment), ctypes.c_uint, ctypes.c_uint]
        xext.XShmAttach.argtypes = [vp, ctypes.POINTER(_ShmSegment)]
        xext.XShmDetach.argtypes = [vp, ctypes.POINTER(_ShmSegment)]
        xext.XShmPutImage.argtypes = [vp, ctypes.c_ulong, vp, ctypes.POINTER(_XImage),
                                      ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_uint, ctypes.c_uint, ctypes.c_int]
        libc.shmget.argtypes = [ctypes.c_int, ctypes.c_size_t, ctypes.c_int]
        libc.shmat.restype = vp
        libc.shmat.argtypes = [ctypes.c_int, vp, ctypes.c_int]
        libc.shmdt.argtypes = [vp]
        libc.shmctl.argtypes = [ctypes.c_int, ctypes.c_int, vp]

        self._xid = xid
        self._image: Any = None
        self._seg = _ShmSegment()
        self._size = (0, 0)
        self.buffer: np.ndarray | None = None  # height x bytes_per_line
        self._dpy = x.XOpenDisplay(None)
        if not self._dpy:
            raise RuntimeError("cannot open the display for MIT-SHM")
        screen = x.XDefaultScreen(self._dpy)
        if not xext.XShmQueryExtension(self._dpy) or x.XDefaultDepth(self._dpy, screen) != depth:
            self.close()
            raise RuntimeError("no MIT-SHM, or the window is not the default depth")
        self._visual = x.XDefaultVisual(self._dpy, screen)
        self._depth = depth
        self._gc = x.XCreateGC(self._dpy, xid, 0, None)

    @staticmethod
    def _on_error(_display: int, _event: int) -> int:
        _X_ERRORS.append(1)
        return 0

    def frame_buffer(self, width: int, height: int) -> np.ndarray:
        """The shared height x bytes_per_line buffer for a frame of this size."""
        if (width, height) != self._size:
            self._release()
            image = self._xext.XShmCreateImage(self._dpy, self._visual, self._depth, 2, None,
                                               ctypes.byref(self._seg), width, height)
            if not image:
                raise RuntimeError("XShmCreateImage failed")
            size = image.contents.bytes_per_line * height
            shmid = self._libc.shmget(0, size, 0o1600)  # IPC_PRIVATE, IPC_CREAT | 0600
            if shmid < 0:
                self._x.XFree(ctypes.cast(image, ctypes.c_void_p))
                raise RuntimeError("shmget failed")
            addr = self._libc.shmat(shmid, None, 0)
            if addr in (None, ctypes.c_void_p(-1).value):
                self._libc.shmctl(shmid, 0, None)
                self._x.XFree(ctypes.cast(image, ctypes.c_void_p))
                raise RuntimeError("shmat failed")
            self._seg.shmid, self._seg.shmaddr, self._seg.readOnly = shmid, addr, 0
            image.contents.data = addr
            # An attach can fail (a remote server cannot map our memory), and
            # Xlib's default handler would exit; GDK's is put back afterwards.
            before = len(_X_ERRORS)
            previous = self._x.XSetErrorHandler(ctypes.cast(self._handler, ctypes.c_void_p))
            try:
                self._xext.XShmAttach(self._dpy, ctypes.byref(self._seg))
                self._x.XSync(self._dpy, 0)
            finally:
                self._x.XSetErrorHandler(previous)
            self._libc.shmctl(shmid, 0, None)  # IPC_RMID now: gone with the last detach, even on a crash
            self._image = image
            self.buffer = np.frombuffer(
                (ctypes.c_uint8 * size).from_address(addr), dtype=np.uint8
            ).reshape(height, image.contents.bytes_per_line)
            self._size = (width, height)
            if len(_X_ERRORS) != before:
                self._release()
                raise RuntimeError("the server refused the shared segment")
        return self.buffer  # type: ignore[return-value]

    def put(self) -> None:
        width, height = self._size
        self._xext.XShmPutImage(self._dpy, self._xid, self._gc, self._image,
                                0, 0, 0, 0, width, height, 0)
        self._x.XFlush(self._dpy)

    def _release(self) -> None:
        if self._image is not None:
            self._xext.XShmDetach(self._dpy, ctypes.byref(self._seg))
            self._x.XSync(self._dpy, 0)
            self._x.XFree(ctypes.cast(self._image, ctypes.c_void_p))
            self.buffer = None  # the numpy view must not outlive the mapping
            self._libc.shmdt(self._seg.shmaddr)
            self._image = None
            self._size = (0, 0)

    def close(self) -> None:
        if self._dpy:
            self._release()
            if getattr(self, "_gc", None):
                self._x.XFreeGC(self._dpy, self._gc)
            self._x.XCloseDisplay(self._dpy)
            self._dpy = None


# -- the backend ------------------------------------------------------------


class X11Underlay:
    """A `Backend`: the eye in a click-through window kept just below `window_id`."""

    def __init__(self, window_id: int | None) -> None:
        self.window_id = window_id
        self.target: tuple[int, int, int, int] | None = None  # x, y, w, h on the root
        self._extents = (0, 0, 0, 0)  # client-side shadow: left, right, top, bottom
        self._mapped = True
        self._hidden = False
        self._suppressed = False
        self._gone = False
        self._shown = False
        self._disp: Any = None
        self._term: Any = None
        self._root: Any = None
        self._win: Any = None
        self._layout: Any = None
        self._image: Any = None
        self._xid = 0
        self._stacking: list[int] = []  # _NET_CLIENT_LIST_STACKING, bottom to top
        self._cloaked = False  # the eye's bounding shape is empty (nothing shown)
        self._dirty_redraw = False
        self._argb = False  # the window has an alpha channel: the desktop shows through
        self._backdrop = 0.0  # opacity of the dark layer under the art (set by the eye from its settings)
        self._painter: FramePainter | None = None
        self._blitter: ShmBlitter | None = None
        self._atoms: dict[str, int] = {}
        self._last_restack_at: float = 0.0
        self._needs_gdk_flush: bool = False

    # -- Backend --------------------------------------------------------------

    def start(self, cols_hint: int, rows_hint: int) -> bool:
        if not self.window_id or _gtk() is None:
            return False
        try:
            from Xlib import X, display as xdisplay

            self._disp = xdisplay.Display()
            for name in ("_NET_WM_STATE", "_NET_WM_STATE_HIDDEN", "_GTK_FRAME_EXTENTS",
                         "_NET_CLIENT_LIST_STACKING", "_NET_RESTACK_WINDOW", "_NET_WM_DESKTOP"):
                self._atoms[name] = self._disp.intern_atom(name)
            self._root = self._disp.screen().root
            self._term = self._disp.create_resource_object("window", self.window_id)
            self._term.change_attributes(event_mask=X.StructureNotifyMask | X.PropertyChangeMask)
            self._root.change_attributes(event_mask=X.PropertyChangeMask)
            self._extents = self._read_extents()
            self._hidden = self._read_hidden()
            self._mapped = self._term.get_attributes().map_state != X.IsUnmapped
            self._stacking = self._read_stacking()
            geom = self._term.get_geometry()
            self._on_terminal_moved(_Geometry(geom.width, geom.height))
            self._disp.sync()
        except Exception:  # noqa: BLE001 - no window, no server: refuse, never raise
            self.close()
            return False
        self._make_window()
        self._apply_visibility()
        return True

    def draw(self, glyphs: np.ndarray, colours: np.ndarray) -> None:
        if self._win is None or not self._shown or self._cloaked:
            return
        if self._painter is None:
            self._painter = self._choose_output()
        _x, _y, w, h = self.target or (0, 0, 0, 0)
        if self._blitter is not None:
            rows, cols = glyphs.shape
            width, height = max(cols * CELL_W, w), max(rows * CELL_H, h)
            try:
                buffer = self._blitter.frame_buffer(width, height)
            except RuntimeError:
                self._blitter.close()
                self._blitter = None
                self._painter = FramePainter(rgba=True)
            else:
                self._painter.paint(glyphs, colours, width, height, out=buffer)
                self._blitter.put()
                self._dirty_redraw = False
                self._pump_gtk()
                return
        frame = self._painter.paint(glyphs, colours, w, h)
        if self._argb:
            self._image.set_from_pixbuf(pixbuf_of(straight_alpha(frame)))
        else:
            self._image.set_from_pixbuf(pixbuf_of(frame))
        self._image.queue_draw()
        self._dirty_redraw = False
        self._pump_gtk()

    def set_backdrop(self, alpha: float) -> None:
        """The dark layer under the art, from `eye.backdrop_opacity`; a running painter follows at once."""
        self._backdrop = min(1.0, max(0.0, float(alpha)))
        painter = getattr(self, "_painter", None)
        if painter is not None and hasattr(painter, "set_backdrop"):
            painter.set_backdrop(self._backdrop)

    def _choose_output(self) -> FramePainter:
        """Shared memory straight into the window when the server allows it
        (local X); otherwise a pixbuf through GTK, which copies the frame."""
        if self._argb:
            # A 32-bit window cannot take the depth-24 shared-memory path: the
            # frame goes through GTK as a cairo surface, alpha intact.
            self._blitter = None
            return FramePainter(rgba=False, transparent=True, backdrop=self._backdrop)
        try:
            depth = self._disp.create_resource_object("window", self._xid).get_geometry().depth
            self._blitter = ShmBlitter(self._xid, depth)
            return FramePainter(rgba=False)
        except Exception:  # noqa: BLE001 - any failure means the pixbuf path
            self._blitter = None
            return FramePainter(rgba=True)

    def visible(self) -> bool:
        self._pump()
        return (not self._gone and self._mapped and not self._hidden and not self._suppressed
                and self.target is not None and self._below_terminal())

    def _below_terminal(self) -> bool:
        """Is the eye directly beneath the terminal in the stacking order? Until
        it is (just mapped, restored, or the terminal was raised) nothing is
        shown, so the opaque eye can never cover the terminal's text."""
        stacking = self._stacking
        if not self._xid or self._xid not in stacking or self.window_id not in stacking:
            return False
        return stacking.index(self.window_id) - stacking.index(self._xid) == 1

    def alive(self) -> bool:
        self._pump()
        return not self._gone

    def size(self) -> tuple[int, int]:
        if self.target is None:
            return (80, 24)
        _x, _y, w, h = self.target
        return max(1, w // CELL_W), max(1, h // CELL_H)

    def close(self) -> None:
        blitter, self._blitter = self._blitter, None
        if blitter is not None:
            with contextlib.suppress(Exception):
                blitter.close()
        win, self._win = self._win, None
        if win is not None:
            with contextlib.suppress(Exception):
                win.destroy()
                self._pump_gtk()
        disp, self._disp = self._disp, None
        if disp is not None:
            with contextlib.suppress(Exception):
                disp.close()
        self._layout = None
        self._image = None
        self._painter = None
        self._xid = 0
        self._dirty_redraw = False
        self._shown = False

    # -- following the terminal ----------------------------------------------

    def handle(self, event: Any) -> None:
        from Xlib import X

        kind = event.type
        if kind == X.ConfigureNotify:
            self._on_terminal_moved(event)
        elif kind == X.UnmapNotify:
            self._mapped = False
        elif kind == X.MapNotify:
            self._mapped = True
            self._restack()
        elif kind == X.DestroyNotify:
            self._gone = True
        elif kind == X.PropertyNotify:
            atom = event.atom
            if atom == self._atoms.get("_NET_WM_STATE"):
                self._set_hidden(self._read_hidden())
            elif atom == self._atoms.get("_GTK_FRAME_EXTENTS"):
                self._extents = self._read_extents()
                geom = self._term.get_geometry()
                self._on_terminal_moved(_Geometry(geom.width, geom.height))
            elif atom == self._atoms.get("_NET_CLIENT_LIST_STACKING"):
                self._stacking = self._read_stacking()
                self._restack()
            elif atom == self._atoms.get("_NET_WM_DESKTOP"):
                self._follow_desktop()
        self._apply_visibility()

    def _on_terminal_moved(self, event: Any) -> None:
        """A ConfigureNotify (or a geometry) of the terminal: match it.

        A window manager's synthetic event carries root coordinates; a real one
        is relative to the parent, so then the origin is asked of the server."""
        if getattr(event, "send_event", False):
            x, y = event.x, event.y
        else:
            x, y = self._origin()
        left, right, top, bottom = self._extents
        prev = self.target
        target = (
            x + left,
            y + top,
            max(1, event.width - left - right),
            max(1, event.height - top - bottom),
        )
        self.target = target
        if self._win is not None and target != prev:
            tx, ty, tw, th = target
            if prev is None or (tx, ty) != prev[:2]:
                self._win.move(tx, ty)
                self._needs_gdk_flush = True
            if prev is None or (tw, th) != prev[2:]:
                self._win.resize(tw, th)
                self._dirty_redraw = True
                self._win.queue_draw()
                self._needs_gdk_flush = True
            self._restack()

    def _origin(self) -> tuple[int, int]:
        got = self._root.translate_coords(self._term, 0, 0)
        return got.x, got.y

    def _set_hidden(self, hidden: bool) -> None:
        self._hidden = hidden

    def _read_hidden(self) -> bool:
        state = _cardinals(self._term, self._atoms["_NET_WM_STATE"])
        return self._atoms["_NET_WM_STATE_HIDDEN"] in state

    def _read_stacking(self) -> list[int]:
        return _cardinals(self._root, self._atoms["_NET_CLIENT_LIST_STACKING"])

    def _read_extents(self) -> tuple[int, int, int, int]:
        got = _cardinals(self._term, self._atoms["_GTK_FRAME_EXTENTS"])
        return tuple(int(v) for v in got[:4]) if len(got) >= 4 else (0, 0, 0, 0)  # type: ignore[return-value]

    # -- the window ------------------------------------------------------------

    def _make_window(self) -> None:
        tk = _gtk()
        Gtk, Gdk = tk.Gtk, tk.Gdk  # type: ignore[union-attr]
        win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        win.set_title("faraday eye")
        win.set_decorated(False)
        win.set_skip_taskbar_hint(True)
        win.set_skip_pager_hint(True)
        win.set_accept_focus(False)
        win.set_focus_on_map(False)
        win.set_can_focus(False)
        # Normal-layer hint (with skip-taskbar/no-focus) keeps Mutter/GNOME from
        # isolating the eye above/apart from normal windows during focus switches.
        win.set_type_hint(Gdk.WindowTypeHint.NORMAL)
        r, g, b = (c / 255 for c in BACKGROUND)
        # With a compositor the window gets an alpha channel and paints nothing
        # but the glyphs, so a translucent terminal shows the owner's desktop
        # (plus the art), not a rectangle of the eye's own sky. Without one, or
        # with FARADAY_EYE_OPAQUE set, it keeps the opaque background.
        screen = win.get_screen()
        visual = screen.get_rgba_visual()
        css = Gtk.CssProvider()
        if visual is not None and screen.is_composited() and not os.environ.get("FARADAY_EYE_OPAQUE"):
            win.set_visual(visual)
            # Keep app_paintable=False so GTK clears the RGBA surface via
            # CAIRO_OPERATOR_SOURCE on move/resize/expose before painting children.
            win.set_app_paintable(False)
            self._argb = True
            css.load_from_data(b"window, layout, image { background: transparent; background-image: none; }")
            r = g = b = 0.0
        else:
            css.load_from_data(
                f"window, layout, image {{ background-color: rgb({BACKGROUND[0]}, {BACKGROUND[1]}, {BACKGROUND[2]}); "
                "background-image: none; }".encode("ascii")
            )
        alpha = 0.0 if self._argb else 1.0
        win.override_background_color(Gtk.StateFlags.NORMAL, Gdk.RGBA(r, g, b, alpha))
        # A Layout does not grow to its child, so a frame from before a shrink
        # never holds the window at the old size.
        layout = Gtk.Layout()
        layout.set_app_paintable(False)
        layout.override_background_color(Gtk.StateFlags.NORMAL, Gdk.RGBA(r, g, b, alpha))
        self._image = Gtk.Image()
        for widget in (win, layout, self._image):
            widget.get_style_context().add_provider(css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        layout.put(self._image, 0, 0)
        win.add(layout)
        layout.show_all()
        self._layout = layout
        win.connect("realize", self._on_realize)
        if self.target is not None:
            x, y, w, h = self.target
            win.move(x, y)
            win.set_default_size(w, h)
        self._win = win

    def _on_realize(self, win: Any) -> None:
        tk = _gtk()
        self._xid = tk.GdkX11.X11Window.get_xid(win.get_window())  # type: ignore[union-attr]
        if self._disp is not None and self._xid:
            with contextlib.suppress(Exception):
                from Xlib import X

                self._disp.create_resource_object("window", self._xid).change_attributes(
                    bit_gravity=X.ForgetGravity
                )
                if self._layout is not None and self._layout.get_bin_window() is not None:
                    bin_xid = tk.GdkX11.X11Window.get_xid(self._layout.get_bin_window())  # type: ignore[union-attr]
                    self._disp.create_resource_object("window", bin_xid).change_attributes(
                        bit_gravity=X.ForgetGravity
                    )

    def _pass_clicks_through(self) -> None:
        """An empty input shape (XShape): pointer events go to what is below."""
        if self._disp is None or not self._xid or not self._disp.has_extension("SHAPE"):
            return
        from Xlib import X
        from Xlib.ext import shape

        eye = self._disp.create_resource_object("window", self._xid)
        eye.shape_rectangles(shape.SO.Set, shape.SK.Input, X.Unsorted, 0, 0, [])
        self._disp.flush()

    def set_suppressed(self, suppressed: bool) -> None:
        """Temporarily withdraw the underlay window (e.g. while TUI bare mode is active)."""
        flag = bool(suppressed)
        if flag == self._suppressed:
            return
        self._suppressed = flag
        if flag:
            self._cloak(True)
        self._apply_visibility()

    def _apply_visibility(self) -> None:
        if self._win is None:
            return
        want = not self._gone and self._mapped and not self._hidden and not self._suppressed
        if want and not self._shown:
            if self.target is not None:
                x, y, w, h = self.target
                self._win.move(x, y)
                self._win.resize(w, h)
            self._win.realize()
            self._cloak(True)  # nothing is shown until the eye is under the terminal
            self._win.show()
            self._pump_gtk()
            self._pass_clicks_through()  # after the map: GDK resets the input shape on show
            self._shown = True
            self._follow_desktop()
            self._restack()
        elif not want and self._shown:
            self._win.hide()
            self._pump_gtk()
            self._shown = False
        if self._shown:
            self._cloak(not self._below_terminal())

    def _cloak(self, cloaked: bool) -> None:
        """Show nothing (an empty XShape bounding region) or the whole window.

        The window manager maps a new window on top of its layer and restacks
        it only later (and might ignore the request); while the eye is anywhere
        but directly under the terminal it is cloaked, so its opaque background
        never covers the terminal's text."""
        if cloaked == self._cloaked or self._disp is None or not self._xid:
            return
        if not self._disp.has_extension("SHAPE"):
            return
        from Xlib import X
        from Xlib.ext import shape

        eye = self._disp.create_resource_object("window", self._xid)
        if cloaked:
            eye.shape_rectangles(shape.SO.Set, shape.SK.Bounding, X.Unsorted, 0, 0, [])
        else:
            eye.shape_mask(shape.SO.Set, shape.SK.Bounding, 0, 0, X.NONE)
        # sync, not flush: GDK maps the window on its own connection, so the
        # server must have processed the empty shape before that map arrives.
        self._disp.sync()
        self._cloaked = cloaked
        if not cloaked and self._win is not None:
            self._dirty_redraw = True
            self._win.queue_draw()

    def _restack(self) -> None:
        """Ask the window manager to put the eye directly below the terminal,
        unless it already is (so stacking changes never loop).

        When another window sits between the eye and the terminal, many WMs
        (including Mutter/GNOME Shell) ignore ``Below <terminal>`` because the
        request is ambiguous against the intervening window; raising the eye
        ``Above`` the window immediately below the terminal in stacking order
        places it directly beneath the terminal instead."""
        if self._disp is None or not self._xid or not self._shown or self._below_terminal():
            return
        from Xlib import X
        from Xlib.protocol import event as xevent

        stacking = self._stacking
        target_win = self.window_id
        stack_mode = X.Below
        if target_win in stacking:
            term_idx = stacking.index(target_win)
            if term_idx > 0 and stacking[term_idx - 1] != self._xid:
                target_win = stacking[term_idx - 1]
                stack_mode = X.Above
        message = xevent.ClientMessage(
            window=self._xid,
            client_type=self._atoms["_NET_RESTACK_WINDOW"],
            data=(32, [_PAGER, target_win, stack_mode, 0, 0]),
        )
        self._root.send_event(
            message, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask
        )
        self._disp.flush()
        self._last_restack_at = time.monotonic()

    def _follow_desktop(self) -> None:
        """Keep the eye on the terminal's workspace."""
        if self._disp is None or not self._xid:
            return
        from Xlib import X
        from Xlib.protocol import event as xevent

        desk = _cardinals(self._term, self._atoms["_NET_WM_DESKTOP"])
        if not desk:
            return
        message = xevent.ClientMessage(
            window=self._xid,
            client_type=self._atoms["_NET_WM_DESKTOP"],
            data=(32, [desk[0], _PAGER, 0, 0, 0]),
        )
        self._root.send_event(
            message, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask
        )
        self._disp.flush()

    # -- events ----------------------------------------------------------------

    def fileno(self) -> int | None:
        """The X display socket file descriptor for event-driven waits."""
        if self._disp is None:
            return None
        try:
            fd = self._disp.fileno()
        except Exception:  # noqa: BLE001
            return None
        return int(fd) if isinstance(fd, int) and fd >= 0 else None

    def pump(self) -> bool:
        """Process pending X11/GTK events; return True if window geometry/visibility changed."""
        before = (self.target, self._cloaked)
        self._pump()
        changed = self._dirty_redraw or (self.target, self._cloaked) != before
        return changed

    def _pump(self) -> None:
        if self._disp is not None:
            try:
                from Xlib import X

                latest_configure: Any = None
                restack_needed = False
                visibility_dirty = False
                while self._disp.pending_events():
                    event = self._disp.next_event()
                    window = getattr(event, "window", None)
                    if window is None or window.id not in (self.window_id, self._root.id):
                        continue
                    kind = event.type
                    if kind == X.ConfigureNotify and window.id == self.window_id:
                        latest_configure = event
                        visibility_dirty = True
                        continue
                    if kind == X.PropertyNotify and event.atom == self._atoms.get("_NET_CLIENT_LIST_STACKING"):
                        self._stacking = self._read_stacking()
                        restack_needed = True
                        visibility_dirty = True
                        continue
                    self.handle(event)
                if latest_configure is not None:
                    self._on_terminal_moved(latest_configure)
                    visibility_dirty = True
                # If focus loss or a drag temporarily separated the eye from the
                # terminal and Mutter dropped or delayed an earlier restack, retry
                # periodically so the underlay recovers instead of staying paused.
                want = not self._gone and self._mapped and not self._hidden
                if self._shown and want and not self._below_terminal():
                    now = time.monotonic()
                    if (restack_needed and latest_configure is None) or (now - self._last_restack_at >= 0.12):
                        self._stacking = self._read_stacking()
                        self._restack()
                        visibility_dirty = True
                elif restack_needed and latest_configure is None:
                    self._restack()
                if visibility_dirty:
                    self._apply_visibility()
            except Exception:  # noqa: BLE001 - the server went away: so did the terminal
                self._gone = True
        self._pump_gtk()

    def _pump_gtk(self) -> None:
        gtk = _gtk()
        if gtk is None or self._win is None and not self._shown:
            return
        Gtk, Gdk = gtk.Gtk, gtk.Gdk
        ran = False
        for _ in range(100):  # bounded, so a busy loop never starves the frame
            if not Gtk.events_pending():
                break
            ran = True
            Gtk.main_iteration_do(False)
        if ran or self._needs_gdk_flush:
            self._needs_gdk_flush = False
            disp = Gdk.Display.get_default()
            if disp is not None:
                disp.flush()


class _Geometry:
    """The terminal's size as a ConfigureNotify-like object (origin asked separately)."""

    send_event = False

    def __init__(self, width: int, height: int) -> None:
        self.width, self.height = width, height


def create() -> X11Underlay:
    """The registry's factory: an underlay for this process's terminal window."""
    return X11Underlay(terminal_window())
