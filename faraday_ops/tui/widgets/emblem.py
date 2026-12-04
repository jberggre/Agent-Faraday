"""A small cycling ASCII emblem for the console header."""

from __future__ import annotations

from rich.console import RenderResult
from rich.text import Text
from textual.widgets import Static

from ..theme import ACCENT, VIOLET, WARNING

EMBLEMS = ("nebula", "buddy", "vesper")

# Each emblem is 3-5 lines, at most 12 columns wide, plain printable ASCII:
# God's Eye (Nebula), the little guy (Buddy), and the owl (Vesper).
_ART: dict[str, list[str]] = {
    "nebula": [
        "   .-=-.   ",
        " .' (O) '. ",
        "   '-=-'   ",
    ],
    "buddy": [
        "   (o_o)   ",
        "   /| |\\   ",
        "    / \\    ",
    ],
    "vesper": [
        "   /\\_/\\   ",
        "  ( o.o )  ",
        "  /|   |\\  ",
        '    " "    ',
    ],
}


def emblem_frame(name: str) -> list[str]:
    """Return the ASCII art for *name*, falling back to 'nebula'."""
    return _ART.get(name, _ART["nebula"])


_COLOURS = {
    "nebula": ACCENT,
    "buddy": WARNING,
    "vesper": VIOLET,
}


class EmblemWidget(Static):
    """A compact widget beside the header that cycles through the three persona emblems."""

    INTERVAL = 6.0

    def __init__(self, *, reduced_motion: bool = False, **kwargs: object) -> None:
        super().__init__("", **kwargs)
        self._reduced_motion = bool(reduced_motion)
        self._index = 0
        self.timer_running = False
        self._timer = None

    @property
    def current(self) -> str:
        return EMBLEMS[self._index]

    def set_reduced_motion(self, reduced_motion: bool) -> None:
        self._reduced_motion = bool(reduced_motion)
        if self._reduced_motion and self._timer is not None:
            self._timer.stop()
            self._timer = None
            self.timer_running = False
        elif not self._reduced_motion and self._timer is None and self.is_mounted:
            self._timer = self.set_interval(self.INTERVAL, self.advance)
            self.timer_running = True
        self.refresh()

    def advance(self) -> None:
        if self._reduced_motion:
            return
        self._index = (self._index + 1) % len(EMBLEMS)
        self.refresh()

    def select(self, name: str) -> str:
        """Select *name* directly (for previews and tests), falling back to the first emblem."""
        self._index = EMBLEMS.index(name) if name in EMBLEMS else 0
        self.refresh()
        return self.current

    def on_mount(self) -> None:
        if not self._reduced_motion:
            self._timer = self.set_interval(self.INTERVAL, self.advance)
            self.timer_running = True
        self.refresh()

    def get_content_height(self, container: object, viewport: object, width: int) -> int:
        return len(emblem_frame(self.current))

    def render(self) -> RenderResult:
        name = self.current
        lines = emblem_frame(name)
        colour = _COLOURS.get(name, ACCENT)
        return Text("\n".join(lines), style=colour, justify="left")
