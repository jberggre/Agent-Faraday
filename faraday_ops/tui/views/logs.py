"""Logs: local journal tail, read-only."""
from __future__ import annotations

from typing import Any

from .base import ReadOnlyView


class LogsView(ReadOnlyView):
    view_id = "logs"
    title = "LOGS"
    note = "Local journal only; nothing leaves the machine."

    def refresh_data(self, gateway: Any) -> None:
        payload = gateway.logs()
        rows = [
            (row.get("at") or "", f"{row.get('kind') or row.get('job') or '?'} {row.get('outcome') or ''}")
            for row in payload.get("journal") or payload.get("rows") or []
            if isinstance(row, dict)
        ]
        self.set_rows(["at", "event"], rows, self.note)
