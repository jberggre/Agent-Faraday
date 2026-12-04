"""The console must stay readable when the terminal shows the desktop through.

Transparency is a terminal-profile setting, so the app cannot know what is behind
it. The palette therefore has to clear WCAG AA on its own ink with headroom, and
the transparent shell has to keep a scrim rather than go fully clear.
"""

from __future__ import annotations

from faraday_ops import palette as shared_palette
from faraday_ops.tui import theme


def _channels(colour: str) -> tuple[float, float, float]:
    value = colour.lstrip("#")
    parts = [int(value[index : index + 2], 16) / 255.0 for index in (0, 2, 4)]
    return tuple(  # type: ignore[return-value]
        part / 12.92 if part <= 0.03928 else ((part + 0.055) / 1.055) ** 2.4
        for part in parts
    )


def _luminance(colour: str) -> float:
    red, green, blue = _channels(colour)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _ratio(foreground: str, background: str) -> float:
    light, dark = sorted((_luminance(foreground), _luminance(background)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def test_every_text_colour_clears_aa_on_the_ink():
    for name in ("TEXT", "BRIGHT", "MUTED", "ACCENT", "WARNING", "DANGER", "SUCCESS"):
        ratio = _ratio(getattr(theme, name), theme.INK)
        assert ratio >= 4.5, (name, round(ratio, 2))
    # The body copy has to be comfortable, not merely legal.
    assert _ratio(theme.TEXT, theme.INK) >= 10.0
    assert _ratio(theme.BRIGHT, theme.INK) >= 12.0


def test_text_on_panels_is_still_readable():
    assert _ratio(theme.TEXT, theme.PANEL) >= 9.0
    assert _ratio(theme.MUTED, theme.PANEL) >= 4.5


def test_transparent_mode_keeps_a_scrim_behind_text():
    css = theme.CSS
    assert "Screen.transparent #transcript" in css
    assert f"{theme.INK} {theme.SCRIM}" in css
    # Exactly the shell's chrome stays fully clear; every text surface is
    # scrimmed, so the frame cannot be left transparent again unnoticed.
    # The see-through block that follows is the eye underlay's, tested below.
    section = css[css.index("Screen.transparent,") : css.index("Screen.see-through,")]
    clear = [rule for rule in section.split("}") if "background: transparent" in rule]
    assert len(clear) == 1, clear
    assert "composer-help" in clear[0]
    assert "#frame" not in clear[0]
    assert "#frame" in section


def _blend(foreground: str, alpha: float, background: str) -> str:
    top = [int(foreground.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4)]
    bottom = [int(background.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4)]
    mixed = [round(alpha * a + (1 - alpha) * b) for a, b in zip(top, bottom, strict=True)]
    return "#" + "".join(f"{value:02x}" for value in mixed)


def test_text_stays_readable_over_a_bright_wallpaper():
    """The whole point of the scrim: a lit desktop behind the terminal.

    White is the worst case; the ink at 86% still leaves body text at AAA and
    muted text past AA, which is the report that started this change.
    """
    scrimmed = _blend(theme.INK, float(theme.SCRIM.rstrip("%")) / 100.0, "#FFFFFF")
    assert _ratio(theme.TEXT, scrimmed) >= 7.0, _ratio(theme.TEXT, scrimmed)
    assert _ratio(theme.MUTED, scrimmed) >= 4.5, _ratio(theme.MUTED, scrimmed)
    assert _ratio(theme.BRIGHT, scrimmed) >= 7.0


# -- one palette, every surface ------------------------------------------------

import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKBENCH_CSS = ROOT / "web" / "workbench" / "workbench.css"
WORKBENCH_HTML = ROOT / "web" / "workbench" / "index.html"
HUD_DIR = ROOT / "ui" / "cli_hud"
NEBULA_HUD = HUD_DIR / "nebula_hud.py"
BUDDY_HUD = HUD_DIR / "buddy_hud.py"
HUD_PALETTE = HUD_DIR / "palette.py"
SHARED_PALETTE = ROOT / "faraday_ops" / "palette.py"

if str(HUD_DIR) not in sys.path:
    sys.path.insert(0, str(HUD_DIR))
import palette as hud_palette

# The values this repository used before the palette was unified. None of them
# may come back on any surface.
OLD_DIM = (
    "#7890ad",  # console muted
    "#1b3150",  # console border
    "#dce7f5",  # console body
    "#f4f8ff",  # console bright
    "#91a0bb",  # workbench muted
    "#e8eefb",  # workbench body
    "#080c15",  # workbench ink
    "#6e86a8",  # legacy brand grey
    "#8be9fd",  # workbench accent
)

THEME_TOKENS = {
    name: getattr(theme, name)
    for name in (
        "INK",
        "PANEL",
        "PANEL_RAISED",
        "BORDER",
        "MUTED",
        "TEXT",
        "BRIGHT",
        "ACCENT",
        "ACCENT_LIGHT",
        "ACCENT_SOFT",
        "WARNING",
        "DANGER",
        "SUCCESS",
        "EMBER",
        "VIOLET",
    )
}
TOKEN_HEXES = {value.lower() for value in THEME_TOKENS.values()}


def _css_vars() -> dict[str, str]:
    css = WORKBENCH_CSS.read_text(encoding="utf-8")
    return {
        name.lower(): value.lower()
        for name, value in re.findall(r"--fw-([a-z-]+):\s*(#[0-9A-Fa-f]{6});", css)
    }


def _css_block(selector: str) -> str:
    css = WORKBENCH_CSS.read_text(encoding="utf-8")
    start = css.index(selector)
    return css[start : css.index("}", start)]


def _rgba_alphas(block: str) -> list[float]:
    return [float(alpha) for alpha in re.findall(r"rgba\(\s*\d+,\s*\d+,\s*\d+,\s*([0-9.]+)\s*\)", block)]


def _rgb_hex(value: tuple[int, int, int]) -> str:
    return "#{:02x}{:02x}{:02x}".format(*value)


def test_theme_re_exports_the_shared_palette():
    for name in THEME_TOKENS:
        assert getattr(theme, name) == getattr(shared_palette, name), name
    assert theme.SCRIM == shared_palette.SCRIM
    assert theme.rgb is shared_palette.rgb


def test_workbench_css_mirrors_the_theme_token_for_token():
    variables = _css_vars()
    expected = {
        "bg": "INK",
        "panel-strong": "PANEL",
        "text": "TEXT",
        "muted": "MUTED",
        "accent": "ACCENT",
        "accent-light": "ACCENT_LIGHT",
        "ember": "EMBER",
        "ok": "SUCCESS",
        "bad": "DANGER",
        "warn": "WARNING",
        "violet": "VIOLET",
    }
    for css_name, token in expected.items():
        assert variables[css_name] == THEME_TOKENS[token].lower(), (css_name, token)
    # Panels are the ink at 92%: a lit page behind them cannot wash text out.
    assert "rgba(11, 19, 43, 0.92)" in WORKBENCH_CSS.read_text(encoding="utf-8")


def test_every_workbench_colour_comes_from_the_theme():
    css = WORKBENCH_CSS.read_text(encoding="utf-8")
    literals = {literal.lower() for literal in re.findall(r"#[0-9A-Fa-f]{6}", css)}
    assert literals <= TOKEN_HEXES, literals - TOKEN_HEXES


def test_no_surface_still_hardcodes_the_old_dim_palette():
    surfaces = (
        SHARED_PALETTE,
        theme.__file__,
        HUD_PALETTE,
        NEBULA_HUD,
        BUDDY_HUD,
        WORKBENCH_CSS,
        WORKBENCH_HTML,
    )
    for surface in surfaces:
        text = Path(surface).read_text(encoding="utf-8").lower()
        stale = [hex_value for hex_value in OLD_DIM if hex_value in text]
        assert not stale, (Path(surface).name, stale)


def test_hud_text_uses_the_shared_tokens_and_owns_a_backing():
    assert hud_palette.BACKING == theme.rgb(theme.INK)
    assert hud_palette.TITLE_TEXT == theme.rgb(theme.MUTED)
    assert hud_palette.CAPTION_TEXT == theme.rgb(theme.EMBER)
    assert hud_palette.HINT_TEXT == theme.rgb(theme.MUTED)
    assert hud_palette.BODY_TEXT == theme.rgb(theme.TEXT)
    # The HUD owns the screen but not what is behind it: every word row paints
    # its own ink band, so a light terminal profile or the eye's glow cannot
    # swallow the caption.
    for colour in (hud_palette.TITLE_TEXT, hud_palette.CAPTION_TEXT, hud_palette.HINT_TEXT):
        ratio = _ratio(_rgb_hex(colour), _rgb_hex(hud_palette.BACKING))
        assert ratio >= 4.5, (colour, round(ratio, 2))


def _load_nebula_hud():
    spec = importlib.util.spec_from_file_location("nebula_hud_contrast", NEBULA_HUD)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_hud_frames_carry_the_backing_not_just_the_glyphs():
    nebula = _load_nebula_hud()
    hud = nebula.NebulaHUD(width=48, height=12, plain=False)
    frame = "\n".join(hud.render())
    assert "\x1b[48;2;" in frame
    assert "\x1b[38;2;" in frame


def test_workbench_text_survives_the_worst_case_page_behind_it():
    """A near-white page behind a translucent shell is the hardest case."""
    main = _css_block(".fw-main {")
    weakest = min(_rgba_alphas(main))
    assert weakest >= 0.85, weakest  # the scrim that keeps the art readable
    backdrop = _blend(theme.INK, weakest, "#FFFFFF")
    for name in ("TEXT", "MUTED", "ACCENT", "WARNING", "DANGER", "SUCCESS", "EMBER"):
        ratio = _ratio(THEME_TOKENS[name], backdrop)
        assert ratio >= 4.5, (name, round(ratio, 2))

    message = _css_block(".fw-message {")
    panel = _blend(theme.INK, min(_rgba_alphas(message)), backdrop)
    assert _ratio(theme.TEXT, panel) >= 7.0
    assert _ratio(theme.MUTED, panel) >= 4.5

    card = _css_block(".fw-card {")  # the card shares --fw-panel
    assert "--fw-panel" in card or "var(--fw-panel)" in card


def test_workbench_body_and_noscript_use_the_tokens():
    body = _css_block("body.fw-standalone {")
    assert "color: var(--fw-text)" in body
    assert "background: var(--fw-bg)" in body
    assert "var(--fw-text)" in _css_block(".fw-standalone-noscript")


def test_the_eye_underlay_gets_panes_that_paint_no_background():
    """A terminal cell with a background is opaque, so the scrim hides the eye."""
    css = (ROOT / "faraday_ops" / "tui" / "theme.py").read_text(encoding="utf-8")
    section = css[css.index("Screen.see-through,") :].split("}", 1)[0]
    for pane in ("#frame", "#views", "#empty-state", "#transcript", "#live-wrap", "#status"):
        assert f"Screen.see-through {pane}" in section, pane
    assert "background: ansi_default" in css[css.index("Screen.see-through #status") :]
    app = (ROOT / "faraday_ops" / "tui" / "app.py").read_text(encoding="utf-8")
    assert "see_through = (self.transparent or underlay) and not is_bare" in app
    assert "self._set_see_through(see_through)" in app


def test_see_through_cells_reach_the_terminal_with_no_background_at_all():
    """Textual paints `transparent` as its own dark grey; only the terminal's
    default background lets a translucent window show the desktop."""
    import asyncio

    from faraday_ops import repl
    from faraday_ops.tui.app import FaradayConsole

    cfg = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}}
    app = FaradayConsole(repl.ReplState(cfg=cfg), transparent=True)

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.pause(0.05)
            assert app.ansi_color is True
            opaque: dict[str, int] = {}
            for row, strip in enumerate(app.screen._compositor.render_strips()[3:30], start=3):
                for segment in strip:
                    bg = segment.style.bgcolor if segment.style else None
                    if bg is not None and bg.type.name != "DEFAULT":
                        key = f"{bg.name} rows from {row}"
                        opaque[key] = opaque.get(key, 0) + len(segment.text)
            return opaque

    assert asyncio.run(exercise()) == {}


def test_no_color_in_the_environment_does_not_turn_see_through_black(monkeypatch):
    """`faraday --no-color` sets NO_COLOR for the rest of the process, and Textual
    then installs its Monochrome filter, which paints the terminal-default
    background as solid black. See-through must still send no background."""
    import asyncio

    from faraday_ops import repl
    from faraday_ops.tui.app import FaradayConsole

    cfg = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}}
    monkeypatch.setenv("NO_COLOR", "1")
    app = FaradayConsole(repl.ReplState(cfg=cfg), transparent=True)

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            opaque = 0
            for strip in app.screen._compositor.render_strips()[3:30]:
                for segment in strip:
                    bg = segment.style.bgcolor if segment.style else None
                    if bg is not None and bg.type.name != "DEFAULT":
                        opaque += len(segment.text)
            return opaque

    assert asyncio.run(exercise()) == 0
