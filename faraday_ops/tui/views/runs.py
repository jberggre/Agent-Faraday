"""Runs: the same run records and event stream the web workbench reads."""
from __future__ import annotations

from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.widgets import DataTable, Static

from .. import theme


class RunsView(Vertical):
    """A compact timeline; selecting a run is read-only for this release."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self.rows: list[dict[str, Any]] = []
        self.active_run_id = ""

    def compose(self) -> ComposeResult:
        yield Static("RUNS", classes="view-title")
        yield Static("Recent runs from the local workbench. Cancel is explicit.", classes="view-note")
        yield DataTable(id="runs-table")
        yield Static("", id="run-detail")

    def on_mount(self) -> None:
        table = self.query_one("#runs-table", DataTable)
        if not table.columns:
            table.add_columns("run", "agent", "status", "prompt")

    def refresh_data(self, gateway: Any) -> None:
        try:
            payload = gateway.bootstrap()
        except Exception as exc:  # noqa: BLE001 - show the outage rather than crash
            self.query_one("#run-detail", Static).update(Text(f"unavailable: {exc}", style=theme.DANGER))
            return
        self.set_runs(list(payload.get("recent_runs") or []))

    def set_runs(self, rows: list[dict[str, Any]]) -> None:
        self.rows = [row for row in rows if isinstance(row, dict)]
        table = self.query_one("#runs-table", DataTable)
        table.clear(columns=True)
        table.add_columns("run", "agent", "status", "prompt")
        for row in self.rows:
            table.add_row(
                str(row.get("id") or "")[:12],
                str(row.get("agent") or ""),
                str(row.get("status") or ""),
                str(row.get("prompt") or "")[:60],
            )
        if self.rows:
            self.active_run_id = str(self.rows[0].get("id") or "")
            self.query_one("#run-detail", Static).update(
                Text(f"selected {self.active_run_id}", style=theme.MUTED)
            )

    def append_event(self, event: dict[str, Any]) -> None:
        kind = str(event.get("kind") or "event")
        detail = str(event.get("data") or "")
        self.query_one("#run-detail", Static).update(
            Text(f"{kind}  {detail[:180]}", style=theme.MUTED)
        )
