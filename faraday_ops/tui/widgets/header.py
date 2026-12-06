"""The one-line console header: identity, place, and current turn."""
from __future__ import annotations

from rich.text import Text
from textual.widgets import Static

from .. import theme


class ConsoleHeader(Static):
    """A compact header that never grows into a permanent dashboard."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self._view = "chat"
        self._session = ""
        self._busy = False
        self._show_wordmark_prefix = True

    def update_context(self, *, view: str | None = None, session: str | None = None, busy: bool | None = None) -> None:
        if view is not None:
            self._view = view
        if session is not None:
            self._session = session
        if busy is not None:
            self._busy = busy
        self.refresh_header()

    def set_show_wordmark_prefix(self, show: bool) -> None:
        """When False the header drops its own 'FARADAY' word."""
        if show != self._show_wordmark_prefix:
            self._show_wordmark_prefix = show
            self.refresh_header()

    def refresh_header(self) -> None:
        title = self._view.replace("-", " ").upper()
        parts: list[tuple[str, str]] = []
        if self._show_wordmark_prefix:
            parts.append(("FARADAY", f"bold {theme.ACCENT}"))
            parts.append(("  //  ", theme.BORDER))
            parts.append((title, f"bold {theme.TEXT}"))
        else:
            # Wordmark is shown beside the header; drop the FARADAY word.
            parts.append((f"//  {title}", f"bold {theme.TEXT}"))
        if self._session:
            # The full id is in Ctrl+R. Six trailing characters are enough to
            # tell two open consoles apart without turning the header into a
            # second status bar.
            parts.append((f"  session …{self._session[-6:]}", theme.BORDER))
        if self._busy:
            parts.append(("   working", f"bold {theme.WARNING}"))
        self.update(Text.assemble(*parts))
