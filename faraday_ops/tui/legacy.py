"""`faraday repl` — the full-screen harness.

This is the interactive face of the same modules the daemon uses. It is a view
over `repl.handle`, not a second agent loop: a plain line is one delegated turn,
a slash command is the operator surface, and the Nebula is decoration that
reports what the turn is doing. The line-mode REPL remains available with
`--no-tui`, `--exec`, or when stdout/stdin is not a terminal.
"""
from __future__ import annotations

import contextlib
import os
import queue
import sys
import threading
from pathlib import Path
from typing import Any

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Footer, Header, Input, RichLog, Static

from .. import repl as repl_mod
from ..nebula_panel import NebulaPanel

CSS = """
Screen {
    background: #070B16;
    color: #DCE7F5;
}
Header {
    background: #070B16;
    color: #FF6B1A;
}
#body {
    height: 1fr;
}
#rail {
    width: 46;
    min-width: 36;
    height: 1fr;
    background: #070B16;
    border-right: solid #14213D;
    padding: 0 1 0 0;
}
#rail-brand {
    height: 2;
    padding: 0 1;
    color: #FF6B1A;
}
#nebula {
    height: 1fr;
}
#rail-note {
    height: 3;
    padding: 0 1;
    color: #6E86A8;
}
#workspace {
    width: 1fr;
    height: 1fr;
}
#status {
    height: auto;
    min-height: 4;
    padding: 0 1;
    background: #0B132B;
    border: round #14213D;
    color: #DCE7F5;
}
#transcript {
    height: 1fr;
    margin: 1 0 0 0;
    padding: 0 1;
    background: #070B16;
    border: round #14213D;
    color: #DCE7F5;
}
#live-wrap {
    height: auto;
    max-height: 12;
    margin: 0 0 0 0;
    padding: 0 1;
    background: #070B16;
    border: round #1E90FF;
    color: #DCE7F5;
}
#live {
    height: auto;
    padding: 0 1;
    color: #DCE7F5;
}
#prompt {
    height: 3;
    margin: 1 0 0 0;
    background: #0B132B;
    border: round #1E90FF;
    color: #F4F8FF;
}
#prompt:focus {
    border: round #FF6B1A;
}
Footer {
    background: #070B16;
    color: #6E86A8;
}
"""


def _one_line(value: Any, limit: int = 118) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _status_text(state: repl_mod.ReplState) -> Text:
    try:
        snap = state.snapshot()
    except Exception as exc:  # noqa: BLE001 - a broken probe must not blank the screen
        return Text(f"snapshot unavailable: {type(exc).__name__}: {exc}", style="#FF8A65")

    host = snap.host
    vram = (
        f"{host.vram_used_mb / 1024:.1f}/{host.vram_total_mb / 1024:.1f} GB"
        if host.vram_used_mb is not None and host.vram_total_mb
        else "VRAM ?"
    )
    temp = f"{host.temp_c:.0f}°C" if host.temp_c is not None else "?°C"
    running = sum(1 for row in snap.daemons if row.state == "running")
    lease = f"lease {snap.lease.get('owner')}" if snap.lease else "lease free"
    daemon = snap.daemon or {}
    paused = "  PAUSED" if daemon.get("paused") else ""
    route = snap.route or "no route"
    return Text.assemble(
        ("FARADAY", "bold #FF6B1A"),
        ("  //  ", "#42618C"),
        (f"[{snap.mode}]", "bold #00A3FF"),
        (" ", ""),
        (f"[{snap.perms}]", "#8FB8E8"),
        ("   ", ""),
        (route, "#F4F8FF"),
        ("   ", ""),
        (f"{vram}  {temp}", "#9FB3D1"),
        ("   ", ""),
        (lease, "#FFB37A"),
        ("   ", ""),
        (f"daemons {running}/{len(snap.daemons)}", "#9FB3D1"),
        (paused, "bold #FF6B1A"),
        ("\n", ""),
        (f"GUI {snap.gui}   ·   {snap.generated_at[:19].replace('T', ' ')}Z", "#6E86A8"),
        (f"   ·   session {state.session_id}", "#6E86A8"),
    )


class FaradayTUI(App[None]):
    """The owner-facing harness: conversation, commands and the eye."""

    TITLE = "FARADAY"
    SUB_TITLE = "local-first harness"
    CSS = CSS

    BINDINGS = (
        Binding("ctrl+n", "toggle_nebula", "Nebula", priority=True),
        Binding("ctrl+l", "clear_transcript", "Clear", priority=False),
        Binding("ctrl+q", "quit_app", "Quit", priority=True),
    )

    def __init__(
        self,
        state: repl_mod.ReplState,
        *,
        nebula: bool = True,
        cwd: str | os.PathLike[str] | None = None,
    ) -> None:
        super().__init__()
        self.state = state
        self._cwd = str(Path(cwd).resolve()) if cwd else state.cwd
        self.state.cwd = self._cwd
        self._nebula_wanted = bool(nebula)
        self._busy = False
        self._status_busy = False
        # Streaming crosses from the worker thread to the UI through a queue,
        # so a fast token provider cannot block the render loop on a paint.
        self._stream_queue: queue.Queue[str] = queue.Queue()
        self._stream_buf = ""
        self._streamed_any = False
        # Set while a policy `ask` is waiting for the owner's y/n. The worker
        # thread blocks on the event; the UI thread owns the prompt.
        self._approval: tuple[threading.Event, dict[str, Any]] | None = None

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="body"):
            with Vertical(id="rail"):
                yield Static(
                    Text.assemble(
                        ("GOD'S EYE NEBULA\n", "bold #FF6B1A"),
                        ("the eye follows the turn", "#6E86A8"),
                    ),
                    id="rail-brand",
                )
                yield NebulaPanel(id="nebula")
                yield Static(
                    Text("Ctrl+N  show or hide the eye\n/help   the operator surface", style="#6E86A8"),
                    id="rail-note",
                )
            with Vertical(id="workspace"):
                yield Static("starting", id="status")
                yield RichLog(id="transcript", wrap=True, markup=False, max_lines=4000)
                with VerticalScroll(id="live-wrap"):
                    yield Static("", id="live")
                yield Input(
                    placeholder="Ask Faraday, or type /help",
                    id="prompt",
                )
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#prompt", Input).focus()
        self.query_one("#live-wrap").display = False
        self._write_welcome()
        if self.state.resumed:
            self._write_history()
        self._refresh_status()
        self.set_interval(4.0, self._refresh_status)
        self.set_interval(0.05, self._drain_stream)
        self._set_nebula(self._nebula_wanted, announce=False)

    def _write(self, renderable: Text) -> None:
        self.query_one("#transcript", RichLog).write(renderable)

    def _write_welcome(self) -> None:
        self._write(
            Text.assemble(
                ("FARADAY", "bold #FF6B1A"),
                ("  //  ", "#42618C"),
                ("local-first harness\n", "bold #DCE7F5"),
                ("A plain line is one delegated turn.  ", "#9FB3D1"),
                ("/help", "bold #00A3FF"),
                (" lists the operator surface.  ", "#9FB3D1"),
                ("Ctrl+N", "bold #00A3FF"),
                (" hides or shows the eye.\n", "#9FB3D1"),
                (f"session {self.state.session_id}", "#6E86A8"),
                ("  ·  resume with ", "#6E86A8"),
                (f"faraday repl --resume {self.state.session_id}\n", "#00A3FF"),
                ("The eye is decoration, never state: it says what the turn is doing.\n", "#6E86A8"),
            )
        )

    def _write_history(self) -> None:
        if not self.state.transcript:
            return
        self._write(
            Text(
                f"resumed {self.state.session_id} — {len(self.state.transcript)} saved messages",
                style="#00A3FF",
            )
        )
        for message in self.state.transcript:
            role = message.get("role")
            body = str(message.get("content") or "").strip()
            if role not in ("user", "assistant") or not body:
                continue
            label = "YOU" if role == "user" else "FARADAY"
            style = "bold #00A3FF" if role == "user" else "bold #FF6B1A"
            self._write(Text.assemble((f"{label}  ", style), (body, "#DCE7F5")))

    def _stream_delta(self, chunk: str) -> None:
        if chunk:
            self._stream_queue.put(chunk)

    def _begin_stream(self) -> None:
        self._stream_buf = ""
        self._streamed_any = False
        while True:
            try:
                self._stream_queue.get_nowait()
            except queue.Empty:
                break
        self.query_one("#live-wrap").display = False
        self.query_one("#live", Static).update("")

    def _drain_stream(self) -> None:
        chunks: list[str] = []
        while True:
            try:
                chunks.append(self._stream_queue.get_nowait())
            except queue.Empty:
                break
        if not chunks:
            return
        self._streamed_any = True
        self._stream_buf += "".join(chunks)
        self.query_one("#live-wrap").display = True
        self.query_one("#live", Static).update(
            Text.assemble(
                ("FARADAY  ", "bold #FF6B1A"),
                ("\n", ""),
                (self._stream_buf, "#DCE7F5"),
            )
        )
        with contextlib.suppress(Exception):
            self.query_one("#live-wrap", VerticalScroll).scroll_end(animate=False)
        self.query_one("#nebula", NebulaPanel).stream(self._stream_buf)

    def _refresh_status(self) -> None:
        # `snapshot()` can call nvidia-smi and provider probes. Keep that off the
        # UI thread so the eye never stutters while the machine is read.
        if not self.is_running or self._status_busy:
            return
        self._status_busy = True
        self.run_worker(
            self._probe_status,
            name="status-probe",
            group="status",
            thread=True,
            exclusive=True,
            exit_on_error=False,
        )

    def _probe_status(self) -> None:
        text = _status_text(self.state)
        try:
            self.call_from_thread(self._apply_status, text)
        except Exception:  # noqa: BLE001 - the screen may be closing
            return

    def _apply_status(self, text: Text) -> None:
        self._status_busy = False
        try:
            self.query_one("#status", Static).update(text)
        except Exception:  # noqa: BLE001 - the screen may be closing
            return

    def _set_nebula(self, visible: bool, *, announce: bool = True) -> None:
        self._nebula_wanted = visible
        self._fit_rail()
        if announce:
            self._write(
                Text(
                    "nebula visible" if visible else "nebula hidden — Ctrl+N brings it back",
                    style="#6E86A8",
                )
            )

    def _fit_rail(self, width: int | None = None) -> None:
        w = self.size.width if width is None else width
        show = self._nebula_wanted and w >= 100
        self.query_one("#rail").display = show
        panel = self.query_one("#nebula", NebulaPanel)
        panel.set_paused(not show)
        if show:
            panel.set_mood("listening")

    def on_resize(self, event: Any) -> None:
        self._fit_rail(event.size.width)

    def _toggle_nebula(self) -> bool:
        return not self._nebula_wanted

    def action_toggle_nebula(self) -> None:
        self._set_nebula(self._toggle_nebula())

    def action_clear_transcript(self) -> None:
        self.query_one("#transcript", RichLog).clear()
        self._write(Text("screen cleared", style="#6E86A8"))

    def on_input_submitted_clear(self) -> None:
        self.query_one("#transcript", RichLog).clear()

    def action_quit_app(self) -> None:
        self.exit()

    def on_unmount(self) -> None:
        # A worker may be blocked on consent. Close the screen, not the thread.
        if self._approval is not None:
            event, holder = self._approval
            holder["approved"] = False
            event.set()
            self._approval = None

    def _approve_from_worker(
        self, decision: repl_mod.session_mod.Decision, action: str
    ) -> bool:
        """Run on the worker thread: show the prompt, wait for the owner."""
        event = threading.Event()
        holder: dict[str, Any] = {"approved": False, "action": action}
        try:
            self.call_from_thread(self._ask_approval, decision, action, event, holder)
        except Exception:  # noqa: BLE001 - the screen closed before the prompt
            return False
        # A prompt nobody answers is a refusal, not a worker parked forever.
        if not event.wait(timeout=300.0):
            holder["approved"] = False
        return bool(holder["approved"])

    def _ask_approval(
        self,
        decision: repl_mod.session_mod.Decision,
        action: str,
        event: threading.Event,
        holder: dict[str, Any],
    ) -> None:
        self._approval = (event, holder)
        self._write(
            Text.assemble(
                ("APPROVAL  ", "bold #FFB37A"),
                (f"{action} needs consent: {decision.reason}\n", "#DCE7F5"),
                (f"rule {decision.rule}  ·  type y to run it, n to leave everything untouched", "#6E86A8"),
            )
        )
        prompt = self.query_one("#prompt", Input)
        prompt.placeholder = "approve? y / n"
        prompt.focus()

    def _resolve_approval(self, answer: str) -> None:
        pending = self._approval
        if pending is None:
            return
        event, holder = pending
        lowered = answer.lower()
        if lowered in ("y", "yes", "approve"):
            holder["approved"] = True
        elif lowered in ("n", "no", "decline"):
            holder["approved"] = False
        else:
            self._write(Text("type y or n. nothing runs until you answer.", style="#FFB37A"))
            return
        self._approval = None
        event.set()
        self.query_one("#prompt", Input).placeholder = "Ask Faraday, or type /help"
        self._write(
            Text.assemble(
                ("APPROVAL  ", "bold #FFB37A"),
                (f"{holder['action']}: approved" if holder["approved"] else f"{holder['action']}: declined", "#DCE7F5"),
            )
        )

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "prompt":
            return
        line = event.value.strip()
        event.input.value = ""
        if not line:
            return
        if self._approval is not None:
            self._resolve_approval(line)
            return

        if line.lower() in ("/clear", "/cls"):
            self.on_input_submitted_clear()
            return
        if line.lower() in ("/nebula", "/nebula on", "/nebula off"):
            target = line.lower().endswith("off") is False and line.lower() != "/nebula"
            if line.lower() == "/nebula":
                target = not self._nebula_wanted
            self._set_nebula(target)
            return

        self._write(
            Text.assemble(
                ("YOU  ", "bold #00A3FF"),
                (line, "#F4F8FF"),
            )
        )
        if self._busy:
            self._write(Text("FARADAY is already working on the previous line.", style="#FFB37A"))
            return

        self._busy = True
        self._set_busy(True)
        self._begin_stream()
        self.query_one("#nebula", NebulaPanel).set_mood("thinking")
        self.run_worker(
            lambda value=line: self._run_line(value),
            name="faraday-turn",
            thread=True,
            exclusive=True,
            exit_on_error=False,
        )

    def _set_busy(self, busy: bool) -> None:
        prompt = self.query_one("#prompt", Input)
        # The prompt stays editable so `/nebula off` can be submitted while the
        # turn is in flight. Non-toggle lines are refused by the `_busy` check.
        prompt.disabled = False
        prompt.placeholder = "Faraday is working…" if busy else "Ask Faraday, or type /help"
        if not busy:
            prompt.focus()

    def _run_line(self, line: str) -> None:
        try:
            result = repl_mod.handle(
                self.state,
                line,
                on_delta=self._stream_delta,
                approve=self._approve_from_worker,
            )
        except Exception as exc:  # noqa: BLE001 - one bad line must not end the screen
            result = {"ok": False, "output": f"{type(exc).__name__}: {exc}", "exit": False}
        try:
            self.call_from_thread(self._finish_line, line, result)
        except Exception:  # noqa: BLE001 - the reader closed the screen mid-turn
            return

    def _finish_line(self, line: str, result: dict[str, Any]) -> None:
        self._drain_stream()
        self.query_one("#live-wrap").display = False
        self._busy = False
        self._set_busy(False)
        self._refresh_status()
        policy = result.get("policy") or {}
        if policy:
            if policy.get("ask"):
                verdict = "approved" if policy.get("approved") else "declined"
            else:
                verdict = "allowed" if policy.get("allowed") else "refused"
            self._write(Text(f"policy  {policy.get('rule')}  {verdict}", style="#6E86A8"))
        output = str(result.get("output") or "").strip()
        if output:
            self._write(
                Text.assemble(
                    ("FARADAY  ", "bold #FF6B1A"),
                    ("" if result.get("ok", True) else "  [refused]", "#FF8A65"),
                    ("\n", ""),
                    (output, "#DCE7F5"),
                )
            )
        if result.get("exit"):
            self.exit()
            return
        panel = self.query_one("#nebula", NebulaPanel)
        if result.get("ok", True):
            caption = _one_line(output, 150) or "done."
            if self._streamed_any:
                panel.stream(caption)
            else:
                panel.speak(caption)
        else:
            panel.set_mood("thermal_alert")
        # `/status` is a read, not a turn: keep the eye quiet after it.
        if line.startswith("/") and not self._streamed_any:
            panel.set_mood("idle")


def run(
    state: repl_mod.ReplState,
    *,
    nebula: bool = True,
    cwd: str | os.PathLike[str] | None = None,
) -> int:
    FaradayTUI(state, nebula=nebula, cwd=cwd).run()
    return 0


def run_if_interactive(
    state: repl_mod.ReplState,
    *,
    nebula: bool = True,
    cwd: str | os.PathLike[str] | None = None,
) -> bool:
    """Start the TUI when both ends are a terminal. Returns False to fall back."""
    if os.environ.get("FARADAY_TUI", "1").strip().lower() in ("0", "false", "no", "off"):
        return False
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return False
    run(state, nebula=nebula, cwd=cwd)
    return True
