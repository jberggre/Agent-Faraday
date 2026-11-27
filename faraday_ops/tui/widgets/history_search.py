"""Ctrl+O: incremental reverse search over what you typed.

The prompt history already lives on `ReplState.history` (loaded from the
harness home at startup, so it spans sessions); this is a filter over it, not
a second store. Newest first, duplicates collapsed, substring match on the
casefolded text — the same shape as a shell's reverse search, without
pretending to be a fuzzy finder.
"""
from __future__ import annotations

from collections.abc import Iterable

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

MAX_ROWS = 40


def reverse_matches(
    history: Iterable[str], query: str = "", limit: int = MAX_ROWS
) -> list[str]:
    needle = query.strip().casefold()
    seen: set[str] = set()
    rows: list[str] = []
    for line in reversed(list(history)):
        text = line.strip()
        if not text or text in seen:
            continue
        seen.add(text)
        if needle and needle not in text.casefold():
            continue
        rows.append(text)
        if len(rows) >= limit:
            break
    return rows


class HistorySearch(ModalScreen[str | None]):
    """Enter puts the highlighted line back in the composer; it does not send."""

    BINDINGS = (Binding("escape", "cancel", "Close", show=False),)

    def __init__(self, history: Iterable[str] = (), **kwargs: object) -> None:
        super().__init__(**kwargs)
        self.history = tuple(history)
        self.rows: list[str] = []

    def compose(self) -> ComposeResult:
        with Vertical(id="overlay-panel"):
            yield Static(
                "HISTORY  reverse search · Enter inserts · Esc closes",
                id="overlay-title",
            )
            yield Input(placeholder="Search what you typed…", id="history-input")
            yield OptionList(id="history-list")

    def on_mount(self) -> None:
        self._show("")
        self.query_one("#history-input", Input).focus()

    def _show(self, query: str) -> None:
        self.rows = reverse_matches(self.history, query)
        listing = self.query_one("#history-list", OptionList)
        listing.set_options(
            [Option(line, id=str(index)) for index, line in enumerate(self.rows)]
        )
        if self.rows:
            listing.highlighted = 0

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "history-input":
            self._show(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "history-input":
            self._choose()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(self.rows[int(event.option.id)] if event.option.id else None)

    def _choose(self) -> None:
        listing = self.query_one("#history-list", OptionList)
        if listing.highlighted is not None:
            self.dismiss(self.rows[listing.highlighted])

    def action_cancel(self) -> None:
        self.dismiss(None)
