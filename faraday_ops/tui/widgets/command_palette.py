"""A keyboard-first command palette for navigation and shell actions."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option


@dataclass(frozen=True)
class PaletteCommand:
    key: str
    label: str
    hint: str = ""


DEFAULT_COMMANDS: tuple[PaletteCommand, ...] = (
    PaletteCommand("chat", "Go to Chat", "conversation"),
    PaletteCommand("runs", "Go to Runs", "timeline and approvals"),
    PaletteCommand("work", "Go to Work", "workspaces"),
    PaletteCommand("automations", "Go to Automations", "schedule"),
    PaletteCommand("agents", "Go to Agents", "roster and skills"),
    PaletteCommand("mcp", "Go to MCP", "server registry"),
    PaletteCommand("plugins", "Go to Plugins", "local plugins"),
    PaletteCommand("settings", "Go to Settings", "read-only declaration"),
    PaletteCommand("logs", "Go to Logs", "read-only journal"),
    PaletteCommand("editor", "Open Editor", "Ctrl+E"),
    PaletteCommand("nav", "Open Navigation", "Ctrl+B"),
    PaletteCommand("inspector", "Open Inspector", "Ctrl+R"),
    PaletteCommand("wallpaper", "Cycle Wallpaper", "off / nebula / buddy / vesper / bare"),
    PaletteCommand("clear", "Clear Screen", "clear transcript and scrollback"),
)


class CommandPalette(ModalScreen[str | None]):
    """Type to filter, Enter to run, Esc to leave the current view untouched."""

    BINDINGS = (Binding("escape", "cancel", "Close", show=False),)

    def __init__(self, commands: Iterable[PaletteCommand] | None = None, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self.commands = tuple(commands or DEFAULT_COMMANDS)

    def compose(self) -> ComposeResult:
        with Vertical(id="overlay-panel"):
            yield Static("COMMAND PALETTE", id="overlay-title")
            yield Input(placeholder="Filter commands…", id="palette-input")
            yield OptionList(id="palette-list")

    def on_mount(self) -> None:
        self._show("")
        self.query_one("#palette-input", Input).focus()

    def _show(self, query: str) -> None:
        needle = query.strip().lower()
        options = [
            Option(f"{command.label}   {command.hint}", id=command.key)
            for command in self.commands
            if not needle or needle in command.label.lower() or needle in command.key.lower()
        ]
        listing = self.query_one("#palette-list", OptionList)
        listing.set_options(options)
        if options:
            listing.highlighted = 0

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "palette-input":
            self._show(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "palette-input":
            self._choose()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(str(event.option.id or ""))

    def _choose(self) -> None:
        listing = self.query_one("#palette-list", OptionList)
        option = listing.highlighted_option
        if option is not None:
            self.dismiss(str(option.id or ""))

    def action_cancel(self) -> None:
        self.dismiss(None)
