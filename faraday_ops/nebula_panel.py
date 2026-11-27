"""The Nebula as a Textual widget.

The standalone HUD owns the eye: geometry, moods, captions and the clock. This
module only gives it a box in a Textual screen and keeps the clock moving. That
keeps one renderer for `ui/cli_hud/nebula_hud.py`, the TUI and the dashboard.
"""
from __future__ import annotations

from rich.text import Text
from textual.events import Resize
from textual.widgets import Static

from ui.cli_hud.nebula_hud import MOODS, NebulaHUD


class NebulaPanel(Static):
    """A live God's Eye Nebula that fits the space it is given."""

    DEFAULT_CSS = """
    NebulaPanel {
        height: 1fr;
        min-height: 9;
        background: #070B16;
        color: #DCE7F5;
        text-wrap: nowrap;
        overflow: hidden;
    }
    """

    # The art is cheap (about 6 ms for a 50x18 frame), but 12 fps leaves the
    # event loop and the conversation enough room on a laptop or a terminal
    # multiplexer. The HUD remains expressive at this cadence.
    FPS = 12.0

    def __init__(
        self,
        *,
        mood: str = "idle",
        show_keys: bool = False,
        seed: int = 7,
        **kwargs: object,
    ) -> None:
        super().__init__(**kwargs)
        self._mood = mood if mood in MOODS else "idle"
        self._show_keys = show_keys
        self._seed = seed
        self._hud: NebulaHUD | None = None
        self._paused = False
        self._timer = None

    def on_mount(self) -> None:
        self._rebuild(self.size.width, self.size.height)
        self._timer = self.set_interval(1.0 / self.FPS, self.advance)

    def on_resize(self, event: Resize) -> None:
        self._rebuild(event.size.width, event.size.height)

    def _rebuild(self, width: int, height: int) -> None:
        # The renderer adds a blank row, its title bar and the caption. The
        # widget's own height therefore describes everything except those.
        art_height = max(8, int(height or 18) - 3)
        art_width = max(24, int(width or 44))
        self._hud = NebulaHUD(
            width=art_width,
            height=art_height,
            seed=self._seed,
            plain=False,
            show_keys=self._show_keys,
        )
        self._hud.set_state(self._mood)
        self._paint()

    def _paint(self) -> None:
        if self._hud is None:
            return
        body = "\n".join(self._hud.render())
        self.update(Text.from_ansi(body, no_wrap=True))

    def advance(self) -> None:
        if self._paused or self._hud is None:
            return
        self._hud.update(1.0 / self.FPS)
        self._paint()

    def set_mood(self, mood: str) -> None:
        if mood not in MOODS:
            return
        self._mood = mood
        if self._hud is not None:
            self._hud.demo = False
            self._hud.set_state(mood)
            self._paint()

    def speak(self, line: str) -> None:
        """Type one short line in the caption, rippling the disk."""
        if self._hud is None:
            return
        self._mood = "speaking"
        self._hud.demo = False
        self._hud.speak(line)
        self._paint()

    def stream(self, line: str) -> None:
        """Show a response as it arrives; the HUD settles itself afterwards."""
        if self._hud is None:
            return
        self._mood = "speaking"
        self._hud.demo = False
        self._hud.stream(line)
        self._paint()

    def set_paused(self, paused: bool) -> None:
        self._paused = paused
