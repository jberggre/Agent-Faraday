"""Automations: the service's schedule declaration, read-only in this release."""
from __future__ import annotations

from typing import Any

from .base import ReadOnlyView


class AutomationsView(ReadOnlyView):
    view_id = "automations"
    title = "AUTOMATIONS"
    note = "Schedule previews and edits stay in the owner web workbench."

    def refresh_data(self, gateway: Any) -> None:
        payload = gateway.automations()
        rows = [
            (row.get("name") or row.get("id"), row.get("cadence") or row.get("status") or "")
            for row in payload.get("rows") or payload.get("automations") or []
            if isinstance(row, dict)
        ]
        self.set_rows(["automation", "cadence"], rows, self.note)
