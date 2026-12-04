"""The conversation-first surface: transcript, live answer and tool cards."""
from __future__ import annotations

from typing import Any

from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.events import Resize
from textual.geometry import Size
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
BARE_ROWS = 7
BARE_FPS = 6.0
_BARE_COMPACT_MIN_WIDTH = 73
_BARE_EYE_WIDTH = 32
_BARE_IRIS_COLS = range(11, 22)
_BARE_BLUE_ICE = theme.ACCENT_LIGHT
_BARE_BLUE_CYAN = theme.ACCENT
_BARE_BLUE_ELECTRIC = "#3B9EFF"
_BARE_BLUE_COBALT = "#3385FF"
_BARE_ORANGE_GOLD = theme.WARNING
_BARE_ORANGE_EMBER = theme.EMBER
_BARE_ORANGE_HOT = "#FF7A1A"
_BARE_ORANGE_DEEP = "#FF5500"
_BARE_WORDMARK: tuple[str, ...] = (
    r" ___   _   ___    _   ___    _  __   __",
    r"| __| /_\ | _ \  /_\ |   \  /_\ \ \ / /",
    r"| _| / _ \|   / / _ \| |) |/ _ \ \ V / ",
    r"|_| /_/ \_\_|_\/_/ \_\___//_/ \_\ |_|  ",
)
_BARE_WORDMARK_COLORS: tuple[str, ...] = (
    _BARE_BLUE_ICE,
    _BARE_BLUE_ELECTRIC,
    _BARE_ORANGE_EMBER,
    _BARE_ORANGE_HOT,
)
_BARE_FRAMES: tuple[tuple[str, ...], ...] = (
    (
        r"     .  *  _.-=====-._  +  .    ",
        r"  *  _.--=/  .*oOo*.  \=--._  + ",
        r" <~~=(   (  ( ( @ ) )  )   )=~~>",
        r"  +  `--=\  `*oOo*`  /=--`  *   ",
        r"     `  .  `-=====-`  .  *      ",
        r"   ~  `   .    *    .   `  ~    ",
    ),
    (
        r"     +  .  _.-=====-._  *  .    ",
        r"  +  _.--=/ .*oOo*.   \=--._  * ",
        r" *~-=(   ( ( ( @ ) )   )   )=-~*",
        r"  *  `--=\ `*oOo*`   /=--`  +   ",
        r"     .  `  `-=====-`  *  .      ",
        r"    ~  `   .  *  .   `  ~       ",
    ),
    (
        r"     *  +  _.-=====-._  *  +    ",
        r"  *  _.--=/  .*OOO*.  \=--._  * ",
        r" <<<=(   ( *( ( O ) )* )   )=>>>",
        r"  *  `--=\  `*OOO*`  /=--`  *   ",
        r"     +  *  `-=====-`  +  *      ",
        r"   ~  +  `  .  *  .  `  +  ~    ",
    ),
    (
        r"     .  *  _.-=====-._  +  .    ",
        r"  *  _.--=/   .*oOo*. \=--._  + ",
        r" +~~=(   (   ( ( @ ) ) )   )=~~+",
        r"  .  `--=\   `*oOo*` /=--`  *   ",
        r"     *  .  `-=====-`  .  +      ",
        r"       ~  `   .  *  .   `  ~    ",
    ),
    (
        r"     *  .  _.-=====-._  *  .    ",
        r"  +  _.--=/  .*oOo*.  \=--._  * ",
        r" <<~=(   (  *( (@) )*  )   )=~>>",
        r"  *  `--=\  `*oOo*`  /=--`  +   ",
        r"     .  +  `-=====-`  *  .      ",
        r"  ~   `  .   *   *   .  `   ~   ",
    ),
    (
        r"     .  +  _.-=====-._  .  *    ",
        r"  .  _.--=/  .~*~*~.  \=--._  . ",
        r" .--=(   (   -(===)-   )   )=--.",
        r"  `  `--=\  `.~*~*~.` /=--`  `  ",
        r"     `  .  `-=====-`  .  `      ",
        r"     ~   `   .   .   `   ~      ",
    ),
)
_BARE_SLEEPING_EYE: tuple[str, ...] = (
    r"     .  .  _.-=====-._  .  .    ",
    r"  .  _.--=/  . . . .  \=--._  . ",
    r" .--=(   (   -( - )-   )   )=--.",
    r"  `  `--=\  ` . . . `  /=--`  ` ",
    r"     `  .  `-=====-`  .  `      ",
    r"   .     `   .   .   `     .    ",
)
_BARE_THERMAL_EYE: tuple[str, ...] = (
    r"     !  *  _.-=====-._  *  !    ",
    r"  *  _.--=/  !*!*!*!  \=--._  * ",
    r" <<<=(   ( *( ( ! ) )* )   )=>>>",
    r"  *  `--=\  `!*!*!*`  /=--`  *  ",
    r"     !  *  `-=====-`  *  !      ",
    r"   ~  !   *   !   *   !  ~      ",
)


def _bare_eye_style(row_idx: int, col: int, ch: str, mood: str) -> Style:
    """Color one glyph of the bare cosmic eye in blue and orange tones."""
    if ch == " ":
        return Style()
    if mood == "sleeping":
        if ch in (".", "`"):
            return Style(color=_BARE_BLUE_COBALT)
        if ch in ("-", "(", ")"):
            return Style(color=theme.MUTED)
        return Style(color=_BARE_BLUE_ELECTRIC)
    in_iris = 1 <= row_idx <= 3 and col in _BARE_IRIS_COLS
    if in_iris:
        if ch in ("@", "O", "!"):
            return Style(color=_BARE_ORANGE_GOLD, bold=True)
        if ch in ("o", "*"):
            return Style(color=_BARE_ORANGE_HOT, bold=True)
        if ch in ("+", "="):
            return Style(color=_BARE_ORANGE_EMBER, bold=True)
        if ch in ("(", ")"):
            return Style(color=_BARE_BLUE_CYAN, bold=True)
        return Style(color=_BARE_BLUE_ICE)
    if ch in ("<", ">", "*", "!"):
        color = _BARE_ORANGE_GOLD if mood == "thermal_alert" and ch == "!" else _BARE_ORANGE_HOT
        return Style(color=color, bold=True)
    if ch == "+":
        return Style(color=_BARE_ORANGE_EMBER, bold=True)
    if ch in ("/", "\\", "(", ")"):
        return Style(color=_BARE_BLUE_CYAN, bold=True)
    if ch == "~":
        return Style(color=_BARE_BLUE_COBALT)
    if ch in (".", "`"):
        return Style(color=_BARE_BLUE_ICE)
    lid_color = _BARE_ORANGE_DEEP if mood == "thermal_alert" and ch == "=" else _BARE_BLUE_ELECTRIC
    return Style(color=lid_color)


def _bare_eye_segments(row_idx: int, row: str, mood: str) -> list[Segment]:
    """Build coalesced Rich segments for a single row of the bare cosmic eye."""
    text = row.ljust(_BARE_EYE_WIDTH)[:_BARE_EYE_WIDTH]
    segments: list[Segment] = []
    cur_style: Style | None = None
    buf: list[str] = []
    for col, ch in enumerate(text):
        style = _bare_eye_style(row_idx, col, ch, mood)
        if cur_style == style:
            buf.append(ch)
        else:
            if buf and cur_style is not None:
                segments.append(Segment("".join(buf), cur_style))
            cur_style = style
            buf = [ch]
    if buf and cur_style is not None:
        segments.append(Segment("".join(buf), cur_style))
    return segments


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


class TranscriptLog(RichLog):
    """Scrollable conversation log with an optional bare-mode header that scrolls away."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._bare_active = False
        self._bare_subtitle = ""
        self._bare_mood = "idle"
        self._bare_frame = 0

    @property
    def bare_header_active(self) -> bool:
        return self._bare_active

    def _bare_height(self) -> int:
        return BARE_ROWS if self._bare_active else 0

    def _bare_glyphs(self) -> tuple[str, ...]:
        if self._bare_mood == "sleeping":
            return _BARE_SLEEPING_EYE
        if self._bare_mood == "thermal_alert":
            return _BARE_THERMAL_EYE
        return _BARE_FRAMES[self._bare_frame % len(_BARE_FRAMES)]

    def _bare_strips(self, width: int) -> list[Strip]:
        eye_rows = self._bare_glyphs()
        blank = Style()
        title_style = Style(color=theme.TEXT, bold=True)
        spark_style = Style(color=_BARE_ORANGE_HOT, bold=True)
        slash_style = Style(color=_BARE_BLUE_COBALT, bold=True)
        tag_style = Style(color=_BARE_BLUE_CYAN)
        meta_style = Style(color=theme.MUTED)
        subtitle = self._bare_subtitle or "/help · Ctrl+N avatars"
        show_wordmark = width <= 0 or width >= _BARE_COMPACT_MIN_WIDTH
        lines: list[list[Segment]] = []
        for idx, eye_row in enumerate(eye_rows):
            segs = _bare_eye_segments(idx, eye_row, self._bare_mood)
            segs.append(Segment("  ", blank))
            if idx == 0:
                segs.extend([
                    Segment("◆", spark_style),
                    Segment(" ", blank),
                    Segment("faraday", title_style),
                    Segment("  //  ", slash_style),
                    Segment("neural eye", tag_style),
                ])
            elif 1 <= idx <= len(_BARE_WORDMARK) and show_wordmark:
                w_idx = idx - 1
                segs.append(
                    Segment(
                        _BARE_WORDMARK[w_idx],
                        Style(color=_BARE_WORDMARK_COLORS[w_idx], bold=True),
                    )
                )
            elif idx == 1 and not show_wordmark:
                segs.append(Segment(subtitle, meta_style))
            elif idx == len(eye_rows) - 1 and show_wordmark:
                segs.extend([
                    Segment("::", spark_style),
                    Segment(" ", blank),
                    Segment(subtitle, meta_style),
                ])
            lines.append(segs)
        lines.append([])
        strips: list[Strip] = []
        for segs in lines:
            strip = Strip(segs)
            if width > 0:
                strip = strip.crop_extend(0, width, blank)
            strips.append(strip)
        return strips

    def _bare_width(self) -> int:
        subtitle_len = len(self._bare_subtitle or "/help · Ctrl+N avatars")
        return max(_BARE_EYE_WIDTH + 2 + len(_BARE_WORDMARK[0]), _BARE_EYE_WIDTH + 5 + subtitle_len)

    def _sync_virtual_size(self) -> None:
        if not self._size_known:
            return
        h = self._bare_height()
        w = max(self._widest_line_width, self._bare_width() if self._bare_active else 0)
        self.virtual_size = Size(w, len(self.lines) + h)

    def set_bare_header(self, active: bool, *, subtitle: str = "") -> None:
        flag = bool(active)
        changed = flag != self._bare_active or (subtitle and subtitle != self._bare_subtitle)
        self._bare_active = flag
        if subtitle:
            self._bare_subtitle = subtitle
        if not changed:
            return
        self._sync_virtual_size()
        self.refresh()

    def set_bare_mood(self, mood: str) -> None:
        if mood == self._bare_mood:
            return
        self._bare_mood = mood
        if self._bare_active and self.scroll_y < BARE_ROWS:
            self.refresh()

    def advance_bare(self) -> None:
        if not self._bare_active or not self._shown():
            return
        self._bare_frame = (self._bare_frame + 1) % len(_BARE_FRAMES)
        if self.scroll_y < BARE_ROWS:
            visible_rows = max(0, min(BARE_ROWS - int(self.scroll_y), self.size.height))
            for y in range(visible_rows):
                self.refresh_line(y)

    def _shown(self) -> bool:
        node: Widget | None = self
        while node is not None:
            if not getattr(node, "display", True):
                return False
            parent = node.parent
            node = parent if isinstance(parent, Widget) else None
        return True

    def on_resize(self, event: Resize) -> None:
        super().on_resize(event)
        self._sync_virtual_size()

    def clear(self) -> TranscriptLog:
        super().clear()
        self._sync_virtual_size()
        return self

    def write(
        self,
        content: Any,
        width: int | None = None,
        expand: bool = False,
        shrink: bool = True,
        scroll_end: bool | None = None,
        animate: bool = False,
    ) -> TranscriptLog:
        auto_scroll = self.auto_scroll if scroll_end is None else scroll_end
        super().write(
            content,
            width=width,
            expand=expand,
            shrink=shrink,
            scroll_end=False,
            animate=animate,
        )
        if self._size_known:
            self._sync_virtual_size()
            if auto_scroll:
                self.scroll_end(animate=animate, immediate=False, x_axis=False)
        return self

    def _render_line(self, y: int, scroll_x: int, width: int) -> Strip:
        if self._bare_active:
            rows = self._bare_strips(width)
            if y < len(rows):
                return rows[y].crop_extend(scroll_x, scroll_x + width, self.rich_style)
            y -= len(rows)
        return super()._render_line(y, scroll_x, width)


class ChatView(Vertical):
    """The only permanent working region in the default console."""

    def __init__(self, *args, reduced_motion: bool = False, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._reduced_motion = reduced_motion
        self._empty = True
        self._bare = False
        self._bare_timer: Any = None

    def compose(self) -> ComposeResult:
        # An empty transcript should read as an invitation, not as a failed
        # page with a void where messages belong.
        yield NebulaHero(reduced_motion=self._reduced_motion)
        yield Static("", id="empty-state")
        yield TranscriptLog(id="transcript", wrap=True, markup=False, max_lines=4000)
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
        self.query_one(NebulaHero).display = self._empty and roomy and not underlay and not self._bare

    def refresh_hero(self) -> None:
        """Re-decide whether the hero shows, after the eye backend is known."""
        self._sync_bare_timer()
        self._place_hero()

    def _sync_bare_timer(self) -> None:
        if self._bare and not self._reduced_motion and self._bare_timer is None and self.app.is_running:
            self._bare_timer = self.set_interval(1.0 / BARE_FPS, self._tick_bare)
        elif (not self._bare or self._reduced_motion) and self._bare_timer is not None:
            self._bare_timer.stop()
            self._bare_timer = None

    def _tick_bare(self) -> None:
        if not self._bare:
            return
        self.query_one("#transcript", TranscriptLog).advance_bare()

    def set_bare(self, active: bool, *, subtitle: str = "") -> None:
        """Toggle bare terminal mode with an animated header that scrolls away with chat."""
        flag = bool(active)
        self._bare = flag
        transcript = self.query_one("#transcript", TranscriptLog)
        transcript.set_bare_header(flag, subtitle=subtitle)
        if flag:
            self.query_one("#empty-state").display = False
            transcript.display = True
        else:
            has_content = bool(transcript.lines or transcript._deferred_renders)
            self._empty = not has_content
            self.query_one("#empty-state").display = self._empty
            transcript.display = not self._empty
        self._sync_bare_timer()
        self._place_hero()

    def set_mood(self, mood: str) -> None:
        self.query_one(NebulaHero).set_mood(mood)
        self.query_one("#transcript", TranscriptLog).set_bare_mood(mood)

    def set_empty_state(self, renderable: Text) -> None:
        self.query_one("#empty-state", Static).update(renderable)
        self._empty = True
        if self._bare:
            self.query_one("#empty-state").display = False
            self.query_one("#transcript").display = True
        else:
            self.query_one("#empty-state").display = True
            self.query_one("#transcript").display = False
        self._place_hero()

    def _show_transcript(self) -> None:
        self.query_one("#empty-state").display = False
        self.query_one("#transcript").display = True
        self._empty = False
        self._place_hero()

    def write(self, renderable: Text) -> None:
        self._show_transcript()
        self.query_one("#transcript", TranscriptLog).write(renderable)

    MAX_TOOL_CARDS = 40

    def clear(self) -> None:
        transcript = self.query_one("#transcript", TranscriptLog)
        transcript.clear()
        transcript.scroll_home(animate=False)
        self.hide_live()
        self.query_one("#live", Static).update("")
        for card in self.tool_cards():
            card.remove()
        self._empty = True
        if self._bare:
            self.query_one("#empty-state").display = False
            transcript.display = True
        else:
            transcript.display = False
            self.query_one("#empty-state").display = True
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
