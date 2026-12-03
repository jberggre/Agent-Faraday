"""The conversation-first surface: transcript, live answer and tool cards."""
from __future__ import annotations

from typing import Any

from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.events import Resize
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import RichLog, Static

from ui.cli_hud.nebula_hud import MOODS, NebulaHUD

from .. import theme
from ..widgets.tool_card import ToolCard
from ..widgets.wallpaper import NEBULA_SHADE, _style

# The hero needs room: below these sizes every row goes to text.
HERO_MIN_WIDTH = 100
HERO_MIN_HEIGHT = 30
HERO_ROWS = 14
HERO_FPS = 8.0


class NebulaHero(Widget):
    """A small, distant Nebula above the invitation on an empty conversation.

    It is the same ASCII renderer as the art column, drawn at hero size through
    the console's tone curve so the words beside it stay the brightest thing on
    screen. It animates only while it is shown, and not at all with reduced
    motion.
    """

    DEFAULT_CSS = f"""
    NebulaHero {{
        width: 100%;
        height: {HERO_ROWS};
        background: {theme.INK};
    }}
    """

    def __init__(self, *, reduced_motion: bool = False, seed: int = 7, **kwargs) -> None:
        super().__init__(**kwargs)
        self.reduced_motion = bool(reduced_motion)
        self.seed = seed
        self.frames = 0
        self._hud: NebulaHUD | None = None
        self._rows: list[list[tuple]] = []
        self._timer = None
        self._mood = "idle"

    def on_mount(self) -> None:
        self._fit()
        if not self.reduced_motion:
            self._timer = self.set_interval(1.0 / HERO_FPS, self.advance)

    def on_resize(self, event: Resize) -> None:
        del event
        self._fit()

    def _fit(self) -> None:
        width = max(24, min(64, self.size.width or 64))
        if self._hud is not None and self._hud.width == width:
            return
        self._hud = NebulaHUD(width=width, height=HERO_ROWS, seed=self.seed, plain=True, show_keys=False, scale=0.62)
        self._hud.set_state(self._mood)
        self._hud.update(0.5)
        self._rows = self._hud.frame()
        self.refresh()

    def set_mood(self, mood: str) -> None:
        if mood not in MOODS:
            return
        self._mood = mood
        if self._hud is not None:
            self._hud.set_state(mood)

    def _shown(self) -> bool:
        """Displayed itself and inside views that are displayed too."""
        node = self
        while node is not None:
            if not getattr(node, "display", True):
                return False
            node = node.parent
        return True

    def advance(self) -> None:
        # A hidden view (another nav page is open) costs nothing.
        if self._hud is None or not self._shown():
            return
        self._hud.update(1.0 / HERO_FPS)
        self._rows = self._hud.frame()
        self.frames += 1
        self.refresh()

    def render_line(self, y: int) -> Strip:
        width = self.size.width
        if not (0 <= y < len(self._rows)) or width <= 0:
            return Strip.blank(width)
        row = self._rows[y]
        pad = max(0, (width - len(row)) // 2)
        rendered = row[: max(0, width - pad)]
        trail = max(0, width - pad - len(rendered))
        # Every segment carries a Style, even a blank one: Textual's monochrome
        # filter (NO_COLOR) reads segment.style.color and fails on None.
        blank = Style()
        segments = [Segment(" " * pad, blank)] if pad else []
        for glyph, colour in rendered:
            style = _style(colour, NEBULA_SHADE) if glyph != " " else None
            segments.append(Segment(glyph if style is not None else " ", style or blank))
        if trail:
            segments.append(Segment(" " * trail, blank))
        return Strip(segments, width).crop(0, width)


class ChatView(Vertical):
    """The only permanent working region in the default console."""

    def __init__(self, *args, reduced_motion: bool = False, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._reduced_motion = reduced_motion
        self._empty = True

    def compose(self) -> ComposeResult:
        # An empty transcript should read as an invitation, not as a failed
        # page with a void where messages belong.
        yield NebulaHero(reduced_motion=self._reduced_motion)
        yield Static("", id="empty-state")
        yield RichLog(id="transcript", wrap=True, markup=False, max_lines=4000)
        with VerticalScroll(id="live-wrap"):
            yield Static("", id="live")
        yield Vertical(id="tool-cards")

    def on_mount(self) -> None:
        self.query_one("#live-wrap").display = False
        self.query_one("#transcript").display = False
        self._place_hero()

    def on_resize(self, event: Resize) -> None:
        del event
        self._place_hero()

    def _place_hero(self) -> None:
        """Show the hero on an empty conversation with room to spare."""
        size = self.app.size
        roomy = size.width >= HERO_MIN_WIDTH and size.height >= HERO_MIN_HEIGHT
        # The eye underlay already paints the nebula across the whole window, so a
        # second small one above the invitation would only repeat it.
        eye = getattr(self.app, "_eye", None)
        live = getattr(self.app, "_underlay_live", None)
        underlay = bool(live()) if callable(live) else getattr(eye, "backend", "") == "underlay"
        self.query_one(NebulaHero).display = self._empty and roomy and not underlay

    def refresh_hero(self) -> None:
        """Re-decide whether the hero shows, after the eye backend is known."""
        self._place_hero()

    def set_mood(self, mood: str) -> None:
        self.query_one(NebulaHero).set_mood(mood)

    def set_empty_state(self, renderable: Text) -> None:
        self.query_one("#empty-state", Static).update(renderable)
        self.query_one("#empty-state").display = True
        self.query_one("#transcript").display = False
        self._empty = True
        self._place_hero()

    def _show_transcript(self) -> None:
        self.query_one("#empty-state").display = False
        self.query_one("#transcript").display = True
        self._empty = False
        self._place_hero()

    def write(self, renderable: Text) -> None:
        self._show_transcript()
        self.query_one("#transcript", RichLog).write(renderable)

    MAX_TOOL_CARDS = 40

    def clear(self) -> None:
        self.query_one("#transcript", RichLog).clear()
        self.query_one("#transcript").display = False
        for card in self.tool_cards():
            card.remove()
        self.query_one("#empty-state").display = True
        self._empty = True
        self._place_hero()

    def begin_live(self) -> None:
        self.query_one("#live-wrap").display = False
        self.query_one("#live", Static).update("")

    def set_live(self, text: str) -> None:
        wrapper = self.query_one("#live-wrap")
        wrapper.display = bool(text)
        if text:
            self.query_one("#live", Static).update(
                Text.assemble(("FARADAY  ", f"bold {theme.ACCENT}"), ("\n", ""), (text, theme.TEXT))
            )
            self.query_one("#live-wrap", VerticalScroll).scroll_end(animate=False)

    def hide_live(self) -> None:
        self.query_one("#live-wrap").display = False

    def add_tool_card(self, title: str, *, target: str = "", state: str = "running", detail: str = "") -> ToolCard:
        existing = self.tool_cards()
        while len(existing) >= self.MAX_TOOL_CARDS:
            existing.pop(0).remove()
        card = ToolCard(title, target=target, state=state, detail=detail)
        self.query_one("#tool-cards", Vertical).mount(card)
        return card

    def tool_cards(self) -> list[ToolCard]:
        return list(self.query_one("#tool-cards", Vertical).query(ToolCard))

    def write_history(self, transcript: list[dict[str, Any]]) -> None:
        for message in transcript:
            role = message.get("role")
            body = str(message.get("content") or "").strip()
            if role not in ("user", "assistant") or not body:
                continue
            label = "YOU  " if role == "user" else "FARADAY  "
            self.write(Text.assemble((label, f"bold {theme.ACCENT}"), (body, theme.TEXT)))
