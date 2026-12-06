"""A small cycling ASCII emblem for the console header."""

from __future__ import annotations

from rich.console import RenderResult
from rich.text import Text
from textual.widgets import Static

from ..theme import ACCENT, BRANCH, EMBER, EYE_BLUE, EYE_ORANGE, VIOLET, WARNING

EMBLEMS = ("nebula", "sparky", "vesper")

# Each emblem is 3-5 lines, at most 12 columns wide.
# God's Eye (Nebula), Sparky the waving face, and the owl (Vesper).
_ART: dict[str, list[str]] = {
    "nebula": [
        "   .-=-.   ",
        " .' (O) '. ",
        "   '-=-'   ",
    ],
    "sparky": [
        "  .-=~=-.  ",
        " („• ֊ •„)੭",
        "  '-=~=-'  ",
    ],
    "vesper": [
        "    ,_,    ",
        "   (O,O)   ",
        "   (   )   ",
        '  --"-"--  ',
    ],
}

# Colour mask: same shape as art, each char maps to a Rich style name.
# b=EYE_BLUE, o=EYE_ORANGE, y=WARNING, v=VIOLET, e=EMBER, d=BRANCH, space=no style.
_MASK: dict[str, list[str]] = {
    "nebula": [
        "   bbbbb   ",
        " bb ooo bb ",
        "   bbbbb   ",
    ],
    "sparky": [
        "  bbbbbbb  ",
        " beo o oebo",
        "  bbbbbbb  ",
    ],
    "vesper": [
        "    vvv    ",
        "   voyov   ",
        "   v   v   ",
        "  ddvdvdd  ",
    ],
}

# Idle animation frames: each entry is a list of (lines, mask, seconds).
# The first frame of each loop is exactly the E2 still art.
_FRAMES: dict[str, list[tuple[list[str], list[str], float]]] = {
    "nebula": [
        # center — God's Eye looking straight
        (
            ["   .-=-.   ", " .' (O) '. ", "   '-=-'   "],
            ["   bbbbb   ", " bb ooo bb ", "   bbbbb   "],
            3.0,
        ),
        # left — eye looks left
        (
            ["   .-=-.   ", " .'(O)  '. ", "   '-=-'   "],
            ["   bbbbb   ", " bbooo  bb ", "   bbbbb   "],
            1.0,
        ),
        # center again
        (
            ["   .-=-.   ", " .' (O) '. ", "   '-=-'   "],
            ["   bbbbb   ", " bb ooo bb ", "   bbbbb   "],
            0.6,
        ),
        # right — eye looks right
        (
            ["   .-=-.   ", " .'  (O)'. ", "   '-=-'   "],
            ["   bbbbb   ", " bb  ooobb ", "   bbbbb   "],
            1.0,
        ),
    ],
    "sparky": [
        # up — hand raised (U+0A6D ੭)
        (
            ["  .-=~=-.  ", " („• ֊ •„)੭", "  '-=~=-'  "],
            ["  bbbbbbb  ", " beo o oebo", "  bbbbbbb  "],
            2.5,
        ),
        # tilt — hand tilted (U+FF89 ノ)
        (
            ["  .-=~=-.  ", " („• ֊ •„)ﾉ", "  '-=~=-'  "],
            ["  bbbbbbb  ", " beo o oebo", "  bbbbbbb  "],
            0.35,
        ),
        # up again
        (
            ["  .-=~=-.  ", " („• ֊ •„)੭", "  '-=~=-'  "],
            ["  bbbbbbb  ", " beo o oebo", "  bbbbbbb  "],
            0.35,
        ),
        # tilt again
        (
            ["  .-=~=-.  ", " („• ֊ •„)ﾉ", "  '-=~=-'  "],
            ["  bbbbbbb  ", " beo o oebo", "  bbbbbbb  "],
            0.35,
        ),
        # up again
        (
            ["  .-=~=-.  ", " („• ֊ •„)੭", "  '-=~=-'  "],
            ["  bbbbbbb  ", " beo o oebo", "  bbbbbbb  "],
            0.35,
        ),
    ],
    "vesper": [
        # center — head straight
        (
            ["    ,_,    ", "   (O,O)   ", "   (   )   ", '  --"-"--  '],
            ["    vvv    ", "   voyov   ", "   v   v   ", "  ddvdvdd  "],
            3.0,
        ),
        # left — head turns left
        (
            ["   ,_,     ", "  (O,O)    ", "   (   )   ", '  --"-"--  '],
            ["   vvv     ", "  voyov    ", "   v   v   ", "  ddvdvdd  "],
            1.2,
        ),
        # center again
        (
            ["    ,_,    ", "   (O,O)   ", "   (   )   ", '  --"-"--  '],
            ["    vvv    ", "   voyov   ", "   v   v   ", "  ddvdvdd  "],
            0.5,
        ),
        # right — head turns right
        (
            ["     ,_,   ", "    (O,O)  ", "   (   )   ", '  --"-"--  '],
            ["     vvv   ", "    voyov  ", "   v   v   ", "  ddvdvdd  "],
            1.2,
        ),
    ],
}

_STYLE_MAP = {
    "b": EYE_BLUE,
    "o": EYE_ORANGE,
    "y": WARNING,
    "v": VIOLET,
    "e": EMBER,
    "d": BRANCH,
}


def emblem_frame(name: str) -> list[str]:
    """Return the ASCII art for *name*, falling back to 'nebula'.

    For backwards compatibility this always returns the first frame's lines
    (the E2 still art), so existing callers are unaffected.
    """
    frames = _FRAMES.get(name, _FRAMES["nebula"])
    return frames[0][0]


def emblem_mask(name: str) -> list[str]:
    """Return the colour mask for *name*, falling back to nebula's mask."""
    frames = _FRAMES.get(name, _FRAMES["nebula"])
    return frames[0][1]


def emblem_frames(name: str) -> list[tuple[list[str], list[str], float]]:
    """Return the full idle-animation frame list for *name*."""
    return _FRAMES.get(name, _FRAMES["nebula"])


def render_emblem(name: str, frame_index: int = 0) -> Text:
    """Render *name* as a coloured Rich Text using its mask.

    When *frame_index* is given (>= 0), use that frame from the idle loop;
    otherwise use the first frame (the E2 still art).
    """
    frames = _FRAMES.get(name, _FRAMES["nebula"])
    if frame_index < 0 or frame_index >= len(frames):
        frame_index = 0
    art_lines, mask_lines = frames[frame_index][0], frames[frame_index][1]
    parts: list[tuple[str, str | None]] = []  # (text, style_or_None)

    for row_idx, (art_line, mask_line) in enumerate(zip(art_lines, mask_lines)):
        if row_idx > 0:
            parts.append(("\n", None))
        for ch_art, ch_mask in zip(art_line, mask_line):
            if ch_mask == " ":
                parts.append((ch_art, None))
            else:
                style = _STYLE_MAP.get(ch_mask)
                parts.append((ch_art, style))

    # Build the Text with per-character styles and explicit newlines so Rich
    # never word-wraps or trims leading spaces on rows 1..N.
    result = Text(no_wrap=True)
    for text, style in parts:
        if style is not None:
            result.append(text, style=style)
        else:
            result.append(text)
    return result


_COLOURS = {
    "nebula": ACCENT,
    "sparky": WARNING,
    "vesper": VIOLET,
}


class EmblemWidget(Static):
    """A compact widget beside the header that cycles through the three persona emblems.

    Each emblem has an idle animation loop.  The first frame of each loop is
    exactly the E2 still art so existing callers and tests remain valid.

    *reduced_motion* disables the frame timer; the widget always shows frame 0.
    """

    def __init__(self, *, reduced_motion: bool = False, **kwargs: object) -> None:
        super().__init__("", **kwargs)
        self._reduced_motion = bool(reduced_motion)
        self._emblem_index = 0
        self._frame_index = 0
        self.timer_running = False
        self._timer = None
        self._mounted = False

    def on_mount(self) -> None:
        self._mounted = True
        self._restart_loop()

    def _restart_loop(self) -> None:
        """Start the current emblem's loop at frame 0 (no timer under reduced motion)."""
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        self._frame_index = 0
        self.timer_running = False
        if self._reduced_motion or not self._mounted:
            return
        self.timer_running = True
        self._schedule_next()

    def _schedule_next(self) -> None:
        seconds = emblem_frames(self.current)[self._frame_index][2]
        self._timer = self.set_timer(seconds, self._on_frame_timer)

    def _on_frame_timer(self) -> None:
        if not self.timer_running:
            return
        self.step_frame()
        self._schedule_next()

    @property
    def current(self) -> str:
        return EMBLEMS[self._emblem_index]

    def set_reduced_motion(self, reduced_motion: bool) -> None:
        """Enable or disable the idle animation timer."""
        self._reduced_motion = bool(reduced_motion)
        self._restart_loop()
        self.refresh(layout=True)

    def advance(self) -> None:
        """Cycle to the next emblem (legacy behaviour)."""
        self._emblem_index = (self._emblem_index + 1) % len(EMBLEMS)
        self._restart_loop()
        self.refresh(layout=True)

    def select(self, name: str) -> str:
        """Select *name* directly (for previews and tests), falling back to the first emblem."""
        self._emblem_index = EMBLEMS.index(name) if name in EMBLEMS else 0
        self._restart_loop()
        self.refresh(layout=True)
        return self.current

    def get_content_height(self, container: object, viewport: object, width: int) -> int:
        return len(emblem_frame(self.current))

    def _render_current_frame(self) -> Text:
        name = self.current
        if self._reduced_motion or not self.timer_running:
            frame_index = 0
        else:
            frames = emblem_frames(name)
            frame_index = self._frame_index % len(frames)
        return render_emblem(name, frame_index)

    def step_frame(self) -> None:
        """Advance the idle animation by one frame (for tests)."""
        if self._reduced_motion or not self.timer_running:
            return
        frames = emblem_frames(self.current)
        self._frame_index = (self._frame_index + 1) % len(frames)
        self.refresh()

    def render(self) -> RenderResult:
        return self._render_current_frame()
