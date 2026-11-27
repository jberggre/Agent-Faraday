"""The console's art panel: Faraday's nebula, or Buddy, in its own column.

The picture is generated, not drawn by hand: one scene object renders a frame of
text cells at the size of the panel, and the panel is simply the window onto it.
Rendering it at panel size instead of filling the terminal is what makes it read
as something far away - a small galaxy turning in a tall field of stars, or a
little sun with a few embers around it - while the conversation keeps every cell
it needs.

Modes are the ones the web workbench already persists (`off`, `nebula`,
`buddy`), so the console and the browser agree on what is running underneath.
`off` is the default and costs nothing: no scene, no timer, no column.
"""

from __future__ import annotations

from rich.segment import Segment
from rich.style import Style
from textual.events import Resize
from textual.strip import Strip
from textual.widgets import Static

from ui.cli_hud.nebula_hud import MOODS as NEBULA_MOODS
from ui.cli_hud.nebula_hud import NebulaHUD
from ui.cli_hud.buddy_hud import BuddyScene

MODES = ("off", "nebula", "buddy")
WALLPAPER_FPS = 10.0
# Art is scaled toward the body before it is drawn, so the text stays the
# brightest thing on screen. A straight scale cannot do that here: the nebula is
# mostly faint gas, so dimming it to keep the bright core below the text left the
# whole picture near-black on a real terminal. Each face gets its own curve: the
# nebula is lifted because everything but the ring is faint, Buddy is a solid
# sun that only needs its top end held below the text. Measured from the actual
# escape stream in tests/test_art_visibility.py and faraday_ops/tui/art_preview.py.
# (dim, gamma, luminance ceiling). The ceiling is different per face because a
# 256-colour terminal rounds the colour up: Buddy's white core must sit low
# enough that the rounded value still stays below the text.
NEBULA_SHADE = (1.2, 0.78, 0.5)
BUDDY_SHADE = (0.95, 0.55, 0.52)
ART_DIM = NEBULA_SHADE[0]
ART_CEILING = NEBULA_SHADE[2]
# Buddy does not have every nebula mood; the review face is its coding face.
BUDDY_ALIASES = {"verifying_code": "coding"}
# Three widths keep the conversation usable: a full column, a narrower one, and
# nothing at all on a small terminal.
PANEL_WIDE = 36
PANEL_MID = 30
PANEL_MIN_WIDTH = 100
# A column is narrower than a terminal, so the camera opens up a little: the
# arms have to read at 28 cells without the disc touching the panel edge.
PANEL_GALAXY_SCALE = 0.78

_STYLES: dict[tuple, Style] = {}


def _luminance(colour: tuple[int, int, int]) -> float:
    def channel(value: int) -> float:
        srgb = value / 255
        return srgb / 12.92 if srgb <= 0.03928 else ((srgb + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(colour[0]) + 0.7152 * channel(colour[1]) + 0.0722 * channel(colour[2])


def _dim(
    rgb: tuple[int, int, int],
    dim: float,
    gamma: float = NEBULA_SHADE[1],
    ceiling: float = NEBULA_SHADE[2],
) -> tuple[int, int, int]:
    """Tone-curve, dim, quantise, then hold the result under the text's glare."""

    def shade(value: int) -> int:
        lifted = 255.0 * (value / 255.0) ** gamma
        return max(0, min(255, int(lifted * dim))) // 8 * 8

    red, green, blue = shade(rgb[0]), shade(rgb[1]), shade(rgb[2])
    while _luminance((red, green, blue)) > ceiling and max(red, green, blue) > 8:
        red, green, blue = (int(value * 0.94) // 8 * 8 for value in (red, green, blue))
    return (red, green, blue)


def _style(
    rgb: tuple[int, int, int],
    shade: tuple[float, float, float] = NEBULA_SHADE,
    bg: tuple[int, int, int] | None = None,
) -> Style | None:
    """One shaped colour pair, cached by the values that reach the screen.

    A frame is a few thousand cells and most of them repeat the same colours, so
    the style is built once per distinct shaped pair. A half-block cell carries
    a background too; a cell whose shaped colours are both black is sky and
    returns None, so it paints as an empty cell rather than a black glyph.
    """
    fore = _dim(rgb, *shade)
    back = _dim(bg, *shade) if bg is not None else None
    if back is not None and max(fore) == 0 and max(back) == 0:
        return None
    key = (fore, back)
    style = _STYLES.get(key)
    if style is None:
        style = Style(
            color=f"#{fore[0]:02x}{fore[1]:02x}{fore[2]:02x}",
            bgcolor=None if back is None else f"#{back[0]:02x}{back[1]:02x}{back[2]:02x}",
        )
        _STYLES[key] = style
    return style


class WallpaperScene:
    """One animated picture of a fixed size, as (glyph, rgb) cells.

    The scene owns the clock and the renderer, not the widget. That keeps the
    panel a thin window: sizing it, switching mode and advancing a frame are the
    only things the widget has to do.
    """

    FPS = WALLPAPER_FPS

    def __init__(
        self,
        mode: str = "off",
        *,
        seed: int = 7,
        reduced_motion: bool = False,
    ) -> None:
        self.mode = mode if mode in MODES else "off"
        self.seed = seed
        self.reduced_motion = bool(reduced_motion)
        # What the session is doing; the console's mood watch owns this value,
        # the scene only knows how to draw it. Listening until told otherwise.
        self.mood = "listening"
        self.frames = 0
        self._size = (0, 0)
        self._nebula: NebulaHUD | None = None
        self._buddy: BuddyScene | None = None
        self._rows: list[list[tuple]] = []

    @property
    def active(self) -> bool:
        return self.mode != "off"

    @property
    def size(self) -> tuple[int, int]:
        return self._size

    @property
    def shade(self) -> tuple[float, float, float]:
        """The tone curve this face is drawn through: (dim, gamma, ceiling)."""
        return BUDDY_SHADE if self.mode == "buddy" else NEBULA_SHADE

    def resize(self, width: int, height: int) -> None:
        width = max(12, int(width))
        height = max(8, int(height))
        if (width, height) == self._size and self._nebula is not None:
            return
        self._nebula = NebulaHUD(
            width=width,
            height=height,
            seed=self.seed,
            plain=True,
            show_keys=False,
            scale=PANEL_GALAXY_SCALE,
        )
        self._buddy = BuddyScene(width=width, height=height, seed=self.seed)
        self._size = (width, height)
        for scene in (self._nebula, self._buddy):
            if scene is not None:
                self._set_scene_state(scene, self.mood)
        self._frame()

    @staticmethod
    def _set_scene_state(scene: object, mood: str) -> None:
        """Both faces accept most moods; a missing one keeps its last face."""
        name = BUDDY_ALIASES.get(mood, mood)
        try:
            scene.set_state(name)  # type: ignore[attr-defined]
        except KeyError:
            return

    def set_mood(self, mood: str) -> str:
        """Apply the session's expression to whichever face is built.

        The mood is stored even when the column is off, so turning the backdrop
        on shows the turn that is actually running rather than a fresh idle eye.
        """
        if mood not in NEBULA_MOODS:
            return self.mood
        self.mood = mood
        for scene in (self._nebula, self._buddy):
            if scene is not None:
                self._set_scene_state(scene, mood)
        if self.active:
            self._frame()
        return self.mood

    def set_mode(self, mode: str) -> str:
        self.mode = mode if mode in MODES else "off"
        self._frame()
        return self.mode

    def advance(self, dt: float = 1.0 / WALLPAPER_FPS) -> None:
        if not self.active or self.reduced_motion:
            return
        self.frames += 1
        if self.mode == "nebula" and self._nebula is not None:
            self._nebula.update(dt)
        elif self.mode == "buddy" and self._buddy is not None:
            self._buddy.update(dt)
        self._frame()

    def _frame(self) -> None:
        if self.mode == "nebula" and self._nebula is not None:
            self._rows = self._nebula.frame()
        elif self.mode == "buddy" and self._buddy is not None:
            self._rows = self._buddy.frame()
        else:
            self._rows = []

    def row(self, y: int) -> list[tuple]:
        if not (0 <= y < len(self._rows)):
            return []
        return self._rows[y]

    def strip(self, y: int, width: int) -> Strip:
        """One panel row, ready to paint. Cells outside the picture stay blank."""
        row = self.row(y)
        if width <= 0:
            return Strip.blank(0)
        segments: list[Segment] = []
        run: list[str] = []
        run_style: Style | None = None
        for index in range(width):
            cell = row[index] if index < len(row) else (" ", (0, 0, 0))
            glyph = cell[0]
            bg = cell[2] if len(cell) > 2 else None
            style = _style(cell[1], self.shade, bg) if glyph != " " else None
            if style is None:
                glyph = " "
            if style != run_style and run:
                segments.append(Segment("".join(run), run_style))
                run = []
            run_style = style
            run.append(glyph)
        if run:
            segments.append(Segment("".join(run), run_style))
        # Blank runs get an empty Style rather than None, so Textual's monochrome
        # filter (NO_COLOR) can read them.
        segments = [seg if seg.style is not None else Segment(seg.text, Style()) for seg in segments]
        return Strip(segments, width)


class WallpaperPanel(Static):
    """The art column. Hidden when the mode is off, so the layout never shifts."""

    FPS = WALLPAPER_FPS

    def __init__(
        self,
        *,
        mode: str = "off",
        reduced_motion: bool = False,
        seed: int = 7,
        **kwargs: object,
    ) -> None:
        super().__init__("", **kwargs)
        self.scene = WallpaperScene(mode, seed=seed, reduced_motion=reduced_motion)
        self.mode = self.scene.mode
        self.display = self.scene.active

    def on_mount(self) -> None:
        self._fit()

    def on_resize(self, event: Resize) -> None:
        del event
        self._fit()

    def _fit(self) -> None:
        width = self.size.width or PANEL_WIDE
        height = self.size.height or 24
        self.scene.resize(width, height)
        self.refresh()

    def fit_to_region(self) -> None:
        """Re-measure after the shell changed the column's width.

        A widget's `size` is content size and only updates on the next layout;
        asking the scene to rebuild now keeps a resize from showing one frame at
        the old geometry.
        """
        self._fit()

    def render_line(self, y: int) -> Strip:
        # The panel is the picture: no text of its own, so every cell it paints
        # is art. Gaps keep the panel's background and read as empty sky.
        return self.scene.strip(y, self.size.width)

    def set_mood(self, mood: str) -> str:
        """The console's expression; see `WallpaperScene.set_mood`."""
        mood = self.scene.set_mood(mood)
        if self.scene.active:
            self.refresh()
        return mood

    def set_mode(self, mode: str) -> str:
        self.mode = self.scene.set_mode(mode)
        self.display = self.scene.active
        if self.scene.active:
            self._fit()
        self.refresh()
        return self.mode

    def advance(self) -> None:
        if not self.scene.active:
            return
        self.scene.advance()
        self.refresh()

    @property
    def frames(self) -> int:
        return self.scene.frames


# The module kept its path and its modes, so the persisted preference names did
# not move when the four-row band became a column.
Wallpaper = WallpaperPanel
