"""The pinned status line. It is a read of state, never a second state store."""
from __future__ import annotations

from typing import Any

from rich.text import Text
from textual.widgets import Static

from .. import theme


def status_text(
    payload: dict[str, Any] | None = None, eye: tuple[str, str, str] | None = None
) -> Text:
    """The ambient line: mode, budget and lease only.

    Route and daemon counts are useful but not conversational. They live in the
    Ctrl+R inspector so the default line stays quiet. `eye` is (mood, backend),
    shown as `◉ <mood> · <backend>`, plus a note when the eye had a problem.
    """
    data = payload or {}
    host = data.get("host") or {}
    vram = ""
    if host.get("vram_used_mb") is not None and host.get("vram_total_mb"):
        vram = f"{host['vram_used_mb'] / 1024:.1f}/{host['vram_total_mb'] / 1024:.1f} GB"
    temp = f"{host['temp_c']:.0f}C" if host.get("temp_c") is not None else ""
    lease = data.get("lease") or {}
    lease_text = f"lease {lease.get('owner')}" if lease else "lease free"
    eye_part = (
        (f"  ◉ {eye[0]} · {eye[1]}" + (f" · {eye[2]}" if eye[2] else ""), theme.MUTED)
        if eye
        else ("", "")
    )
    return Text.assemble(
        (f"[{data.get('mode') or 'BUILD'}]", f"bold {theme.ACCENT}"),
        (" ", ""),
        (f"[{data.get('perms') or 'SMART'}]", theme.MUTED),
        ("  ", ""),
        (vram or "VRAM ?", theme.MUTED),
        (f"  {temp}" if temp else "", theme.MUTED),
        ("  ", ""),
        # A free lease is information, not an alarm. Only a held lease earns
        # the warning colour.
        (lease_text, theme.WARNING if lease else theme.MUTED),
        eye_part,
    )


def system_text(payload: dict[str, Any] | None = None) -> Text:
    """The dense system read, shown only inside the inspector."""
    data = payload or {}
    route = str(data.get("route") or "no route")
    daemons = data.get("daemons") or []
    running = sum(1 for row in daemons if isinstance(row, dict) and row.get("state") == "running")
    return Text.assemble(
        ("route    ", theme.MUTED),
        (route, theme.TEXT),
        ("\ndaemons  ", theme.MUTED),
        (f"{running}/{len(daemons)}", theme.TEXT),
    )


class StatusLine(Static):
    """A bounded two-row status region at the bottom of the shell."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(status_text({}), **kwargs)
        self._payload: dict[str, Any] | None = None
        self._eye: tuple[str, str, str] | None = None

    def set_snapshot(self, payload: dict[str, Any] | None) -> None:
        self._payload = payload
        self.update(status_text(payload, self._eye))

    def set_eye(self, mood: str, backend: str, note: str = "") -> None:
        """The eye's mood and backend; shown at the end of the ambient line."""
        if self._eye == (mood, backend, note):
            return
        self._eye = (mood, backend, note)
        self.update(status_text(self._payload, self._eye))

    message: str = ""  # the last message shown, for tests and for anything that wants to read it

    def set_message(self, message: str, *, kind: str = "muted") -> None:
        self.message = message
        colour = theme.DANGER if kind == "error" else theme.WARNING if kind == "warning" else theme.MUTED
        self.update(Text(message, style=colour))
