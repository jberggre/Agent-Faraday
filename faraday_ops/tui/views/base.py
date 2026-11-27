"""Shared read-only console page scaffolding.

Every view is a view over an existing service response. It owns no rules and
never writes a declaration directly; write paths stay in the service and its
preview/approval flow.
"""
from __future__ import annotations

from typing import Any

from textual.app import ComposeResult
from textual.containers import Vertical
from textual.widgets import DataTable, Static

from .. import theme


class ConsoleView(Vertical):
    """A one-column, width-safe page used by every non-chat section."""

    view_id = "view"
    title = "VIEW"
    note = ""

    def compose(self) -> ComposeResult:
        yield Static(self.title, classes="view-title")
        if self.note:
            yield Static(self.note, classes="view-note")
        yield DataTable(id="page-table")

    def on_mount(self) -> None:
        table = self.query_one("#page-table", DataTable)
        if not table.columns:
            table.add_columns("item", "value")

    def refresh_data(self, gateway: Any) -> None:
        table = self.query_one("#page-table", DataTable)
        table.clear()
        if not table.columns:
            table.add_columns("item", "value")
        try:
            payload = gateway.fetch(self.view_id)
        except Exception as exc:  # noqa: BLE001 - a service outage is a visible state
            table.add_row("unavailable", f"{type(exc).__name__}: {exc}")
            return
        rows = gateway.rows_for(self.view_id, payload)
        if not rows:
            table.add_row("nothing yet", "this page is read-only in the console")
            return
        for row in rows:
            table.add_row(*[str(value) for value in row[:2]])

    def set_rows(self, columns: list[str], rows: list[tuple[Any, ...]], note: str = "") -> None:
        table = self.query_one("#page-table", DataTable)
        table.clear(columns=True)
        table.add_columns(*columns)
        if note:
            self.query_one(".view-note", Static).update(note)
        for row in rows:
            table.add_row(*[str(value) for value in row])


class ReadOnlyView(ConsoleView):
    """A page whose first release explicitly does not mutate the machine."""

    note = "Read-only in the console. Use the owner web workbench for edits."
    colour = theme.MUTED
