"""Agents: the roster and its skills, read-only in the console."""
from __future__ import annotations

from typing import Any

from .base import ReadOnlyView


class AgentsView(ReadOnlyView):
    view_id = "agents"
    title = "AGENTS"
    note = "Roster and skill edits use the web workbench's preview/approval path."

    def refresh_data(self, gateway: Any) -> None:
        payload = gateway.agents()
        rows: list[tuple[object, ...]] = []
        for agent in payload.get("agents") or []:
            if isinstance(agent, dict):
                rows.append((agent.get("name") or agent.get("id"), agent.get("role") or agent.get("summary") or ""))
        if not rows:
            for name, value in payload.items():
                if isinstance(value, list):
                    rows.append((name, f"{len(value)} entries"))
        self.set_rows(["agent", "detail"], rows, self.note)
