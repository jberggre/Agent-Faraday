"""The composer input: Tab accepts a ghost completion, Up/Down recall prompts.

Textual 8.2 accepts a suggestion with → only, which nobody discovers. This
subclass adds Tab; `_suggestion` is the same field Textual's own
`action_cursor_right` reads, so acceptance stays one code path.

It also gives the single-line prompt the arrow-key history every shell has:
Up walks back through `ReplState.history` (the same list `Ctrl+O` searches,
including earlier sessions), Down walks forward, and the line that was being
typed is restored as the draft when you pass the newest entry again. Editing
stops the walk, so a recalled line can be changed before Enter.
"""
from __future__ import annotations

from textual.binding import Binding
from textual.widgets import Input


class ComposerInput(Input):
    """A one-line prompt with Tab completion and shell-style history."""

    BINDINGS = (
        Binding("tab", "accept_completion", "Accept completion", show=False),
        Binding("up", "history_previous", "Previous prompt", show=False, priority=True),
        Binding("down", "history_next", "Next prompt", show=False, priority=True),
    )

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)
        # `None` means "not walking"; otherwise this is the index into history.
        self._history_index: int | None = None
        self._draft = ""
        # The exact text the last recall wrote, so an edit can be told apart
        # from the widget's own assignment.
        self._recalled = ""

    def _history(self) -> list[str]:
        """The prompt history as single-line rows, newest last."""
        state = getattr(self.app, "state", None)
        rows: list[str] = []
        for line in getattr(state, "history", ()) or ():
            text = " ".join(str(line).split())
            if text and (not rows or rows[-1] != text):
                rows.append(text)
        return rows

    def _recall(self, text: str) -> None:
        self._recalled = text
        self.value = text
        self.cursor_position = len(text)

    def _stop_walking(self) -> None:
        self._history_index = None
        self._draft = ""

    def _edited_since_recall(self) -> bool:
        return self._history_index is not None and self.value != self._recalled

    def action_history_previous(self) -> None:
        if self._edited_since_recall():
            self._stop_walking()
        rows = self._history()
        if not rows:
            return
        if self._history_index is None:
            self._draft = self.value
            self._history_index = len(rows)
        if self._history_index > 0:
            self._history_index -= 1
            self._recall(rows[self._history_index])

    def action_history_next(self) -> None:
        if self._edited_since_recall():
            self._stop_walking()
        rows = self._history()
        if self._history_index is None or not rows:
            return
        if self._history_index < len(rows) - 1:
            self._history_index += 1
            self._recall(rows[self._history_index])
        else:
            draft = self._draft
            self._stop_walking()
            self._recall(draft)

    def action_accept_completion(self) -> None:
        if self._suggestion:
            self._stop_walking()
            self._recalled = self._suggestion
            self.value = self._suggestion
            self.cursor_position = len(self.value)

    async def action_submit(self) -> None:
        self._stop_walking()
        await super().action_submit()
