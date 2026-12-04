"""Settings: read-only declaration in the console's first release."""
from __future__ import annotations

from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.widgets import DataTable, Static

from .. import theme
from .base import ReadOnlyView


class SettingsView(ReadOnlyView):
    view_id = "settings"
    title = "SETTINGS"
    note = "Read-only in the console. The validated settings editor is on the web."

    def compose(self) -> ComposeResult:
        yield Static(self.title, classes="view-title")
        yield Static(self.note, classes="view-note")
        yield Static("", id="settings-summary")
        yield DataTable(id="page-table")

    def on_mount(self) -> None:
        table = self.query_one("#page-table", DataTable)
        if not table.columns:
            table.add_columns("section", "title")

    def refresh_data(self, gateway: Any) -> None:
        payload = gateway.settings()
        values = payload.get("values") or payload.get("settings") or {}
        count = len(values) if isinstance(values, dict) else 0
        try:
            wallpaper = str(gateway.preferences().get("wallpaper") or "off")
        except Exception:  # noqa: BLE001 - the page still reads without preferences
            wallpaper = "unknown"
        self.query_one("#settings-summary", Static).update(
            Text(
                f"declaration sections: {count}  ·  revisions are service-owned\n"
                f"backdrop: {wallpaper}  ·  Ctrl+N cycles off, nebula, buddy, vesper, bare",
                style=theme.MUTED,
            )
        )
        rows: list[tuple[object, ...]] = []
        for section in payload.get("schema") or []:
            if isinstance(section, dict):
                rows.append((section.get("name") or section.get("id"), section.get("title") or ""))
        self.set_rows(["section", "title"], rows, self.note)
