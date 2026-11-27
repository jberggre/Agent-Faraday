"""Work: configured workspaces and their read-only git state."""
from __future__ import annotations

from typing import Any

from textual.app import ComposeResult
from textual.widgets import DataTable, Static

from .base import ReadOnlyView


class WorkView(ReadOnlyView):
    view_id = "work"
    title = "WORK"
    note = "Configured roots only. Opens the editor for a local workspace; writes ask first."

    def compose(self) -> ComposeResult:
        yield Static(self.title, classes="view-title")
        yield Static(self.note, classes="view-note")
        yield Static("", id="work-roots")
        yield DataTable(id="page-table")

    def on_mount(self) -> None:
        table = self.query_one("#page-table", DataTable)
        if not table.columns:
            table.add_columns("workspace", "status")

    def refresh_data(self, gateway: Any) -> None:
        payload = gateway.workspaces()
        roots = payload.get("roots") or []
        self.query_one("#work-roots", Static).update("roots: " + ", ".join(str(root) for root in roots))
        rows = [
            (row.get("label") or row.get("id"), row.get("status") or "unknown")
            for row in payload.get("rows") or []
            if isinstance(row, dict)
        ]
        self.set_rows(["workspace", "status"], rows, self.note)
