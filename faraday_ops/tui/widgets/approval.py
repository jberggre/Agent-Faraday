"""The owner consent screen. No write or command runs before an explicit yes."""
from __future__ import annotations

import time

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from .. import theme

APPROVAL_SECONDS = 120.0


class ApprovalScreen(ModalScreen[bool]):
    """A single-use, expiring yes/no question.

    A timeout dismisses with ``False``. The caller treats dismissal and refusal
    the same way: nothing runs and the file remains byte-identical.
    """

    BINDINGS = (
        Binding("escape", "deny", "Deny", show=False),
        Binding("n", "deny", "Deny", show=False),
        Binding("y", "approve", "Approve", show=False),
        Binding("a", "approve_run", "Allow turn", show=False),
    )

    def __init__(
        self,
        action: str,
        *,
        reason: str = "",
        rule: str = "",
        seconds: float = APPROVAL_SECONDS,
        allow_run: bool = False,
    ) -> None:
        super().__init__()
        self.action = str(action or "action")
        self.reason = str(reason or "")
        self.rule = str(rule or "")
        self.seconds = max(1.0, float(seconds))
        self.allow_run = bool(allow_run)
        self.grant_run = False
        self.started = time.monotonic()
        self.expired = False

    def compose(self) -> ComposeResult:
        with Vertical(id="overlay-panel"):
            yield Static("APPROVAL REQUIRED", id="overlay-title")
            with VerticalScroll(id="approval-scroll"):
                yield Static(self.reason or "This action needs the owner's consent.", id="overlay-note")
            with Vertical(id="approval-footer"):
                yield Static(Text(f"action  {self.action}\nrule    {self.rule or 'n/a'}", style=theme.TEXT), id="inspector-body")
                with Horizontal(id="editor-actions"):
                    yield Button("Deny (n/Esc)", id="approval-deny", classes="danger")
                    yield Button("Approve (y)", id="approval-approve", classes="primary")
                    if self.allow_run:
                        yield Button("Allow turn (a)", id="approval-approve-run", classes="primary")

    def on_mount(self) -> None:
        self.set_timer(self.seconds, self._expire)
        self.query_one("#approval-deny", Button).focus()

    def _expire(self) -> None:
        if self.is_running:
            self.expired = True
            self.grant_run = False
            self.dismiss(False)

    def action_approve(self) -> None:
        if not self.expired:
            self.grant_run = False
            self.dismiss(True)

    def action_approve_run(self) -> None:
        if self.allow_run and not self.expired:
            self.grant_run = True
            self.dismiss(True)

    def action_deny(self) -> None:
        self.grant_run = False
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "approval-approve":
            self.action_approve()
        elif event.button.id == "approval-approve-run":
            self.action_approve_run()
        elif event.button.id == "approval-deny":
            self.action_deny()
