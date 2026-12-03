"""`faraday dashboard` — the Textual control plane.

The dashboard is a view over `state_view` and `repl.handle`: the machine, the
daemons, the providers, the stream, and the same conversation the terminal
harness has. Reads are the snapshot the REPL shows; writes go through
`dashboard.control`, which owns the rules and the `systemctl --user` calls.

The app is a view. Every refusal it can report ("that unit is not installed",
"plan mode") comes from the module underneath it, so the same answer is available
from the CLI and from a test without a terminal.
"""
from __future__ import annotations

import json
import os
import queue
import shlex
import threading
from contextlib import suppress
from typing import Any

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    RichLog,
    Select,
    Static,
    TabbedContent,
    TabPane,
    TextArea,
)

from .. import config as config_mod
from .. import paths
from .. import repl as repl_mod
from .. import state_view as state_view_mod
from .. import units as units_mod
from ..nebula_panel import NebulaPanel
from . import control
from .ipc import IpcError, Listener

REFRESH_S = 2.0
GPU_POLICIES = list(control.units_mod.GPU_POLICIES)


class DaemonEditor(ModalScreen[dict[str, Any] | None]):
    """Edit a daemon's command, cadence, approval tier and environment.

    The modal owns no rules. It builds a change set and asks `control.validate`,
    which merges and parses exactly as the write will; a refusal stays in this
    screen with the declaration untouched.
    """

    BINDINGS = (
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("ctrl+s", "save", "Save", show=False),
    )
    CSS = """
    DaemonEditor { align: center middle; background: #070B16 85%; }
    #editor-box {
        width: 84;
        height: auto;
        max-height: 90%;
        padding: 1 2;
        background: #0B132B;
        border: round #1E90FF;
    }
    #editor-title { height: 1; color: #FF6B1A; text-style: bold; }
    .editor-label { height: 1; margin-top: 1; color: #6E86A8; }
    #edit-command { height: 3; }
    #edit-cadence-tier { width: 20; }
    #edit-cadence-at { width: 12; }
    #edit-cadence-interval { width: 14; }
    #edit-approval { width: 20; }
    #edit-env { height: 7; }
    #editor-error { height: 2; color: #FF6B1A; }
    #editor-buttons { height: 3; align-horizontal: right; }
    #editor-buttons Button { margin-left: 2; }
    """

    def __init__(self, spec: dict[str, Any]) -> None:
        super().__init__()
        self.spec = spec

    def compose(self) -> ComposeResult:
        cadence = self.spec.get("cadence") or {}
        env = self.spec.get("env") or {}
        with Vertical(id="editor-box"):
            yield Static(f"Edit {self.spec.get('name')}", id="editor-title")
            yield Static("command (shell words)", classes="editor-label")
            yield Input(value=shlex.join(self.spec.get("command") or []), id="edit-command")
            yield Static("cadence", classes="editor-label")
            with Horizontal():
                yield Select(
                    [(tier, tier) for tier in units_mod.CADENCES],
                    value=cadence.get("tier", "continuous"),
                    allow_blank=False,
                    id="edit-cadence-tier",
                )
                yield Input(value=cadence.get("at", "02:30"), placeholder="HH:MM", id="edit-cadence-at")
                yield Input(
                    value=cadence.get("interval", "15min"),
                    placeholder="15min",
                    id="edit-cadence-interval",
                )
            yield Static("approval", classes="editor-label")
            yield Select(
                [(tier, tier) for tier in units_mod.APPROVALS],
                value=self.spec.get("approval", "smart"),
                allow_blank=False,
                id="edit-approval",
            )
            yield Static("env (KEY=VALUE per line; blank lines and # are ignored)", classes="editor-label")
            yield TextArea(
                "\n".join(f"{key}={value}" for key, value in env.items()),
                soft_wrap=True,
                show_line_numbers=False,
                id="edit-env",
            )
            yield Static("", id="editor-error")
            with Horizontal(id="editor-buttons"):
                yield Button("Cancel", id="editor-cancel")
                yield Button("Save", id="editor-save", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#edit-command", Input).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_save(self) -> None:
        self._save()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "editor-save":
            self._save()
        elif event.button.id == "editor-cancel":
            self.dismiss(None)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._save()

    def _save(self) -> None:
        tier = self.query_one("#edit-cadence-tier", Select).value
        approval = self.query_one("#edit-approval", Select).value
        try:
            result = {
                "command": self.query_one("#edit-command", Input).value,
                "cadence": {
                    "tier": tier if isinstance(tier, str) else "continuous",
                    "at": self.query_one("#edit-cadence-at", Input).value,
                    "interval": self.query_one("#edit-cadence-interval", Input).value,
                },
                "approval": approval if isinstance(approval, str) else "smart",
                "env": units_mod.parse_env(self.query_one("#edit-env", TextArea).text),
            }
            control.validate(self.spec["name"], **result)
        except (units_mod.UnitError, control.ControlError) as exc:
            self.query_one("#editor-error", Static).update(Text(str(exc), style="#FF6B1A"))
            return
        self.dismiss(result)


class NexusDashboard(App):
    """Fleet, conversation, daemons, providers and the stream in one screen."""

    TITLE = "FARADAY // CONTROL"
    SUB_TITLE = "local-first harness"
    CSS = """
    Screen { background: #070B16; color: #DCE7F5; }
    Header { background: #070B16; color: #FF6B1A; }
    #body { height: 1fr; }
    #rail {
        width: 36;
        min-width: 32;
        height: 1fr;
        padding: 0 1 0 0;
        background: #070B16;
        border-right: solid #14213D;
    }
    #rail-brand {
        height: 2;
        padding: 0 1;
        background: #070B16;
        color: #FF6B1A;
    }
    #nebula { height: 1fr; min-height: 12; }
    #rail-note {
        height: 4;
        padding: 0 1;
        color: #6E86A8;
        background: #070B16;
    }
    #workspace { width: 1fr; height: 1fr; }
    #status {
        height: auto;
        min-height: 4;
        padding: 0 1;
        background: #0B132B;
        border: round #14213D;
        color: #DCE7F5;
    }
    TabbedContent { height: 1fr; }
    TabPane { padding: 0 1; }
    DataTable { height: 1fr; background: #070B16; }
    DataTable > .datatable--header { background: #14213D; color: #FF6B1A; text-style: bold; }
    DataTable > .datatable--cursor { background: #1E90FF; color: #070B16; }
    DataTable > .datatable--odd-row { background: #0A1226; }
    #chat-pane { height: 1fr; }
    #chat-log {
        height: 1fr;
        background: #070B16;
        border: round #14213D;
        padding: 0 1;
        color: #DCE7F5;
    }
    #chat-live-wrap {
        height: auto;
        max-height: 10;
        margin: 0 0 0 0;
        background: #070B16;
        border: round #1E90FF;
        color: #DCE7F5;
    }
    #chat-live { height: auto; padding: 0 1; color: #DCE7F5; }
    #chat-input {
        height: 3;
        margin: 1 0 0 0;
        background: #0B132B;
        border: round #1E90FF;
        color: #F4F8FF;
    }
    #chat-input:focus { border: round #FF6B1A; }
    RichLog { height: 1fr; background: #070B16; border: round #14213D; padding: 0 1; }
    Footer { background: #070B16; color: #6E86A8; }
    """

    BINDINGS = (
        Binding("q", "quit_app", "Quit"),
        Binding("r", "refresh", "Refresh"),
        Binding("s", "start", "Start"),
        Binding("x", "stop", "Stop"),
        Binding("R", "restart", "Restart"),
        Binding("n", "run_now", "Run now"),
        Binding("l", "logs", "Logs"),
        Binding("c", "edit_daemon", "Edit daemon"),
        Binding("e", "cycle_policy", "GPU policy"),
        Binding("t", "ping", "Ping provider"),
        Binding("v", "toggle_provider", "Enable/disable"),
        Binding("u", "move_up", "Raise priority"),
        Binding("d", "move_down", "Lower priority"),
        Binding("a", "apply_units", "Write units"),
        Binding("ctrl+n", "toggle_nebula", "Nebula", priority=True),
        Binding("ctrl+q", "quit_app", "Quit", priority=True),
    )

    def __init__(
        self,
        cfg: dict[str, Any],
        *,
        socket_path: str | None = None,
        resume_id: str | None = None,
    ) -> None:
        super().__init__()
        self.cfg = cfg
        self.socket_path = socket_path or str(paths.socket_path())
        self.snap = None
        self._listener: Listener | None = None
        self._thread: threading.Thread | None = None
        self._fleet_keys: list[str] = []
        self._daemon_keys: list[str] = []
        self._provider_keys: list[str] = []
        self._nebula_wanted = True
        if resume_id:
            self._chat_state = repl_mod.load_state(cfg, resume_id, cwd=os.getcwd())
        else:
            self._chat_state = repl_mod.ReplState(cfg=cfg, cwd=os.getcwd())
        repl_mod.save_session(self._chat_state)
        self._chat_busy = False
        self._refresh_busy = False
        self._last_stream_key = ""
        self._chat_stream_queue: queue.Queue[str] = queue.Queue()
        self._chat_stream_buf = ""
        self._chat_streamed_any = False
        # The last dashboard edit, for the stream and the pilot tests.
        self._last_edit: dict[str, Any] | None = None
        self._last_edit_error = ""
        # A policy `ask` blocks the chat worker until the owner answers y/n.
        self._approval: tuple[threading.Event, dict[str, Any]] | None = None

    # -- layout ------------------------------------------------------------
    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="body"):
            with Vertical(id="rail"):
                yield Static(
                    Text.assemble(
                        ("GOD'S EYE\n", "bold #FF6B1A"),
                        ("the machine, watching itself", "#6E86A8"),
                    ),
                    id="rail-brand",
                )
                yield NebulaPanel(id="nebula")
                yield Static(
                    Text(
                        "Ctrl+N  hide or show the eye\n"
                        "Ask     one delegated turn\n"
                        "c       edit daemon fields\n"
                        "q       quit  ·  ?  help",
                        style="#6E86A8",
                    ),
                    id="rail-note",
                )
            with Vertical(id="workspace"):
                yield Static("starting", id="status")
                with TabbedContent(initial="tab-ask"):
                    with TabPane("Ask Faraday", id="tab-ask"), Vertical(id="chat-pane"):
                        yield RichLog(id="chat-log", wrap=True, markup=False, max_lines=2000)
                        with VerticalScroll(id="chat-live-wrap"):
                            yield Static("", id="chat-live")
                        yield Input(
                            placeholder="Ask Faraday, or type /help",
                            id="chat-input",
                        )
                    with TabPane("Fleet", id="tab-fleet"):
                        yield DataTable(id="fleet")
                    with TabPane("Daemons", id="tab-daemons"):
                        yield DataTable(id="daemons")
                    with TabPane("Providers", id="tab-providers"):
                        yield DataTable(id="providers")
                    with TabPane("Stream", id="tab-stream"):
                        yield RichLog(id="stream", wrap=False, max_lines=500)
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#fleet", DataTable).add_columns(
            "daemon", "state", "pid", "cadence", "next run", "gpu policy"
        )
        self.query_one("#daemons", DataTable).add_columns(
            "name", "unit", "enabled", "cadence", "approval", "gpu policy"
        )
        self.query_one("#providers", DataTable).add_columns(
            "provider", "family", "mode", "caps", "installed", "state", "cooldown"
        )
        self._chat_hello()
        if self._chat_state.resumed:
            self._chat_history()
        self.query_one("#chat-live-wrap").display = False
        self.query_one("#chat-input", Input).focus()
        self.set_interval(0.05, self._drain_chat_stream)
        self._set_nebula(True, announce=False)
        self._listener = Listener(self._ingest, path=self.socket_path)
        try:
            self._listener.bind()
            self._thread = threading.Thread(target=self._listener.serve_forever, daemon=True)
            self._thread.start()
        except (OSError, IpcError) as exc:
            self.log(f"dashboard socket unavailable: {exc}")
        self.refresh_state()
        self.set_interval(REFRESH_S, self.refresh_state)

    def on_unmount(self) -> None:
        if self._approval is not None:
            event, holder = self._approval
            holder["approved"] = False
            event.set()
            self._approval = None
        if self._listener is not None:
            self._listener.stop()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)

    # -- state -------------------------------------------------------------
    def _ingest(self, payload: dict[str, Any]) -> None:
        self.call_from_thread(self._apply, payload)

    def refresh_state(self) -> None:
        # The host probe includes nvidia-smi and provider checks. Do it in a
        # worker so the Nebula keeps turning while the snapshot is gathered.
        if self._refresh_busy:
            return
        self._refresh_busy = True
        self.run_worker(
            self._probe_state,
            name="state-probe",
            group="state",
            thread=True,
            exclusive=True,
            exit_on_error=False,
        )

    def _probe_state(self) -> None:
        try:
            payload = state_view_mod.snapshot(self.cfg).as_dict()
        except Exception as exc:  # noqa: BLE001 - a broken probe must not blank the screen
            try:
                self.call_from_thread(self._probe_failed, exc)
            except Exception:  # noqa: BLE001 - the screen may be closing
                return
            return
        try:
            self.call_from_thread(self._apply_and_mark, payload)
        except Exception:  # noqa: BLE001 - the screen may be closing
            return

    def _probe_failed(self, exc: Exception) -> None:
        self._refresh_busy = False
        self.query_one("#status", Static).update(f"snapshot failed: {type(exc).__name__}: {exc}")

    def _apply_and_mark(self, payload: dict[str, Any]) -> None:
        self._refresh_busy = False
        # Not published to the socket: that socket is this app's own listener,
        # so a publish here only re-applied the same snapshot a second time.
        self._apply(payload)

    def _status(self, payload: dict[str, Any]) -> Text:
        host = payload.get("host") or {}
        vram = ""
        if host.get("vram_used_mb") is not None and host.get("vram_total_mb"):
            vram = f"VRAM {host['vram_used_mb'] / 1024:.1f}/{host['vram_total_mb'] / 1024:.1f} GB"
        temp = f"{host['temp_c']:.0f}C" if host.get("temp_c") is not None else "temp ?"
        lease = payload.get("lease") or {}
        lease_text = f"lease {lease.get('owner')}" if lease else "lease free"
        daemon = payload.get("daemon") or {}
        paused = "  PAUSED" if daemon.get("paused") else ""
        running = sum(1 for row in payload.get("daemons") or [] if row.get("state") == "running")
        return Text.assemble(
            (str(payload.get("persona", "FARADAY")), "bold #FF6B1A"),
            ("  //  ", "#42618C"),
            (f"[{payload.get('mode')}]", "bold #00A3FF"),
            (" ", ""),
            (f"[{payload.get('perms')}]", "#8FB8E8"),
            ("   ", ""),
            (str(payload.get("route") or "no route"), "#F4F8FF"),
            ("   ", ""),
            (f"{vram or 'VRAM ?'}  {temp}", "#9FB3D1"),
            ("   ", ""),
            (lease_text, "#FFB37A"),
            ("   ", ""),
            (f"daemons {running}/{len(payload.get('daemons') or [])}", "#9FB3D1"),
            (paused, "bold #FF6B1A"),
            ("\n", ""),
            (
                f"GUI {payload.get('gui')}   ·   {str(payload.get('generated_at') or '')[:19].replace('T', ' ')}Z",
                "#6E86A8",
            ),
            (f"   ·   session {self._chat_state.session_id}", "#6E86A8"),
        )

    def _apply(self, payload: dict[str, Any]) -> None:
        self.snap = payload
        # `clear()` resets the cursor to row 0, and the snapshot refreshes every
        # two seconds. Without remembering the selected key, `u`/`d`/`s`/`x`
        # would act on whatever row happens to be first after a reload.
        previous_fleet = self._selected("fleet", self._fleet_keys)
        previous_daemon = self._selected("daemons", self._daemon_keys)
        previous_provider = self._selected("providers", self._provider_keys)
        self.query_one("#status", Static).update(self._status(payload))
        fleet = self.query_one("#fleet", DataTable)
        fleet.clear()
        self._fleet_keys = []
        for row in payload.get("daemons") or []:
            fleet.add_row(
                str(row.get("name")),
                str(row.get("state")),
                str(row.get("pid") or "-"),
                str(row.get("cadence")),
                str(row.get("next_run") or "-"),
                str(row.get("gpu_policy")),
            )
            self._fleet_keys.append(str(row.get("name")))
        self._restore_selection(fleet, self._fleet_keys, previous_fleet)
        daemons = self.query_one("#daemons", DataTable)
        daemons.clear()
        self._daemon_keys = []
        for row in payload.get("daemons") or []:
            daemons.add_row(
                str(row.get("name")),
                str(row.get("unit")),
                "yes" if row.get("enabled") else "no",
                str(row.get("cadence")),
                str(row.get("approval")),
                str(row.get("gpu_policy")),
            )
            self._daemon_keys.append(str(row.get("name")))
        self._restore_selection(daemons, self._daemon_keys, previous_daemon)
        providers = self.query_one("#providers", DataTable)
        providers.clear()
        self._provider_keys = []
        for row in payload.get("providers") or []:
            providers.add_row(
                str(row.get("name")),
                str(row.get("family")),
                str(row.get("mode")),
                ", ".join(row.get("capabilities") or []) or "-",
                "yes" if row.get("installed") else "no",
                str(row.get("state")),
                f"{row.get('cooldown_s')}s" if row.get("cooldown_s") else "-",
            )
            self._provider_keys.append(str(row.get("name")))
        self._restore_selection(providers, self._provider_keys, previous_provider)
        stream = self.query_one("#stream", RichLog)
        journal = payload.get("journal") or []
        if journal:
            entry = journal[-1]
            # The snapshot refreshes every two seconds. Writing the tail row
            # unconditionally turns the Stream pane into the same line repeated
            # hundreds of times, so append only when the journal actually moved.
            key = json.dumps(entry, sort_keys=True, default=str)
            if key != self._last_stream_key:
                self._last_stream_key = key
                line = f"{str(entry.get('at') or '')[:19]} {entry.get('kind') or entry.get('job') or '?'} {entry.get('outcome') or entry.get('ok') or ''}"
                stream.write(Text(line, style="#9FB3D1"))

    # -- conversation ------------------------------------------------------
    def _chat_write(self, renderable: Text) -> None:
        self.query_one("#chat-log", RichLog).write(renderable)

    def _chat_hello(self) -> None:
        self._chat_write(
            Text.assemble(
                ("FARADAY", "bold #FF6B1A"),
                ("  //  ", "#42618C"),
                ("local-first harness\n", "bold #DCE7F5"),
                ("One line is one delegated turn.  ", "#9FB3D1"),
                ("/help", "bold #00A3FF"),
                (" lists commands.  ", "#9FB3D1"),
                ("Ctrl+N", "bold #00A3FF"),
                (" toggles the Nebula.\n", "#9FB3D1"),
                (f"session {self._chat_state.session_id}", "#6E86A8"),
                ("  ·  resume with ", "#6E86A8"),
                (f"faraday dashboard --resume {self._chat_state.session_id}\n", "#00A3FF"),
                ("This is the same conversation path as `faraday repl`.", "#6E86A8"),
            )
        )

    def _chat_history(self) -> None:
        if not self._chat_state.transcript:
            return
        self._chat_write(
            Text(
                f"resumed {self._chat_state.session_id} — {len(self._chat_state.transcript)} saved messages",
                style="#00A3FF",
            )
        )
        for message in self._chat_state.transcript:
            role = message.get("role")
            body = str(message.get("content") or "").strip()
            if role not in ("user", "assistant") or not body:
                continue
            label = "YOU  " if role == "user" else "FARADAY  "
            style = "bold #00A3FF" if role == "user" else "bold #FF6B1A"
            self._chat_write(Text.assemble((label, style), (body, "#DCE7F5")))

    def _set_nebula(self, visible: bool, *, announce: bool = True) -> None:
        self._nebula_wanted = visible
        self._fit_rail()
        if announce:
            self._chat_write(
                Text(
                    "Nebula visible." if visible else "Nebula hidden — Ctrl+N brings it back.",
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

    def action_toggle_nebula(self) -> None:
        self._set_nebula(not self._nebula_wanted)

    def _approve_from_worker(
        self, decision: repl_mod.session_mod.Decision, action: str
    ) -> bool:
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
        self._chat_write(
            Text.assemble(
                ("APPROVAL  ", "bold #FFB37A"),
                (f"{action} needs consent: {decision.reason}\n", "#DCE7F5"),
                (f"rule {decision.rule}  ·  type y to run it, n to leave everything untouched", "#6E86A8"),
            )
        )
        prompt = self.query_one("#chat-input", Input)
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
            self._chat_write(Text("type y or n. nothing runs until you answer.", style="#FFB37A"))
            return
        self._approval = None
        event.set()
        self.query_one("#chat-input", Input).placeholder = "Ask Faraday, or type /help"
        self._chat_write(
            Text.assemble(
                ("APPROVAL  ", "bold #FFB37A"),
                (f"{holder['action']}: approved" if holder["approved"] else f"{holder['action']}: declined", "#DCE7F5"),
            )
        )

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "chat-input":
            return
        line = event.value.strip()
        event.input.value = ""
        if not line:
            return
        if self._approval is not None:
            self._resolve_approval(line)
            return
        if line.lower() in ("/nebula", "/nebula on", "/nebula off"):
            lowered = line.lower()
            target = not self._nebula_wanted if lowered == "/nebula" else lowered.endswith("on")
            self._set_nebula(target)
            return
        self._chat_write(Text.assemble(("YOU  ", "bold #00A3FF"), (line, "#F4F8FF")))
        if self._chat_busy:
            self._chat_write(Text("FARADAY is already working on the previous line.", style="#FFB37A"))
            return
        self._chat_busy = True
        self._set_chat_busy(True)
        self._begin_chat_stream()
        self.query_one("#nebula", NebulaPanel).set_mood("thinking")
        self.run_worker(
            lambda value=line: self._chat_turn(value),
            name="faraday-chat",
            thread=True,
            exclusive=True,
            exit_on_error=False,
        )

    def _set_chat_busy(self, busy: bool) -> None:
        prompt = self.query_one("#chat-input", Input)
        # Left editable so `/nebula off` can be submitted during a live turn;
        # any other line is refused by the `_chat_busy` check.
        prompt.disabled = False
        prompt.placeholder = "Faraday is working…" if busy else "Ask Faraday, or type /help"
        if not busy:
            prompt.focus()

    def _chat_stream_delta(self, chunk: str) -> None:
        if chunk:
            self._chat_stream_queue.put(chunk)

    def _begin_chat_stream(self) -> None:
        self._chat_stream_buf = ""
        self._chat_streamed_any = False
        while True:
            try:
                self._chat_stream_queue.get_nowait()
            except queue.Empty:
                break
        self.query_one("#chat-live-wrap").display = False
        self.query_one("#chat-live", Static).update("")

    def _drain_chat_stream(self) -> None:
        chunks: list[str] = []
        while True:
            try:
                chunks.append(self._chat_stream_queue.get_nowait())
            except queue.Empty:
                break
        if not chunks:
            return
        self._chat_streamed_any = True
        self._chat_stream_buf += "".join(chunks)
        self.query_one("#chat-live-wrap").display = True
        self.query_one("#chat-live", Static).update(
            Text.assemble(
                ("FARADAY  ", "bold #FF6B1A"),
                ("\n", ""),
                (self._chat_stream_buf, "#DCE7F5"),
            )
        )
        with suppress(Exception):
            self.query_one("#chat-live-wrap", VerticalScroll).scroll_end(animate=False)
        self.query_one("#nebula", NebulaPanel).stream(self._chat_stream_buf)

    def _chat_turn(self, line: str) -> None:
        try:
            result = repl_mod.handle(
                self._chat_state,
                line,
                on_delta=self._chat_stream_delta,
                approve=self._approve_from_worker,
            )
        except Exception as exc:  # noqa: BLE001 - one bad line must not end the screen
            result = {"ok": False, "output": f"{type(exc).__name__}: {exc}", "exit": False}
        try:
            self.call_from_thread(self._chat_done, line, result)
        except Exception:  # noqa: BLE001 - the screen may have closed mid-turn
            return

    def _chat_done(self, line: str, result: dict[str, Any]) -> None:
        self._drain_chat_stream()
        self.query_one("#chat-live-wrap").display = False
        self._chat_busy = False
        self._set_chat_busy(False)
        policy = result.get("policy") or {}
        if policy:
            if policy.get("ask"):
                verdict = "approved" if policy.get("approved") else "declined"
            else:
                verdict = "allowed" if policy.get("allowed") else "refused"
            self._chat_write(Text(f"policy  {policy.get('rule')}  {verdict}", style="#6E86A8"))
        for notice in result.get("hooks") or []:
            self._chat_write(Text(str(notice), style="#6E86A8"))
        output = str(result.get("output") or "").strip()
        if output:
            self._chat_write(
                Text.assemble(
                    ("FARADAY  ", "bold #FF6B1A"),
                    ("" if result.get("ok", True) else "  [refused]", "#FF8A65"),
                    ("\n", ""),
                    (output, "#DCE7F5"),
                )
            )
        panel = self.query_one("#nebula", NebulaPanel)
        if result.get("ok", True):
            caption = " ".join(output.split())[:150] or "done."
            if self._chat_streamed_any:
                panel.stream(caption)
            else:
                panel.speak(caption)
        else:
            panel.set_mood("thermal_alert")
        if line.startswith("/") and not self._chat_streamed_any:
            panel.set_mood("idle")
        self.refresh_state()
        if result.get("exit"):
            self.exit()

    # -- selection ---------------------------------------------------------
    def _restore_selection(
        self, table: DataTable, keys: list[str], previous: str | None
    ) -> None:
        if not previous or previous not in keys:
            return
        try:
            table.move_cursor(row=keys.index(previous), column=0, animate=False)
        except Exception:  # noqa: BLE001 - a table that is not laid out yet
            return

    def _selected(self, table: str, keys: list[str]) -> str | None:
        widget = self.query_one(f"#{table}", DataTable)
        try:
            index = widget.cursor_row
        except Exception:  # noqa: BLE001 - no rows yet
            return None
        return keys[index] if 0 <= index < len(keys) else None

    def _daemon(self) -> str | None:
        return self._selected("daemons", self._daemon_keys)

    def _provider(self) -> str | None:
        return self._selected("providers", self._provider_keys)

    # -- actions -----------------------------------------------------------
    def action_quit_app(self) -> None:
        self.exit()

    def action_refresh(self) -> None:
        self.refresh_state()

    def _daemon_action(self, verb: str) -> None:
        name = self._daemon()
        if not name:
            return
        try:
            result = control.action(name, verb)
        except control.ControlError as exc:
            self.query_one("#status", Static).update(str(exc))
            return
        self.query_one("#stream", RichLog).write(
            Text(
                f"{verb} {name}: {'ok' if result.get('ok') else result.get('reason') or result.get('stderr')}",
                style="#9FB3D1",
            )
        )
        self.refresh_state()

    def action_start(self) -> None:
        self._daemon_action("start")

    def action_stop(self) -> None:
        self._daemon_action("stop")

    def action_restart(self) -> None:
        self._daemon_action("restart")

    def action_run_now(self) -> None:
        self._daemon_action("run-now")

    def action_logs(self) -> None:
        name = self._daemon()
        if not name:
            return
        result = control.logs(name)
        self.query_one("#stream", RichLog).write(Text(str(result.get("text") or result), style="#9FB3D1"))

    def action_edit_daemon(self) -> None:
        name = self._daemon()
        if not name:
            self._edit_refused("no daemon selected")
            return
        try:
            spec = control.current(name)
        except Exception as exc:  # noqa: BLE001 - the editor's refusals are data
            self._edit_refused(f"cannot edit {name}: {exc}")
            return
        self.push_screen(
            DaemonEditor(spec),
            lambda result, name=name: self._commit_daemon_edit(name, result),
        )

    def _edit_refused(self, message: str) -> None:
        self._last_edit = None
        self._last_edit_error = message
        self.query_one("#stream", RichLog).write(
            Text(f"edit refused: {message}", style="bold #FF6B1A")
        )
        self.query_one("#status", Static).update(Text(message, style="#FF6B1A"))
        with suppress(Exception):
            self.notify(message, severity="error", timeout=8)

    def _commit_daemon_edit(self, name: str, result: dict[str, Any] | None) -> None:
        if result is None:
            return
        try:
            report = control.edit(name, **result)
        except Exception as exc:  # noqa: BLE001 - a refusal must not end the screen
            self._edit_refused(f"{type(exc).__name__}: {exc}")
            return
        self._last_edit = {"name": name, **report}
        self._last_edit_error = ""
        apply = report.get("apply") or {}
        changed = apply.get("written") or []
        failed = apply.get("failed") or []
        if failed:
            line = f"edit {name}: applied with failures: {failed}"
            style = "bold #FF6B1A"
        else:
            line = f"edit {name}: wrote {', '.join(changed) if changed else 'nothing (already current)'}"
            style = "#9FB3D1"
        self.query_one("#stream", RichLog).write(Text(line, style=style))
        self.refresh_state()

    def action_cycle_policy(self) -> None:
        name = self._daemon()
        if not name:
            return
        current = None
        for row in (self.snap or {}).get("daemons") or []:
            if row.get("name") == name:
                current = row.get("gpu_policy")
        index = GPU_POLICIES.index(current) if current in GPU_POLICIES else -1
        new = GPU_POLICIES[(index + 1) % len(GPU_POLICIES)]
        try:
            result = control.edit(name, gpu_policy=new)
        except Exception as exc:  # noqa: BLE001 - a refusal must not end the screen
            self._edit_refused(f"{type(exc).__name__}: {exc}")
            return
        self.query_one("#stream", RichLog).write(
            Text(f"{name}: gpu policy -> {new} ({'applied' if result.get('ok') else result['apply'].get('failed')})", style="#9FB3D1")
        )
        self.refresh_state()

    def action_ping(self) -> None:
        name = self._provider()
        if not name:
            return
        result = control.ping_cfg(self.cfg, name)
        self.query_one("#stream", RichLog).write(
            Text(
                f"ping {name}: {'ok' if result.get('ok') else result.get('reason')} {result.get('version') or ''}".strip(),
                style="#9FB3D1",
            )
        )

    def action_toggle_provider(self) -> None:
        name = self._provider()
        if not name:
            return
        result = control.toggle_provider(self.cfg, name)
        self.query_one("#stream", RichLog).write(
            Text(f"{name}: {'enabled' if result['enabled'] else 'disabled'}", style="#9FB3D1")
        )
        self.refresh_state()

    def action_move_up(self) -> None:
        name = self._provider()
        if name:
            control.move_provider(self.cfg, name, direction=-1)
            self.refresh_state()

    def action_move_down(self) -> None:
        name = self._provider()
        if name:
            control.move_provider(self.cfg, name, direction=1)
            self.refresh_state()

    def action_apply_units(self) -> None:
        result = control.apply_all()
        self.query_one("#stream", RichLog).write(Text(f"units apply: {result}", style="#9FB3D1"))
        self.refresh_state()


def run(
    cfg: dict[str, Any] | None = None,
    *,
    socket_path: str | None = None,
    resume_id: str | None = None,
) -> int:
    loaded = cfg or config_mod.load()
    paths.ensure()
    NexusDashboard(loaded, socket_path=socket_path, resume_id=resume_id).run()
    return 0
