"""Plugins: installed local plugins, read-only in the console."""
from __future__ import annotations

from typing import Any

from .base import ReadOnlyView


class PluginsView(ReadOnlyView):
    view_id = "plugins"
    title = "PLUGINS"
    note = "Install and permission changes stay in the owner web workbench."

    def refresh_data(self, gateway: Any) -> None:
        payload = gateway.plugins()
        rows = [
            (row.get("name") or row.get("id"), row.get("status") or row.get("version") or "")
            for row in payload.get("rows") or payload.get("plugins") or []
            if isinstance(row, dict)
        ]
        self.set_rows(["plugin", "status"], rows, self.note)
