"""Semantic colours and shared CSS for the Faraday Console.

The owner-approved direction is one primary accent: cyan on deep navy. Amber is
reserved for a warning that needs attention, never as a second decorative
accent. Views use these names rather than carrying their own colour strings.
"""
from __future__ import annotations

from string import Template

# The colours themselves live in faraday_ops/palette.py so the console, the HUD
# and the workbench can read the same tokens. They are re-exported here because
# every console view names them through this module.
from ..palette import (
    ACCENT,
    ACCENT_LIGHT,
    ACCENT_SOFT,
    BORDER,
    BRIGHT,
    BRANCH,
    DANGER,
    EMBER,
    EYE_BLUE,
    EYE_ORANGE,
    INK,
    MUTED,
    PANEL,
    PANEL_RAISED,
    SCRIM,
    SUCCESS,
    TEXT,
    VIOLET,
    WARNING,
    rgb,
)

__all__ = [
    "ACCENT",
    "ACCENT_LIGHT",
    "ACCENT_SOFT",
    "BORDER",
    "BRIGHT",
    "BRANCH",
    "CSS",
    "DANGER",
    "EMBER",
    "EYE_BLUE",
    "EYE_ORANGE",
    "INK",
    "MUTED",
    "PANEL",
    "PANEL_RAISED",
    "SCRIM",
    "SUCCESS",
    "TEXT",
    "VIOLET",
    "WARNING",
    "rgb",
    "style",
]

# The console must stay usable in a 80x24 terminal. Nothing is fixed wider than
# the viewport; overlays use 90% and a sensible maximum instead.
CSS = Template("""
Screen {
    background: #000000;
    color: $text;
    overflow-x: hidden;
}
#console {
    width: 100%;
    height: 100%;
    overflow-x: hidden;
    background: #000000;
}
#topbar {
    width: 100%;
    height: auto;
    max-height: 5;
    padding: 0 1;
    background: #000000;
    align-vertical: middle;
}
#emblem {
    width: 12;
    height: auto;
    max-height: 5;
    padding: 0 1 0 0;
    background: #000000;
}
#wordmark {
    width: 42;
    height: 4;
    max-height: 4;
    padding: 0 1 0 2;
    background: #000000;
}
#header {
    width: 1fr;
    height: 1;
    min-height: 1;
    max-height: 1;
    padding: 0 1;
    background: #000000;
    color: $accent;
    text-wrap: nowrap;
    overflow: hidden;
}
#shell {
    width: 100%;
    height: 1fr;
    overflow-x: hidden;
    background: #000000;
}
#frame {
    width: 1fr;
    height: 1fr;
    overflow-x: hidden;
    background: #000000;
}
#views {
    width: 100%;
    height: 1fr;
    overflow-x: hidden;
    background: #000000;
}
ConsoleView {
    width: 100%;
    height: 1fr;
    overflow-x: hidden;
    background: #000000;
}
#empty-state {
    width: 100%;
    height: 1fr;
    padding: 1 4;
    content-align: center middle;
    text-align: center;
    background: #000000;
    color: $muted;
}
#transcript, #page-log {
    width: 100%;
    height: 1fr;
    padding: 0 1;
    background: #000000;
    color: $text;
    border: none;
}
#live-wrap {
    height: auto;
    max-height: 9;
    padding: 0 1;
    background: #000000;
    border-left: thick $accent;
    color: $text;
}
#live {
    height: auto;
    color: $text;
    background: #000000;
}
#tool-cards {
    height: auto;
    max-height: 12;
    padding: 0 1;
}
ToolCard {
    height: auto;
    min-height: 2;
    margin: 0 0 1 0;
    padding: 0 1;
    background: $panel;
    border-left: thick $border;
    color: $text;
}
ToolCard.running { border-left: thick $accent; }
ToolCard.ok { border-left: thick $success; }
ToolCard.refused { border-left: thick $danger; }
#status {
    height: 1;
    min-height: 1;
    max-height: 1;
    padding: 0 1;
    background: $panel;
    color: $muted;
    text-wrap: nowrap;
    overflow: hidden;
}
#composer {
    height: 3;
    margin: 0 1 0 1;
    background: $panel;
    border: round $border;
    color: $bright;
}
#composer:focus {
    border: round $accent;
}
#composer-help {
    height: 1;
    padding: 0 1;
    color: $muted;
    background: #000000;
    text-wrap: nowrap;
    overflow: hidden;
}
ConsoleHeader { color: $accent; }
.narrow #composer-help { display: none; }
DataTable {
    width: 100%;
    height: 1fr;
    background: #000000;
}
DataTable > .datatable--header {
    background: $panel_raised;
    color: $accent;
    text-style: bold;
}
DataTable > .datatable--cursor {
    background: $accent;
    color: $ink;
}
DataTable > .datatable--odd-row { background: $panel; }
.view-title {
    height: 1;
    padding: 0 1;
    color: $accent;
    text-style: bold;
}
.view-note {
    height: auto;
    padding: 0 1 1 1;
    color: $muted;
}
ModalScreen {
    background: $ink 94%;
}
/* Terminal transparency. The desktop shows through the shell, but the text
   keeps a scrim of ink behind it: fully transparent text areas were unreadable
   over a lit wallpaper. `off` plus this flag is a plain shell with no art. */
Screen.transparent,
Screen.transparent #header,
Screen.transparent #composer-help {
    background: transparent;
}
Screen.transparent #frame,
Screen.transparent #views,
Screen.transparent ConsoleView,
Screen.transparent #empty-state,
Screen.transparent #transcript,
Screen.transparent #page-log,
Screen.transparent DataTable,
Screen.transparent #live-wrap,
Screen.transparent #live,
Screen.transparent #status {
    background: $ink $scrim;
}
/* The eye underlay. A terminal cannot blend a cell's background with the window
   behind it: a cell with a background is opaque, and only cells left at the
   terminal's default background let the eye show through. The scrim above is
   therefore a dark opaque fill, so with the underlay running the panes paint no
   background at all and the art is simply there behind the text. The art is
   dimmed below the text's brightness at the source, so text stays the brightest
   thing on screen. Overlays and the composer keep their own backgrounds. */
Screen.see-through,
Screen.see-through #header,
Screen.see-through #composer-help,
Screen.see-through #frame,
Screen.see-through #views,
Screen.see-through ConsoleView,
Screen.see-through #empty-state,
Screen.see-through #transcript,
Screen.see-through #live-wrap,
Screen.see-through #live,
Screen.see-through #status {
    background: ansi_default;
}
/* The art column keeps its picture but loses its dark box and its rule: with the
   desktop behind the console they read as a stray frame. */
Screen.see-through #art-panel {
    background: ansi_default;
    border-left: none;
}
Screen.see-through #page-log,
Screen.see-through DataTable,
Screen.see-through DataTable > .datatable--header,
Screen.see-through DataTable > .datatable--odd-row,
Screen.see-through ToolCard,
Screen.see-through ScrollBar {
    background: ansi_default;
}
/* Bare TUI mode: paints a solid black backdrop (overriding any underlay or
   terminal transparency), removes chrome bars and rounded boxes, and lets the
   header live at the top of the transcript so it scrolls away naturally as
   turns advance. */
Screen.bare,
Screen.bare #console,
Screen.bare #shell,
Screen.bare #frame,
Screen.bare #views,
Screen.bare ConsoleView,
Screen.bare #empty-state,
Screen.bare #transcript,
Screen.bare #page-log,
Screen.bare #live-wrap,
Screen.bare #live,
Screen.bare #tool-cards,
Screen.bare ToolCard,
Screen.bare DataTable,
Screen.bare DataTable > .datatable--header,
Screen.bare DataTable > .datatable--odd-row,
Screen.bare ScrollBar {
    background: #000000;
}
Screen.bare #header,
Screen.bare #status,
Screen.bare #composer-help,
Screen.bare #art-panel {
    display: none;
}
Screen.bare #live-wrap {
    border-left: none;
    padding: 0 1;
}
Screen.bare ToolCard {
    margin: 0;
    padding: 0 1;
    min-height: 1;
    border-left: solid $border;
}
Screen.bare ToolCard.running { border-left: solid $accent; }
Screen.bare ToolCard.ok { border-left: solid $success; }
Screen.bare ToolCard.refused { border-left: solid $danger; }
Screen.bare #composer {
    height: 2;
    margin: 0 1;
    padding: 0;
    background: #000000;
    border: none;
    border-top: solid $border;
    color: $bright;
}
Screen.bare #composer:focus {
    border: none;
    border-top: solid $accent;
}
#overlay-panel {
    width: 86%;
    max-width: 92;
    height: auto;
    max-height: 90%;
    margin: 2 2;
    padding: 1 2;
    background: $panel;
    border: round $accent;
}
#overlay-title {
    height: 1;
    color: $accent;
    text-style: bold;
}
#overlay-note {
    height: auto;
    color: $muted;
}
#approval-scroll {
    height: auto;
    max-height: 1fr;
    min-height: 1;
    overflow-y: auto;
    margin: 1 0 0 0;
}
#approval-footer {
    dock: bottom;
    height: auto;
}
ApprovalScreen #overlay-panel {
    margin: 1 2;
    padding: 0 2;
    max-height: 94%;
}
ApprovalScreen #editor-actions {
    height: auto;
    margin-top: 1;
}
#nav-list, #palette-list, #history-list {
    height: auto;
    max-height: 16;
    background: $panel;
}
#palette-input, #history-input {
    height: 3;
    background: $ink;
    border: round $border;
    color: $bright;
}
#inspector-body {
    height: auto;
    color: $text;
}
ApprovalScreen, CommandPalette, HistorySearch, InspectorOverlay, NavOverlay, EditorView {
    align: center middle;
    background: $ink 78%;
}
#editor-panel {
    width: 96%;
    height: 94%;
    background: $panel;
    border: round $accent;
}
#editor-head {
    height: 1;
    padding: 0 1;
    color: $accent;
    text-style: bold;
}
#editor-body {
    height: 1fr;
}
#editor-sidebar {
    width: 30;
    min-width: 20;
    height: 1fr;
    border-right: solid $border;
}
#editor-path {
    width: 100%;
}
#editor-tree {
    width: 100%;
    height: 1fr;
    background: $ink;
    color: $muted;
}
#editor-text {
    width: 1fr;
    height: 1fr;
    background: $ink;
    color: $text;
}
#editor-status {
    height: 2;
    padding: 0 1;
    color: $muted;
    background: $panel_raised;
}
#editor-actions {
    height: 3;
    align-horizontal: right;
}
#editor-actions Button { margin-left: 1; }
Button {
    min-width: 8;
    height: 1;
    margin: 0 1;
    background: $accent_soft;
    color: $bright;
    border: none;
}
Button:hover { background: $accent; color: $ink; }
Button.primary { background: $accent; color: $ink; }
Button.danger { background: $danger; color: $ink; }
Footer {
    height: 1;
    background: $ink;
    color: $muted;
}
""").substitute(
    ink=INK,
    panel=PANEL,
    panel_raised=PANEL_RAISED,
    border=BORDER,
    muted=MUTED,
    text=TEXT,
    bright=BRIGHT,
    accent=ACCENT,
    accent_soft=ACCENT_SOFT,
    warning=WARNING,
    danger=DANGER,
    success=SUCCESS,
    scrim=SCRIM,
)


def style(name: str) -> str:
    """Return a semantic colour for Rich Text styles."""

    return {
        "ink": INK,
        "panel": PANEL,
        "border": BORDER,
        "muted": MUTED,
        "text": TEXT,
        "bright": BRIGHT,
        "accent": ACCENT,
        "warning": WARNING,
        "danger": DANGER,
        "success": SUCCESS,
    }.get(name, TEXT)
