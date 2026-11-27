"""A compact, low-contrast God's Eye band for wallpaper mode.

The full standalone renderer remains the source of the picture. This module
reuses it with a capped viewport and strips the title/caption rows so the
wallpaper can never take over the conversation.
"""
from __future__ import annotations

from rich.text import Text
from textual.events import Resize
from textual.widgets import Static

from ui.cli_hud.nebula_hud import MOODS, NebulaHUD

MAX_FPS = 12.0
MAX_ROWS = 4


class NebulaBand(Static):
    """A four-row eye. Animation stops with the widget, not with a global loop."""

    FPS = MAX_FPS

    def __init__(self, *, mood: str = "idle", seed: int = 7, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self._mood = mood if mood in MOODS else "idle"
        self._seed = seed
        self._hud: NebulaHUD | None = None
        self._timer = None
        self._paused = False
        self.frames = 0

    def on_mount(self) -> None:
        self._rebuild()
        self._timer = self.set_interval(1.0 / self.FPS, self.advance)
        self._paint()

    def on_unmount(self) -> None:
        timer = self._timer
        self._timer = None
        if timer is not None:
            timer.stop()

    def on_resize(self, event: Resize) -> None:
        del event
        self._rebuild()
        self._paint()

    def _rebuild(self) -> None:
        width = max(24, min(160, self.size.width or 78))
        # The standalone HUD needs at least eight art rows. Render a full eye
        # and keep only its central rows for a true four-row band.
        self._hud = NebulaHUD(width=width, height=8, seed=self._seed, plain=True, show_keys=False)
        self._hud.set_state(self._mood)

    def _paint(self) -> None:
        if self._hud is None:
            return
        lines = self._hud.render()[:8]
        start = max(0, (len(lines) - MAX_ROWS) // 2)
        body = "\n".join(lines[start : start + MAX_ROWS])
        self.update(Text(body, style="#1B3150"))

    def advance(self) -> None:
        if self._paused or self._hud is None or self._timer is None:
            return
        self._hud.update(1.0 / self.FPS)
        self.frames += 1
        self._paint()

    def set_mood(self, mood: str) -> None:
        try:
            self._hud.set_state(mood) if self._hud else None
        except KeyError:
            return
        self._mood = mood
        self._paint()

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)
