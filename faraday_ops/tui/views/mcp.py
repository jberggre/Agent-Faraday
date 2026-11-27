"""MCP: server registry and health, read-only in the console."""
from __future__ import annotations

from typing import Any

from .base import ReadOnlyView


class McpView(ReadOnlyView):
    view_id = "mcp"
    title = "MCP"
    note = "Discovery is read-only here; the web workbench owns reload and calls."

    def refresh_data(self, gateway: Any) -> None:
        payload = gateway.mcp()
        rows = [
            (row.get("name") or row.get("id"), row.get("status") or row.get("transport") or "")
            for row in payload.get("servers") or payload.get("rows") or []
            if isinstance(row, dict)
        ]
        self.set_rows(["server", "status"], rows, self.note)


MCPView = McpView
