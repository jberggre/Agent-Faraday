"""An explicit tool card, borrowed from the approved Deck concept."""
from __future__ import annotations

from rich.text import Text
from textual.widgets import Static

from .. import theme


class ToolCard(Static):
    """Bound a tool call and its result in the transcript.

    The card is deliberately small: a title, a target and a state. It is shown
    for policy gates, tool-shaped results and run events, so the owner can tell
    tool output from the model's prose.
    """

    def __init__(
        self,
        title: str,
        *,
        target: str = "",
        state: str = "running",
        detail: str = "",
        **kwargs: object,
    ) -> None:
        super().__init__(**kwargs)
        self.title = str(title or "tool")
        self.target = str(target or "")
        self.state = state if state in ("running", "ok", "refused") else "running"
        self.detail = str(detail or "")
        self.add_class(self.state)

    def set_state(self, state: str, detail: str = "") -> None:
        self.remove_class("running", "ok", "refused")
        self.state = state if state in ("running", "ok", "refused") else "running"
        self.add_class(self.state)
        if detail:
            self.detail = detail
        self.refresh_card()

    def refresh_card(self) -> None:
        marker = {"running": "…", "ok": "✓", "refused": "!"}[self.state]
        colour = {"running": theme.ACCENT, "ok": theme.SUCCESS, "refused": theme.DANGER}[self.state]
        body = Text.assemble(
            (f"{marker} ", f"bold {colour}"),
            (self.title, f"bold {theme.TEXT}"),
        )
        if self.target:
            body.append(f"  {self.target}", style=theme.MUTED)
        body.append(f"  {self.state}", style=colour)
        if self.detail:
            body.append(f"\n{self.detail[:400]}", style=theme.MUTED)
        self.update(body)

    def on_mount(self) -> None:
        self.refresh_card()
