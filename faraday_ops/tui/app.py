"""The Faraday Console: a minimal conversation-first Textual application."""
from __future__ import annotations

import contextlib
import os
import queue
import sys
import threading
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from rich.console import ColorSystem
from rich.text import Text
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from .. import config as config_mod
from .. import desktop as desktop_mod
from .. import eye_publish
from .. import state as nebula_state
from ..eye import launch as eye_launch
from .. import history as history_mod
from ..eye_mood import LEGACY as EYE_LEGACY
from .. import mood as mood_mod
from .. import paths
from .. import repl as repl_mod
from .. import state_view as state_view_mod
from ..workbench.client import WorkbenchClient, WorkbenchClientError
from ..workbench.service import WorkbenchService
from ..workbench.workspaces import WorkspaceError, WorkspaceService
from . import theme
from .completion import Completer
from .views.agents import AgentsView
from .views.automations import AutomationsView
from .views.chat import ChatView
from .views.editor import EditorView
from .views.logs import LogsView
from .views.mcp import McpView
from .views.plugins import PluginsView
from .views.runs import RunsView
from .views.settings import SettingsView
from .views.work import WorkView
from .widgets.approval import ApprovalScreen
from .widgets.command_palette import CommandPalette
from .widgets.composer import ComposerInput
from .widgets.header import ConsoleHeader
from .widgets.history_search import HistorySearch
from .widgets.status import StatusLine, system_text
from .widgets.wallpaper import (
    MODES,
    PANEL_MID,
    PANEL_MIN_WIDTH,
    PANEL_WIDE,
    WallpaperPanel,
)


def _terminal_claims_truecolor() -> bool:
    """Does the terminal advertise 24-bit colour?

    Rich's detection only knows COLORTERM and a table of `TERM-*` suffixes; a
    terminal that says `xterm-direct` or `-truecolor` was falling through to
    16 colours, which turned the wallpaper into mud. The advertisement wins.
    """
    colourterm = os.environ.get("COLORTERM", "").strip().lower()
    term = os.environ.get("TERM", "").strip().lower()
    return colourterm in ("truecolor", "24bit") or term.endswith(("-direct", "-truecolor"))


def _failure_eye(result: dict[str, Any]) -> str:
    """The eye's mood for a failed line: alert only for a guard's stop."""
    policy = result.get("policy") or {}
    if isinstance(policy, dict) and policy.get("allowed") is False:
        return "alert"  # refused by the sandbox or the permission rules
    rule = str(result.get("rule") or "")
    if rule.startswith("budget.") or "thermal" in rule:
        return "alert"
    return "concerned"


def _idle_sleep_s(cfg: dict[str, Any]) -> float:
    """How quiet a session must be before the eye sleeps; one config value."""
    try:
        value = float(
            config_mod.get(
                cfg, "harness", "idle_sleep_s", default=mood_mod.DEFAULT_IDLE_AFTER_S
            )
        )
    except (TypeError, ValueError):
        return mood_mod.DEFAULT_IDLE_AFTER_S
    return value if value > 0 else mood_mod.DEFAULT_IDLE_AFTER_S


VIEW_LABELS = {
    "chat": "Chat",
    "runs": "Runs",
    "work": "Work",
    "automations": "Automations",
    "agents": "Agents",
    "mcp": "MCP",
    "plugins": "Plugins",
    "settings": "Settings",
    "logs": "Logs",
    "editor": "Editor",
}
VIEW_ALIASES = {
    "home": "chat",
    "website": "work",
    "network": "logs",
    "daemons": "logs",
    "providers": "settings",
    "customize": "settings",
}
SECTION_LABELS = {
    "home": "Home",
    "chat": "Chat",
    "runs": "Runs",
    "work": "Work",
    "website": "Website",
    "network": "Network",
    "daemons": "Daemons",
    "automations": "Automations",
    "agents": "Agents",
    "providers": "Providers",
    "mcp": "MCP",
    "plugins": "Plugins",
    "settings": "Settings",
    "logs": "Logs",
}
DEFAULT_SIDEBAR = ("home", "chat", "runs", "work", "automations", "agents", "mcp", "plugins", "settings", "logs")


def _run_workspace(cfg: dict[str, Any], cwd: str) -> tuple[str, str]:
    """The workspace a chat run uses, and a notice when it is not `cwd`.

    The control service refuses a workspace outside the configured roots, so a
    console opened from ~/Desktop would fail every line. It runs in the first
    root instead and says so once.
    """
    try:
        workspaces = WorkspaceService(cfg)
    except WorkspaceError:
        return cwd, ""
    if not workspaces.configured:
        return cwd, ""
    try:
        return str(workspaces.resolve(cwd)), ""
    except WorkspaceError:
        roots = workspaces.roots
        if not roots:
            return cwd, ""
        root = str(roots[0])
        return root, f"{cwd} is outside the workspace roots; runs use {root}"


# On a machine with the eye's underlay the background IS the picture, so the backdrop control
# chooses its face; "bare" switches to unadorned terminal output and hides the underlay.
UNDERLAY_PERSONAS = ("nebula", "buddy", "vesper", "bare")
BACKDROP_MODES = (*MODES, "bare")
ALL_BACKDROPS = tuple(dict.fromkeys((*BACKDROP_MODES, *UNDERLAY_PERSONAS)))
COMPOSER_PLACEHOLDER = "Ask Faraday, or @file · Tab completes · /help"
BARE_COMPOSER_PLACEHOLDER = "> Ask Faraday  (/help · Ctrl+N)"
PERSONA_RETRY_S = 0.5  # the eye may still be starting when the console first asks
PERSONA_TRIES = 8

class ConsoleGateway:
    """Read-only bridge to the workbench.

    A control socket is preferred because it is the same owner-only contract the
    web uses. When it is absent (or a test supplies neither), an in-process
    service is a documented fallback; it is created only on first read and a
    failure becomes visible in the view instead of crashing the console.
    """

    def __init__(
        self,
        cfg: dict[str, Any],
        *,
        client: Any = None,
        service: Any = None,
    ) -> None:
        self.cfg = cfg
        self.client = client
        self.service = service
        self._service_error = ""
        if self.client is None and self.service is None:
            # The control socket is the preferred contract. A missing socket
            # is normal on a laptop with no daemon; the lazy service fallback
            # keeps the console readable instead of failing to start.
            try:
                if paths.control_socket_path().exists() and paths.control_token_path().exists():
                    self.client = WorkbenchClient(timeout=3.0)
            except (OSError, WorkbenchClientError):
                self.client = None

    @property
    def source(self) -> str:
        if self.client is not None:
            return "control"
        if self.service is not None:
            return "service"
        return "none"

    def _ensure_service(self) -> Any:
        if self.service is not None:
            return self.service
        if self._service_error:
            raise RuntimeError(self._service_error)
        try:
            from ..workbench.service import WorkbenchService

            self.service = WorkbenchService(self.cfg)
            return self.service
        except Exception as exc:
            self._service_error = f"{type(exc).__name__}: {exc}"
            raise RuntimeError(self._service_error) from exc

    def _client_get(self, path: str) -> dict[str, Any]:
        assert self.client is not None
        return self.client.get(path)

    def _client_post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        assert self.client is not None
        return self.client.post(path, body)

    def bootstrap(self) -> dict[str, Any]:
        if self.client is not None:
            return self._client_get("/v1/workbench/bootstrap")
        return self._ensure_service().bootstrap()

    def preferences(self) -> dict[str, Any]:
        if self.client is not None:
            payload = self._client_get("/v1/workbench/preferences")
        else:
            payload = self._ensure_service().preferences()
        return payload.get("preferences") or {}

    def save_preferences(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Writes stay on the workbench contract; a guess never touches the store."""
        if self.client is None and self.service is None:
            return {"ok": False, "skipped": "no workbench"}
        if self.client is not None:
            return self._client_post("/v1/workbench/preferences", dict(patch))
        return self._ensure_service().save_preferences(dict(patch))

    def workspaces(self) -> dict[str, Any]:
        if self.client is not None:
            return self._client_get("/v1/workbench/workspaces")
        return self._ensure_service().workspaces()

    def automations(self) -> dict[str, Any]:
        if self.client is not None:
            return self._client_get("/v1/workbench/automations")
        return self._ensure_service().automations()

    def agents(self) -> dict[str, Any]:
        if self.client is not None:
            return self._client_get("/v1/workbench/agents")
        return self._ensure_service().agents()

    def mcp(self) -> dict[str, Any]:
        if self.client is not None:
            return self._client_get("/v1/workbench/mcp")
        return self._ensure_service().mcp_list()

    def plugins(self) -> dict[str, Any]:
        if self.client is not None:
            return self._client_get("/v1/workbench/plugins")
        return self._ensure_service().plugins()

    def settings(self) -> dict[str, Any]:
        if self.client is not None:
            return self._client_get("/v1/workbench/settings")
        return self._ensure_service().settings()

    def logs(self) -> dict[str, Any]:
        # Logs are a local journal read; no control route needs to expose a new
        # writable surface for a read-only console page.
        try:
            return state_view_mod.snapshot(self.cfg).as_dict()
        except Exception as exc:  # noqa: BLE001 - a broken probe is a visible empty page
            return {"ok": False, "journal": [], "detail": f"{type(exc).__name__}: {exc}"}

    def fetch(self, view_id: str) -> dict[str, Any]:
        if view_id == "work":
            return self.workspaces()
        if view_id == "automations":
            return self.automations()
        if view_id == "agents":
            return self.agents()
        if view_id == "mcp":
            return self.mcp()
        if view_id == "plugins":
            return self.plugins()
        if view_id == "settings":
            return self.settings()
        if view_id == "logs":
            return self.logs()
        return self.bootstrap()

    def rows_for(self, view_id: str, payload: dict[str, Any]) -> list[tuple[Any, Any]]:
        del view_id
        if isinstance(payload, dict):
            for key in ("rows", "servers", "plugins", "automations"):
                rows = payload.get(key)
                if isinstance(rows, list):
                    return [
                        (row.get("name") or row.get("id") or key, row.get("status") or row.get("label") or "")
                        for row in rows
                        if isinstance(row, dict)
                    ]
        return []

    def start_run(self, body: dict[str, Any]) -> dict[str, Any]:
        if self.client is not None:
            return self._client_post("/v1/workbench/runs", body)
        return self._ensure_service().start_run(body)

    def run(self, run_id: str) -> dict[str, Any]:
        if self.client is not None:
            return self._client_get(f"/v1/workbench/runs/{run_id}")
        return self._ensure_service().run(run_id)

    def stream_run(self, run_id: str):
        """Replay and follow the same persisted run events the web consumes."""
        if self.client is not None and hasattr(self.client, "stream"):
            # The live SSE route the web's EventSource uses. `/runs/<id>/events`
            # is a one-shot JSON replay, not a stream.
            return self.client.stream(
                f"/v1/workbench/events?run_id={urllib.parse.quote(run_id, safe='')}"
            )
        if self.client is not None:
            raise RuntimeError("the supplied control client cannot stream run events")
        return self._ensure_service().stream_events(run_id)

    def cancel(self, run_id: str) -> dict[str, Any]:
        if self.client is not None:
            return self._client_post(f"/v1/workbench/runs/{run_id}/cancel", {})
        return self._ensure_service().cancel(run_id)

    def approve(self, run_id: str, approval_id: str, approved: bool, *, grant_run: bool = False) -> dict[str, Any]:
        if self.client is not None:
            payload: dict[str, Any] = {"approved": bool(approved)}
            if grant_run and approved:
                payload["grant_run"] = True
            return self._client_post(
                f"/v1/workbench/runs/{run_id}/approvals/{approval_id}", payload
            )
        return self._ensure_service().approve(run_id, approval_id, bool(approved), grant_run=bool(grant_run and approved))

    def answer(self, run_id: str, approval_id: str, text: str) -> dict[str, Any]:
        if self.client is not None:
            return self._client_post(
                f"/v1/workbench/runs/{run_id}/approvals/{approval_id}", {"answer": text}
            )
        return self._ensure_service().answer(run_id, approval_id, text)

    def steer(self, run_id: str, text: str) -> dict[str, Any]:
        if self.client is not None:
            return self._client_post(f"/v1/workbench/runs/{run_id}/steer", {"text": text})
        return self._ensure_service().steer(run_id, text)


# The gateway reads each page's `refresh_data` makes, fetched on a worker
# thread first. A page not listed here falls back to `fetch(view_id)`.
VIEW_FETCHES: dict[str, tuple[tuple[str, ...], ...]] = {
    "runs": (("bootstrap",),),
    "work": (("workspaces",),),
    "automations": (("automations",),),
    "agents": (("agents",),),
    "mcp": (("mcp",),),
    "plugins": (("plugins",),),
    "settings": (("settings",), ("preferences",)),
    "logs": (("logs",),),
}


class PrefetchedGateway:
    """A gateway whose reads were done on a worker thread.

    `load` (worker) calls the real method and keeps the answer or the error;
    the same call on the loop replays it. Anything not loaded, such as the pure
    `rows_for`, goes to the real gateway.
    """

    def __init__(self, gateway: ConsoleGateway) -> None:
        self._gateway = gateway
        self._answers: dict[tuple[str, tuple[Any, ...]], tuple[bool, Any]] = {}

    def load(self, method: str, *args: Any) -> None:
        try:
            self._answers[(method, args)] = (True, getattr(self._gateway, method)(*args))
        except Exception as exc:  # noqa: BLE001 - replayed to the view, which shows it
            self._answers[(method, args)] = (False, exc)

    def __getattr__(self, name: str) -> Any:
        real = getattr(self._gateway, name)
        if not callable(real):
            return real

        def call(*args: Any) -> Any:
            answer = self._answers.get((name, args))
            if answer is None:
                return real(*args)
            ok, value = answer
            if not ok:
                raise value
            return value

        return call


class NavOverlay(ModalScreen[str | None]):
    """The navigation drawer, never a permanent rail."""

    BINDINGS = (Binding("escape", "cancel", "Close", show=False, priority=True),)

    def __init__(self, sections: list[tuple[str, str]], **kwargs: object) -> None:
        super().__init__(**kwargs)
        self.sections = sections

    def compose(self) -> ComposeResult:
        with Vertical(id="overlay-panel"):
            yield Static("NAVIGATION", id="overlay-title")
            yield Static("Choose a surface. Esc returns to the conversation.", id="overlay-note")
            yield OptionList(
                *[Option(label, id=key) for key, label in self.sections],
                id="nav-list",
            )

    def on_mount(self) -> None:
        listing = self.query_one("#nav-list", OptionList)
        if listing.option_count:
            listing.highlighted = 0
            listing.focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(str(event.option.id or ""))

    def action_cancel(self) -> None:
        self.dismiss(None)


class InspectorOverlay(ModalScreen[None]):
    """Context is a deliberate toggle, not a column that steals width."""

    BINDINGS = (Binding("escape", "close", "Close", show=False, priority=True),)

    def __init__(self, text: str, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self.text = text

    def compose(self) -> ComposeResult:
        with Vertical(id="overlay-panel"):
            yield Static("INSPECTOR", id="overlay-title")
            yield Static(Text(self.text, style=theme.TEXT), id="inspector-body")
            yield Static("Esc closes. Ctrl+R toggles.", id="overlay-note")

    def action_close(self) -> None:
        self.dismiss(None)


class FaradayConsole(App[None]):
    """Minimal 120x40 shell; one column at 80x24; overlays for everything else."""

    TITLE = "FARADAY // CONSOLE"
    SUB_TITLE = "conversation first"
    CSS = theme.CSS
    BINDINGS = (
        Binding("ctrl+b", "toggle_nav", "Navigation", priority=True),
        Binding("ctrl+r", "toggle_inspector", "Inspector", priority=True),
        Binding("ctrl+e", "toggle_editor", "Editor", priority=True),
        Binding("ctrl+k", "open_palette", "Palette", priority=True),
        Binding("ctrl+o", "search_history", "History", priority=True),
        Binding("ctrl+n", "cycle_wallpaper", "Wallpaper", priority=True),
        Binding("ctrl+x", "cancel_turn", "Cancel", priority=True),
        Binding("ctrl+l", "clear_transcript", "Clear", priority=False),
        Binding("ctrl+q", "quit_app", "Quit", priority=True),
        Binding("escape", "home", "Conversation", priority=False),
    )

    def __init__(
        self,
        state: repl_mod.ReplState,
        *,
        cwd: str | os.PathLike[str] | None = None,
        client: Any = None,
        service: Any = None,
        workbench_chat: bool | None = None,
        preferences: dict[str, Any] | None = None,
        wallpaper: str | None = None,
        nebula: bool | None = None,
        reduced_motion: bool | None = None,
        backdrop: str | None = None,
        transparent: bool = False,
    ) -> None:
        super().__init__()
        if _terminal_claims_truecolor() and self.console.color_system != "truecolor":
            # Rich exposes no setter; Textual itself reads this attribute when it
            # decides how to render a strip, so setting it is the supported path
            # for an app that knows better than the environment probe.
            self.console._color_system = ColorSystem.TRUECOLOR
        self.state = state
        self._cwd = str(Path(cwd).resolve()) if cwd else str(Path(state.cwd).resolve())
        self.state.cwd = self._cwd
        self.run_workspace, self.workspace_notice = _run_workspace(state.cfg, self._cwd)
        self.gateway = ConsoleGateway(state.cfg, client=client, service=service)
        env_backend = os.environ.get("FARADAY_CONSOLE_BACKEND", "").strip().lower()
        if workbench_chat is None:
            workbench_chat = env_backend == "workbench" or (
                env_backend != "repl"
                and (isinstance(self.gateway.client, WorkbenchClient) or isinstance(self.gateway.service, WorkbenchService))
            )
        self._workbench_chat = bool(workbench_chat)
        prefs = dict(preferences or {})
        self._preferences = {
            "sidebar": list(DEFAULT_SIDEBAR),
            "collapsed": [],
            "home_widgets": [],
            "wallpaper": "off",
            "reduced_motion": False,
            **prefs,
        }
        self._reduced_motion_pinned = reduced_motion is not None
        self._reduced_motion = (
            bool(reduced_motion)
            if reduced_motion is not None
            else bool(self._preferences.get("reduced_motion"))
        )
        # The backdrop is off by default. An explicit flag pins it for this run;
        # otherwise the stored preference is applied once the console is
        # mounted, so the console and the web agree on what runs underneath.
        explicit = backdrop if backdrop in BACKDROP_MODES else wallpaper if wallpaper in BACKDROP_MODES else None
        if explicit is None and nebula is True:
            explicit = "nebula"
        self._wallpaper_pinned = explicit is not None
        self.wallpaper_mode = explicit or "off"
        self._wallpaper_timer: Any = None
        self._wallpaper_chosen = False  # set once the owner picks a backdrop
        # No background is painted at all, so a translucent terminal profile
        # shows the desktop through the console.
        self.transparent = bool(transparent)
        self.active_view = "chat"
        self._busy = False
        self._status_busy = False
        # The same event `repl.turn` hands to `offload.run`, so a cancel kills
        # the provider's process group instead of only hiding its output.
        self._cancel_requested = self.state.cancel
        self._stream_queue: queue.Queue[str] = queue.Queue()
        self._stream_buf = ""
        self._streamed_any = False
        self._approval: tuple[threading.Event, dict[str, Any]] | None = None
        self._modal_kind: str | None = None
        self._pending_run_approvals: list[tuple[str, dict[str, Any]]] = []
        self._pending_question: tuple[str, str] | None = None
        self._worker: Any = None
        self._started_at = ""
        self._active_run_id = ""
        self._last_result: dict[str, Any] | None = None
        # The eye's expression follows the turn from these signals alone: a
        # submitted line, its policy kind, streamed chunks, a finished turn.
        # Started on mount, from `eye:` in the config; stopped on unmount.
        self._eye = eye_launch.EyeHandle()
        self._mood = mood_mod.MoodWatch(idle_after=_idle_sleep_s(self.state.cfg))
        self._failure_eye = ""  # the eye's mood while the HUD shows a failed line
        # Frequent enough that a short test window still drifts on time, slow
        # enough that an idle console is not waking up for nothing.
        self._mood_interval = min(1.0, max(0.05, self._mood.idle_after / 4.0))

    # -- shell -------------------------------------------------------------
    def compose(self) -> ComposeResult:
        yield ConsoleHeader(id="header")
        # The art column sits beside the conversation, never under it: the text
        # keeps every cell it needs and the picture keeps its own.
        with Horizontal(id="shell"):
            with Vertical(id="frame"):
                with Vertical(id="views"):
                    yield ChatView(id="view-chat", reduced_motion=self._reduced_motion)
                    yield RunsView(id="view-runs")
                    yield WorkView(id="view-work")
                    yield AutomationsView(id="view-automations")
                    yield AgentsView(id="view-agents")
                    yield McpView(id="view-mcp")
                    yield PluginsView(id="view-plugins")
                    yield SettingsView(id="view-settings")
                    yield LogsView(id="view-logs")
                yield StatusLine(id="status")
                yield ComposerInput(
                    placeholder=COMPOSER_PLACEHOLDER,
                    id="composer",
                    suggester=Completer(self._cwd),
                )
                yield Static(
                    "Ctrl+B nav · Ctrl+R inspect · Ctrl+E edit · Ctrl+K palette · Ctrl+N backdrop",
                    id="composer-help",
                )
            yield WallpaperPanel(
                id="art-panel",
                mode=self.wallpaper_mode if self.wallpaper_mode in MODES else "off",
                reduced_motion=self._reduced_motion,
            )

    def on_mount(self) -> None:
        self._set_view("chat", refresh=False)
        self.query_one("#composer", Input).focus()
        self._write_welcome()
        if self.workspace_notice and self._workbench_chat:
            self.query_one(StatusLine).set_message(self.workspace_notice, kind="warning")
        if self.state.resumed:
            self._write_history()
        self._refresh_status()
        self.set_interval(4.0, self._refresh_status)
        self.set_interval(0.05, self._drain_stream)
        self._sync_screen_classes()
        self._fit_art_panel()
        stored = str(self._preferences.get("wallpaper") or "off")
        initial = self.wallpaper_mode if self._wallpaper_pinned else stored
        self._apply_wallpaper(initial if initial in BACKDROP_MODES else "off", announce=False, save=False)
        if self.gateway.client is not None:
            # Read on a worker: a wedged control socket blocks for its whole
            # timeout. The in-process service stays lazy and only opens when a
            # page asks for it.
            self.run_worker(
                self._load_preferences,
                name="load-preferences",
                group="preferences",
                thread=True,
                exit_on_error=False,
            )
        self._start_eye()
        self._apply_mood(self._mood.mood)
        self.set_interval(self._mood_interval, self._tick_mood)

    def _load_preferences(self) -> None:
        try:
            prefs = self.gateway.preferences()
        except Exception:  # noqa: BLE001 - preferences are optional
            return
        if prefs:
            with contextlib.suppress(Exception):  # the screen may be closing
                self.call_from_thread(self._apply_preferences, dict(prefs))

    def _apply_preferences(self, prefs: dict[str, Any]) -> None:
        self._preferences = {**self._preferences, **prefs}
        if not self._reduced_motion_pinned and "reduced_motion" in prefs:
            self._reduced_motion = bool(self._preferences.get("reduced_motion"))
            panel = self._panel()
            if panel is not None:
                panel.scene.reduced_motion = self._reduced_motion
                panel.refresh()
            with contextlib.suppress(Exception):
                self.query_one(ChatView)._reduced_motion = self._reduced_motion
                self.query_one(ChatView).refresh_hero()
            if self._reduced_motion and self._wallpaper_timer is not None:
                self._wallpaper_timer.stop()
                self._wallpaper_timer = None
            elif (
                not self._reduced_motion
                and self.wallpaper_mode not in ("off", "bare")
                and self._wallpaper_timer is None
                and self.is_running
                and not self._underlay_live()
            ):
                self._wallpaper_timer = self.set_interval(
                    1.0 / WallpaperPanel.FPS, self._tick_wallpaper
                )
        if self._wallpaper_pinned:
            return
        if self._wallpaper_chosen:
            return  # the owner changed it while the preference was loading
        stored = str(self._preferences.get("wallpaper") or "off")
        if stored in ALL_BACKDROPS and stored != self.wallpaper_mode:
            self._apply_wallpaper(stored, announce=False, save=False)

    def _start_eye(self) -> None:
        """Start `faraday eye` when configured. Never blocks and never raises."""
        try:
            self._eye = eye_launch.start(self.state.cfg)
        except Exception as exc:  # noqa: BLE001 - the eye must never take the console down
            self._eye = eye_launch.EyeHandle("off", "", f"eye did not start: {exc}")
        # The underlay is a window beneath the terminal; a console that paints its
        # own background hides it completely. With it running the console paints
        # only a scrim behind text (the `transparent` rules), so the eye shows through.
        with contextlib.suppress(Exception):
            self._sync_screen_classes()
            self.query_one(ChatView).refresh_hero()
        self._adopt_underlay()

    def _sync_screen_classes(self, *, bare: bool | None = None) -> None:
        """Keep `bare`, `transparent`, and `see-through` screen classes consistent."""
        is_bare = (self.wallpaper_mode == "bare") if bare is None else bool(bare)
        underlay = self._underlay_live()
        # Bare mode paints opaque black (#000000), so disable see-through while it is active.
        see_through = (self.transparent or underlay) and not is_bare
        self.screen.set_class(is_bare, "bare")
        self.screen.set_class(see_through, "transparent")
        self._set_see_through(see_through)

    def _set_see_through(self, on: bool) -> None:
        """Panes that paint no background, so the desktop or the eye shows through.

        Textual turns `transparent` into its own dark fill, and a terminal paints
        any cell that has a background opaque, so the scrim hides what is behind
        the window. The `see-through` rules use `ansi_default`, and `ansi_color`
        lets that reach the terminal as its default background.
        """
        self.screen.set_class(on, "see-through")
        self.ansi_color = True if on else None
        with contextlib.suppress(Exception):
            self._use_colour_filter_for_see_through(on)
        self.screen.refresh(layout=True)

    def _use_colour_filter_for_see_through(self, on: bool) -> None:
        """Keep NO_COLOR from painting the terminal default as solid black.

        With NO_COLOR set, Textual picks its Monochrome filter at construction,
        because ANSI colour was off then, and Monochrome turns the default
        background into black. NoColor strips colour but keeps the default, so it
        is what a see-through console needs; the swap is undone when it ends.
        """
        from textual.filter import Monochrome, NoColor

        wanted, unwanted = (NoColor, Monochrome) if on else (Monochrome, NoColor)
        for index, current in enumerate(self._filters):
            if type(current) is unwanted:
                self._filters[index] = wanted()

    def _tick_mood(self) -> None:
        """The clock part: relax an alert, or fall asleep once it is quiet."""
        self._apply_mood(self._mood.tick())

    def _apply_mood(self, mood: str) -> None:
        if mood != "thermal_alert":
            self._failure_eye = ""
        eye_publish.report("console", self._failure_eye or EYE_LEGACY.get(mood, mood))
        with contextlib.suppress(NoMatches):
            self.query_one(StatusLine).set_eye(mood, self._eye.backend, self._eye.notice)
        panel = self._panel()
        if panel is not None:
            panel.set_mood(mood)
        with contextlib.suppress(NoMatches):
            self.query_one(ChatView).set_mood(mood)

    def on_resize(self, event: events.Resize) -> None:
        # The event carries the new width; `self.size` may still be the old one
        # when this handler runs.
        self._fit_art_panel(event.size.width)

    def _panel(self) -> WallpaperPanel | None:
        try:
            return self.query_one("#art-panel", WallpaperPanel)
        except NoMatches:
            return None

    def _fit_art_panel(self, width: int | None = None) -> None:
        """The column is a luxury: it gives up width first, then itself."""
        panel = self._panel()
        if panel is None:
            return
        width = self.size.width if width is None else width
        panel.display = panel.scene.active and width >= PANEL_MIN_WIDTH
        with contextlib.suppress(Exception):
            panel.styles.width = PANEL_WIDE if width >= 140 else PANEL_MID
        if panel.display:
            panel.fit_to_region()

    def on_unmount(self) -> None:
        self._eye.stop()
        if self._approval is not None:
            event, holder = self._approval
            holder["approved"] = False
            event.set()
            self._approval = None

    def _write(self, renderable: Text) -> None:
        self.query_one(ChatView).write(renderable)

    def _write_welcome(self) -> None:
        self.query_one(ChatView).set_empty_state(
            Text.assemble(
                ("Ask Faraday.\n", f"bold {theme.TEXT}"),
                ("A plain line is one delegated turn.\n\n", theme.MUTED),
                ("/help", f"bold {theme.ACCENT}"),
                (" commands   ", theme.MUTED),
                ("Ctrl+B", f"bold {theme.ACCENT}"),
                (" navigation   ", theme.MUTED),
                ("Ctrl+R", f"bold {theme.ACCENT}"),
                (" session and system   ", theme.MUTED),
                ("Ctrl+O", f"bold {theme.ACCENT}"),
                (" history", theme.MUTED),
            )
        )

    def _write_history(self) -> None:
        if not self.state.transcript:
            return
        # The id lives in the header suffix and in Ctrl+R; the transcript only
        # needs to say that the saved turns are back.
        self._write(
            Text(
                f"resumed — {len(self.state.transcript)} saved messages",
                style=theme.ACCENT,
            )
        )
        self.query_one(ChatView).write_history(self.state.transcript)

    # -- navigation --------------------------------------------------------
    def _nav_sections(self) -> list[tuple[str, str]]:
        raw = self._preferences.get("sidebar") or list(DEFAULT_SIDEBAR)
        ordered: list[tuple[str, str]] = []
        seen_views: set[str] = set()
        for item in raw:
            section = str(item)
            target = VIEW_ALIASES.get(section, section)
            if target not in VIEW_LABELS or target == "editor":
                continue
            # Keep the owner's web order and labels. Two web sections can map to
            # one console page (Network and Daemons both read the journal), so
            # the option id carries the section while the target stays visible.
            key = f"{section}:{target}"
            ordered.append((key, SECTION_LABELS.get(section, VIEW_LABELS[target])))
            seen_views.add(target)
        for name in ("chat", "runs", "work", "automations", "agents", "mcp", "plugins", "settings", "logs"):
            if name not in seen_views:
                ordered.append((name, VIEW_LABELS[name]))
        return ordered

    def _set_view(self, name: str, *, refresh: bool = True) -> None:
        target = VIEW_ALIASES.get(str(name), str(name))
        if target not in VIEW_LABELS or target == "editor":
            target = "chat"
        self.active_view = target
        for view_name in VIEW_LABELS:
            if view_name == "editor":
                continue
            try:
                widget = self.query_one(f"#view-{view_name}")
            except NoMatches:
                continue
            widget.display = view_name == target
        with contextlib.suppress(Exception):
            self.query_one(ConsoleHeader).update_context(view=target, session=self.state.session_id)
        if refresh:
            self._refresh_view(target)

    def _refresh_view(self, name: str) -> None:
        """Fetch a page's data on a worker thread, then draw it on the loop.

        A wedged control socket costs up to its 3 s timeout per call, and the
        in-process fallback opens sqlite and migrates on first use; neither may
        freeze the screen. The view's own `refresh_data` then runs on the loop
        against the prefetched answers.
        """
        try:
            view = self.query_one(f"#view-{name}")
        except NoMatches:
            return
        if not callable(getattr(view, "refresh_data", None)):
            return
        self.run_worker(
            lambda: self._prefetch_view(name),
            name=f"view-{name}",
            group="view-fetch",
            thread=True,
            exclusive=True,
            exit_on_error=False,
        )

    def _prefetch_view(self, name: str) -> None:
        cached = PrefetchedGateway(self.gateway)
        for method, *args in VIEW_FETCHES.get(name, (("fetch", name),)):
            cached.load(method, *args)
        with contextlib.suppress(Exception):  # the screen may be closing
            self.call_from_thread(self._draw_view, name, cached)

    def _draw_view(self, name: str, cached: PrefetchedGateway) -> None:
        if self.active_view != name:
            return
        try:
            view = self.query_one(f"#view-{name}")
            view.refresh_data(cached)
        except Exception as exc:  # noqa: BLE001 - an unavailable service is a page state
            with contextlib.suppress(Exception):
                self.query_one(StatusLine).set_message(f"{name}: {type(exc).__name__}: {exc}", kind="error")

    def action_toggle_nav(self) -> None:
        if isinstance(self.screen, NavOverlay):
            self._modal_kind = None
            self.pop_screen()
            self._drain_pending_run_approvals()
            return
        if self._modal_kind:
            return
        self._modal_kind = "nav"
        self.push_screen(NavOverlay(self._nav_sections()), callback=self._nav_result)

    def _nav_result(self, result: str | None) -> None:
        self._modal_kind = None
        if result:
            target = result.split(":", 1)[1] if ":" in result else result
            self._set_view(target)
            if target == "editor":
                self.action_toggle_editor()
        self._drain_pending_run_approvals()

    def action_toggle_inspector(self) -> None:
        if isinstance(self.screen, InspectorOverlay):
            self._modal_kind = None
            self.pop_screen()
            self._drain_pending_run_approvals()
            return
        if self._modal_kind:
            return
        # Held while the facts are read off the loop, so a second press does
        # not start a second read.
        self._modal_kind = "inspector"
        self.run_worker(
            self._read_inspector,
            name="inspector",
            group="inspector",
            thread=True,
            exclusive=True,
            exit_on_error=False,
        )

    def _read_inspector(self) -> None:
        try:
            text = self._inspector_text()
        except Exception as exc:  # noqa: BLE001 - the inspector still opens
            text = f"inspector unavailable: {type(exc).__name__}: {exc}"
        with contextlib.suppress(Exception):  # the screen may be closing
            self.call_from_thread(self._show_inspector, text)

    def _show_inspector(self, text: str) -> None:
        if self._modal_kind != "inspector" or isinstance(self.screen, InspectorOverlay):
            return
        self.push_screen(InspectorOverlay(text), callback=self._modal_closed)

    def _modal_closed(self, result: Any = None) -> None:
        del result
        self._modal_kind = None
        self._drain_pending_run_approvals()

    def _inspector_text(self) -> str:
        """The inspector's facts. Blocking reads: call it from a worker thread."""
        current = self.active_view
        source = self.gateway.source
        runs = "unknown"
        try:
            recent = self.gateway.bootstrap().get("recent_runs") or []
            runs = str(len(recent))
        except Exception as exc:  # noqa: BLE001 - inspector is best effort
            runs = f"unavailable ({type(exc).__name__})"
        try:
            system = system_text(self.state.snapshot().as_dict()).plain
        except Exception as exc:  # noqa: BLE001 - the inspector still opens
            system = f"route    unavailable ({type(exc).__name__})\ndaemons  unavailable"
        return (
            f"view       {current}\n"
            f"session    {self.state.session_id}\n"
            f"workspace  {self._cwd}\n"
            f"source     {source}\n"
            f"recent runs {runs}\n"
            f"busy       {'yes' if self._busy else 'no'}\n\n"
            f"{system}\n\n"
            "Ctrl+B  navigation\n"
            "Ctrl+E  code editor\n"
            "Ctrl+N  backdrop (off, nebula, buddy, vesper, bare)\n"
            "Ctrl+O  search what you typed\n"
            "Ctrl+K  command palette"
        )

    def action_toggle_editor(self) -> None:
        if isinstance(self.screen, EditorView):
            self._modal_kind = None
            self.pop_screen()
            self._set_view(getattr(self, "_return_view", "chat"))
            self._drain_pending_run_approvals()
            return
        if self._modal_kind:
            return
        self._return_view = self.active_view if self.active_view != "editor" else "chat"
        self._modal_kind = "editor"
        self.push_screen(EditorView(self._cwd), callback=self._editor_closed)

    def _editor_closed(self, result: Any = None) -> None:
        del result
        self._modal_kind = None
        self._set_view(getattr(self, "_return_view", "chat"), refresh=False)
        self._drain_pending_run_approvals()

    def action_open_palette(self) -> None:
        if isinstance(self.screen, CommandPalette):
            self._modal_kind = None
            self.pop_screen()
            self._drain_pending_run_approvals()
            return
        if self._modal_kind:
            return
        self._modal_kind = "palette"
        self.push_screen(CommandPalette(), callback=self._palette_result)

    def action_search_history(self) -> None:
        if isinstance(self.screen, HistorySearch):
            self._modal_kind = None
            self.pop_screen()
            self._drain_pending_run_approvals()
            return
        if self._modal_kind:
            return
        self._modal_kind = "history"
        self.push_screen(
            HistorySearch(self.state.history), callback=self._history_result
        )

    def _history_result(self, line: str | None) -> None:
        self._modal_kind = None
        if not line:
            self._drain_pending_run_approvals()
            return
        composer = self.query_one("#composer", Input)
        composer.value = line
        composer.cursor_position = len(line)
        composer.focus()
        self._drain_pending_run_approvals()

    def _palette_result(self, command: str | None) -> None:
        self._modal_kind = None
        if not command:
            self._drain_pending_run_approvals()
            return
        if command == "editor":
            self.action_toggle_editor()
        elif command == "nav":
            self.action_toggle_nav()
        elif command == "inspector":
            self.action_toggle_inspector()
        elif command == "wallpaper":
            self.action_cycle_wallpaper()
        elif command == "clear":
            self.action_clear_transcript()
        else:
            self._set_view(command)

    def action_home(self) -> None:
        if isinstance(
            self.screen,
            (NavOverlay, InspectorOverlay, EditorView, CommandPalette, HistorySearch, ApprovalScreen),
        ):
            return
        self._set_view("chat", refresh=False)

    def _underlay_live(self) -> bool:
        if self._eye.backend != "underlay":
            return False
        proc = self._eye.proc
        poll = getattr(proc, "poll", None)
        if callable(poll):
            return poll() is None
        return True

    def _send_persona(self, persona: str, tries: int = PERSONA_TRIES) -> None:
        """Tell the eye which face to draw. It may not be listening yet, so ask again a few times."""
        with contextlib.suppress(Exception):
            if nebula_state.publish(persona=persona, source="console:persona"):
                return
        if tries > 1 and self.is_running and persona == self.wallpaper_mode:  # a newer choice ends the retries
            with contextlib.suppress(Exception):
                self.set_timer(PERSONA_RETRY_S, lambda: self._send_persona(persona, tries - 1))

    def _hide_side_column(self) -> None:
        panel = self._panel()
        if panel is not None:
            panel.set_mode("off")
        self._fit_art_panel()

    def _apply_bare_chrome(self, bare: bool) -> None:
        """Toggle unadorned black terminal styling, chrome visibility, and scroll-away banner."""
        with contextlib.suppress(Exception):
            self._sync_screen_classes(bare=bare)
        with contextlib.suppress(NoMatches):
            cwd_name = Path(self._cwd).name or self._cwd
            sess = self.state.session_id
            short = f"…{sess[-6:]}" if sess else ""
            subtitle = " · ".join(part for part in (cwd_name, short, "/help", "Ctrl+N") if part)
            self.query_one(ChatView).set_bare(bare, subtitle=subtitle)
        with contextlib.suppress(NoMatches):
            composer = self.query_one("#composer", Input)
            composer.placeholder = BARE_COMPOSER_PLACEHOLDER if bare else COMPOSER_PLACEHOLDER

    def _apply_background(self, mode: str, *, announce: bool = True, save: bool = True) -> None:
        """The backdrop control while the underlay is running: it picks the eye's face."""
        if mode not in UNDERLAY_PERSONAS:
            if announce:
                with contextlib.suppress(Exception):
                    self.query_one(StatusLine).set_message(
                        "the background is the eye: pick nebula, buddy, vesper or bare"
                    )
            return
        self.wallpaper_mode = mode
        self._preferences["wallpaper"] = mode
        self._hide_side_column()
        self._apply_bare_chrome(mode == "bare")
        self._send_persona(mode)
        if announce:
            with contextlib.suppress(Exception):
                self.query_one(StatusLine).set_message(
                    "bare terminal mode" if mode == "bare" else f"background {mode}"
                )
        if save:
            self._wallpaper_chosen = True
            self._save_wallpaper()

    def _adopt_underlay(self) -> None:
        """The eye came up after a face was chosen for the side column: the background takes over."""
        if not self._underlay_live():
            return
        timer = self._wallpaper_timer
        if timer is not None:
            timer.stop()
            self._wallpaper_timer = None
        if self.wallpaper_mode in UNDERLAY_PERSONAS:
            self._apply_background(self.wallpaper_mode, announce=False, save=False)
        else:
            self._hide_side_column()

    def _apply_wallpaper(self, mode: str, *, announce: bool = True, save: bool = True) -> None:
        """The one place a backdrop change lands: panel, timer, preference, disk."""
        if self._underlay_live():
            self._apply_background(mode, announce=announce, save=save)
            return
        chosen = mode if mode in BACKDROP_MODES else "off"
        panel = self._panel()
        panel_mode = chosen if chosen in MODES else "off"
        if panel is not None:
            panel.set_mode(panel_mode)
        self.wallpaper_mode = chosen
        self._preferences["wallpaper"] = chosen
        self._fit_art_panel()
        if panel is not None:
            panel.refresh()
        timer = self._wallpaper_timer
        if timer is not None and (chosen in ("off", "bare") or self._reduced_motion):
            timer.stop()
            self._wallpaper_timer = None
        if (
            self._wallpaper_timer is None
            and chosen not in ("off", "bare")
            and not self._reduced_motion
            and self.is_running
        ):
            self._wallpaper_timer = self.set_interval(
                1.0 / WallpaperPanel.FPS, self._tick_wallpaper
            )
        self._apply_bare_chrome(chosen == "bare")
        if announce:
            with contextlib.suppress(Exception):
                msg = (
                    "bare terminal mode"
                    if chosen == "bare"
                    else f"backdrop {chosen}"
                    if chosen != "off"
                    else "backdrop off"
                )
                self.query_one(StatusLine).set_message(msg)
        self._apply_mood(self._mood.mood)
        if save:
            self._wallpaper_chosen = True
            self._save_wallpaper()

    def _tick_wallpaper(self) -> None:
        if self.wallpaper_mode in ("off", "bare"):
            return
        panel = self._panel()
        if panel is not None:
            panel.advance()

    def _save_wallpaper(self) -> None:
        """A preference, not state: a lost write must never interrupt a turn."""
        if self.gateway.client is None and self.gateway.service is None:
            return
        patch = {"wallpaper": self.wallpaper_mode}

        def save() -> None:
            with contextlib.suppress(Exception):
                self.gateway.save_preferences(patch)

        # Off the loop: a wedged socket would otherwise freeze Ctrl+N.
        self.run_worker(
            save, name="save-preferences", group="preferences", thread=True, exit_on_error=False
        )

    def action_cycle_wallpaper(self) -> None:
        if self._underlay_live():
            now = self.wallpaper_mode if self.wallpaper_mode in UNDERLAY_PERSONAS else UNDERLAY_PERSONAS[-1]
            self._apply_wallpaper(UNDERLAY_PERSONAS[(UNDERLAY_PERSONAS.index(now) + 1) % len(UNDERLAY_PERSONAS)])
            return
        current = self.wallpaper_mode if self.wallpaper_mode in BACKDROP_MODES else "off"
        self._apply_wallpaper(BACKDROP_MODES[(BACKDROP_MODES.index(current) + 1) % len(BACKDROP_MODES)])

    def action_clear_transcript(self) -> None:
        if self.active_view != "chat":
            self._set_view("chat", refresh=False)
        self.query_one(ChatView).clear()
        with contextlib.suppress(NoMatches):
            self.query_one(StatusLine).set_message("screen cleared")
        with contextlib.suppress(Exception):
            self.screen.refresh(layout=True)

    def action_quit_app(self) -> None:
        self.exit()

    # -- conversation ------------------------------------------------------
    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "composer":
            return
        line = event.value.strip()
        event.input.value = ""
        if not line:
            return
        self._submit(line)

    def _remember(self, line: str) -> None:
        """Record a console-local command the same way a delegated line is.

        Commands the console handles itself never reach `repl.handle`, so they
        would vanish from `Ctrl+O` while the rest of the slash surface stayed in
        it. Both paths write once, never twice.
        """
        self.state.history.append(line)
        if self.state.history_file is not None:
            history_mod.record(line, path=self.state.history_file)

    def _submit(self, line: str) -> None:
        lowered = line.lower()
        if lowered in ("/nav", "/navigation"):
            self._remember(line)
            self.action_toggle_nav()
            return
        if lowered in ("/inspector", "/context"):
            self._remember(line)
            self.action_toggle_inspector()
            return
        if lowered in ("/editor", "/edit"):
            self._remember(line)
            self.action_toggle_editor()
            return
        if lowered in ("/clear", "/cls"):
            self._remember(line)
            self.action_clear_transcript()
            return
        if lowered in ("/palette", "/commands"):
            self._remember(line)
            self.action_open_palette()
            return
        if lowered in ("/wallpaper", "/nebula"):
            self._remember(line)
            self.action_cycle_wallpaper()
            return
        if lowered in ("/wallpaper off", "/nebula off"):
            self._remember(line)
            self._apply_wallpaper("off")
            return
        if lowered in ("/wallpaper nebula", "/nebula on"):
            self._remember(line)
            self._apply_wallpaper("nebula")
            return
        if lowered in ("/wallpaper buddy", "/nebula buddy", "/buddy"):
            self._remember(line)
            self._apply_wallpaper("buddy")
            return
        if lowered in ("/wallpaper vesper", "/nebula vesper", "/vesper"):
            self._remember(line)
            self._apply_wallpaper("vesper")
            return
        if lowered in ("/wallpaper bare", "/nebula bare", "/bare"):
            self._remember(line)
            self._apply_wallpaper("bare")
            return
        if lowered == "/mood" or lowered.startswith("/mood "):
            self._remember(line)
            self._manual_mood(line)
            return
        if self._busy:
            if self._talk_to_run(line):
                return
            self._write(Text("FARADAY is already working on the previous line.", style=theme.WARNING))
            return
        if self.active_view != "chat":
            self._set_view("chat", refresh=False)
        self._write(Text.assemble(("YOU  ", f"bold {theme.ACCENT}"), (line, theme.BRIGHT)))
        self._mood.touch()
        if line.startswith("/"):
            command, _, rest = line.partition(" ")
            policy = repl_mod.command_policy(self.state, command, rest.split())
            self._apply_mood(self._mood.begin_command(policy[0] if policy else None))
        else:
            self._apply_mood(self._mood.begin_turn())
        self._busy = True
        self._cancel_requested.clear()
        self._stream_buf = ""
        self._streamed_any = False
        self.query_one(ChatView).begin_live()
        with contextlib.suppress(Exception):
            self.query_one(ConsoleHeader).update_context(busy=True)
            self.query_one(StatusLine).set_message("working…")
        runner = self._run_workbench if self._workbench_chat and not line.startswith("/") else self._run_line
        self._worker = self.run_worker(
            lambda value=line: runner(value),
            name="faraday-turn",
            thread=True,
            exclusive=True,
            exit_on_error=False,
        )

    def _stream_delta(self, chunk: str) -> None:
        if chunk:
            self._stream_queue.put(chunk)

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
        with contextlib.suppress(Exception):
            self.query_one(ChatView).set_live(self._stream_buf)
        self._apply_mood(self._mood.stream())

    def _approve_line_turn(self, line: str, decision: Any, action: str) -> bool:
        """Ask the owner for command approval; for `/drive`, create an owner grant on confirm."""
        parts = repl_mod.split_line(line)
        command = parts[0].lower() if parts else ""
        goal = " ".join(parts[1:]).strip()
        if (
            command == "/drive"
            and action == "/drive"
            and goal
            and desktop_mod.enabled(self.state.cfg)
            and desktop_mod.active_grant(self.state.cfg) is None
        ):
            grant_decision = SimpleNamespace(
                reason=f"Grant 5-minute owner desktop driving access for: {goal[:120]}",
                rule="desktop.grant",
            )
            if not self._approve_from_worker(grant_decision, "/drive"):
                return False
            outcome = desktop_mod.grant(
                self.state.cfg, 5.0, goal, actor="tui"
            )
            return bool(outcome.get("ok"))
        return self._approve_from_worker(decision, action)

    def _run_line(self, line: str) -> None:
        parts = repl_mod.split_line(line)
        command = parts[0].lower() if parts else ""
        goal = " ".join(parts[1:]).strip()
        # Even in perms='auto', never drive the desktop without an owner grant confirmed here.
        if (
            command == "/drive"
            and goal
            and self.state.session.mode != "plan"
            and self.state.session.perms == "auto"
            and desktop_mod.enabled(self.state.cfg)
            and desktop_mod.active_grant(self.state.cfg) is None
        ):
            grant_decision = SimpleNamespace(
                reason=f"Grant 5-minute owner desktop driving access for: {goal[:120]}",
                rule="desktop.grant",
            )
            if not self._approve_from_worker(grant_decision, "/drive"):
                result = {"ok": False, "output": "declined desktop grant", "exit": False}
                with contextlib.suppress(Exception):
                    self.call_from_thread(self._finish_line, line, result)
                return
            desktop_mod.grant(self.state.cfg, 5.0, goal, actor="tui")
        try:
            result = repl_mod.handle(
                self.state,
                line,
                on_delta=self._stream_delta,
                approve=lambda decision, action: self._approve_line_turn(line, decision, action),
            )
        except Exception as exc:  # noqa: BLE001 - one bad line must not end the screen
            result = {"ok": False, "output": f"{type(exc).__name__}: {exc}", "exit": False}
        try:
            self.call_from_thread(self._finish_line, line, result)
        except Exception:  # noqa: BLE001 - the reader closed the screen mid-turn
            return

    def _finish_line(self, line: str, result: dict[str, Any]) -> None:
        self._drain_stream()
        self._last_result = result
        self._busy = False
        self._active_run_id = ""
        with contextlib.suppress(Exception):
            self.query_one(ChatView).hide_live()
            self.query_one(ConsoleHeader).update_context(busy=False)
            self.query_one(StatusLine).set_message("ready")
        policy = result.get("policy") or {}
        if policy:
            approved = bool(policy.get("approved"))
            refused = bool(policy.get("ask")) and not approved or (not policy.get("ask") and not policy.get("allowed", True))
            self.query_one(ChatView).add_tool_card(
                str(policy.get("rule") or "policy"),
                target=str(policy.get("action") or line),
                state="refused" if refused else "ok",
                detail=str(policy.get("reason") or ""),
            )
        tool = result.get("tool") or result.get("tool_call")
        if isinstance(tool, dict):
            self.query_one(ChatView).add_tool_card(
                str(tool.get("name") or tool.get("tool") or "tool"),
                target=str(tool.get("target") or ""),
                state="ok" if tool.get("ok", True) else "refused",
                detail=str(tool.get("error") or tool.get("output") or "")[:500],
            )
        for notice in result.get("hooks") or []:
            self._write(Text(str(notice), style=theme.MUTED))
        output = str(result.get("output") or "").strip()
        if self._cancel_requested.is_set():
            if output:
                self._write(
                    Text(
                        "turn cancelled; /undo reverts any edits the provider made.",
                        style=theme.WARNING,
                    )
                )
        elif self._streamed_any and self._stream_buf.strip():
            # The live pane is hidden above; commit what it showed so the
            # answer stays in the transcript instead of vanishing.
            self._write(
                Text.assemble(
                    ("FARADAY  ", f"bold {theme.ACCENT}"),
                    ("\n", ""),
                    (self._stream_buf.strip(), theme.TEXT),
                )
            )
        elif output and not self._streamed_any:
            self._write(
                Text.assemble(
                    ("FARADAY  ", f"bold {theme.ACCENT}"),
                    ("" if result.get("ok", True) else "  [refused]", theme.DANGER),
                    ("\n", ""),
                    (output, theme.TEXT),
                )
            )
        if result.get("exit"):
            self.exit()
            return
        if result.get("ok", True):
            self._apply_mood(self._mood.settle())
        else:
            # The HUD shows its alert face for any failure; the eye keeps alert
            # for thermal, budget and policy stops and is concerned otherwise.
            self._failure_eye = _failure_eye(result)
            self._apply_mood(self._mood.alert())
        self._refresh_status()

    def _manual_mood(self, line: str) -> None:
        """`/mood [name]`: pin a face by hand until the next real activity."""
        name = line.partition(" ")[2].strip().lower()
        if not name:
            self._write(
                Text(
                    f"mood {self._mood.mood}  ·  {', '.join(mood_mod.NAMES)}",
                    style=theme.MUTED,
                )
            )
            return
        try:
            chosen = self._mood.select(name)
        except KeyError:
            self._write(
                Text(
                    f"no mood {name!r}; one of: {', '.join(mood_mod.NAMES)}",
                    style=theme.WARNING,
                )
            )
            return
        self._failure_eye = ""
        self._apply_mood(chosen)
        self._write(
            Text(f"mood pinned to {chosen} until the next activity", style=theme.MUTED)
        )

    # -- workbench run chat ------------------------------------------------
    def _set_active_run(self, run_id: str) -> None:
        self._active_run_id = run_id
        with contextlib.suppress(Exception):
            self.query_one(StatusLine).set_message(f"run {run_id[:12]}")

    def _apply_run_event(self, event: dict[str, Any]) -> None:
        kind = str(event.get("kind") or "")
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        if kind == "run.delta":
            text = str(data.get("text") or "")
            if text:
                self._stream_queue.put(text)
        elif kind == "run.tool":
            # A tool call is the agent working on the workspace, not talking.
            self._apply_mood(self._mood.begin_command("write"))
            result = data.get("result") if isinstance(data.get("result"), dict) else {}
            self.query_one(ChatView).add_tool_card(
                str(data.get("tool") or "tool"),
                target=str(data.get("target") or ""),
                state="ok" if result.get("ok", True) else "refused",
                detail=str(result.get("error") or result.get("output") or "")[:500],
            )
        elif kind == "run.approval" and data.get("approval_id") and not data.get("status"):
            self._show_run_approval(str(event.get("run_id") or self._active_run_id), data)
        elif kind == "run.approval":
            self._settle_question(data)
        elif kind == "run.failed":
            with contextlib.suppress(Exception):
                self.query_one(StatusLine).set_message(str(data.get("reason") or "run failed"), kind="error")

    def _show_run_approval(self, run_id: str, data: dict[str, Any]) -> None:
        approval_id = str(data.get("approval_id") or "")
        if not approval_id:
            return
        if data.get("kind") == "question":
            self._pending_question = (run_id, approval_id)
            choices = (data.get("arguments") or {}).get("choices") or []
            options = f"\n  {' / '.join(str(c) for c in choices)}" if choices else ""
            self._write(
                Text(f"FARADAY asks: {data.get('target') or ''}{options}\n  Type your answer.", style=theme.WARNING)
            )
            return
        if self._modal_kind:
            if all(str(item.get("approval_id") or "") != approval_id for _, item in self._pending_run_approvals):
                self._pending_run_approvals.append((run_id, dict(data)))
            return
        self._modal_kind = "approval"
        allow_run = (
            not bool(data.get("network"))
            and str(data.get("kind") or "") in ("write", "shell")
        )
        reason = (
            f"{data.get('tool') or 'tool'} would change "
            f"{data.get('target') or 'the workspace'}\n{str(data.get('diff') or '')[:1800]}"
        )
        screen = ApprovalScreen(
            str(data.get("tool") or "run tool"),
            reason=reason,
            rule="workspace run",
            allow_run=allow_run,
        )
        self.push_screen(
            screen,
            callback=lambda approved: self._run_approval_result(
                run_id, approval_id, bool(approved), grant_run=bool(approved and screen.grant_run)
            ),
        )

    def _drain_pending_run_approvals(self) -> None:
        # A question left over from a run that has ended can no longer be answered: drop it.
        self._pending_run_approvals = [
            (run_id, data) for run_id, data in self._pending_run_approvals if run_id == self._active_run_id
        ]
        if not self._modal_kind and self._pending_run_approvals:
            next_run_id, next_data = self._pending_run_approvals.pop(0)
            self._show_run_approval(next_run_id, next_data)

    def _run_approval_result(
        self, run_id: str, approval_id: str, approved: bool, *, grant_run: bool = False
    ) -> None:
        self._modal_kind = None
        self.run_worker(
            lambda: self._post_run_approval(run_id, approval_id, approved, grant_run=grant_run),
            name="run-approval",
            thread=True,
            exit_on_error=False,
        )
        self._drain_pending_run_approvals()

    def _settle_question(self, data: dict[str, Any]) -> None:
        # Answered in the App, expired, or cancelled: the next line is a note again.
        if self._pending_question and data.get("approval_id") == self._pending_question[1]:
            self._pending_question = None

    def _talk_to_run(self, line: str) -> bool:
        """A line typed while a run works: the answer to its question, or a note."""
        run_id = self._active_run_id
        if not run_id or line.startswith("/"):
            return False
        question, self._pending_question = self._pending_question, None
        if question and question[0] == run_id:
            self._write(Text(f"YOU  (answer) {line}", style=theme.BRIGHT))
            self._start_talk(lambda: self.gateway.answer(run_id, question[1], line))
        else:
            self._write(Text(f"YOU  (note) {line}", style=theme.BRIGHT))
            self._start_talk(lambda: self.gateway.steer(run_id, line))
        return True

    def _start_talk(self, send: Any) -> None:
        def post() -> None:
            try:
                send()
            except Exception as exc:  # noqa: BLE001 - a refusal is visible, not a crash
                with contextlib.suppress(Exception):
                    self.call_from_thread(
                        self.query_one(StatusLine).set_message, f"not sent: {exc}", "error"
                    )

        self.run_worker(post, name="run-talk", group="run-talk", thread=True, exit_on_error=False)

    def _post_run_approval(
        self, run_id: str, approval_id: str, approved: bool, *, grant_run: bool = False
    ) -> None:
        try:
            self.gateway.approve(run_id, approval_id, approved, grant_run=grant_run)
        except Exception as exc:  # noqa: BLE001 - a refusal is visible, not a crash
            with contextlib.suppress(Exception):
                self.call_from_thread(
                    self.query_one(StatusLine).set_message,
                    f"approval failed: {type(exc).__name__}: {exc}",
                    "error",
                )

    def _run_workbench(self, line: str) -> None:
        run_id = ""
        try:
            started = self.gateway.start_run(
                {
                    "prompt": line,
                    "workspace": self.run_workspace,
                    "agent": self.state.agent or "builder",
                    "mode": self.state.session.mode,
                    "perms": self.state.session.perms,
                }
            )
            run = started.get("run") if isinstance(started.get("run"), dict) else {}
            run_id = str(run.get("id") or started.get("run_id") or "")
            if not run_id:
                raise RuntimeError("workbench did not return a run id")
            self.call_from_thread(self._set_active_run, run_id)
            terminal: dict[str, Any] = {}
            for event in self.gateway.stream_run(run_id):
                if not isinstance(event, dict):
                    continue
                self.call_from_thread(self._apply_run_event, event)
                if str(event.get("kind") or "") in {"run.done", "run.failed", "run.cancelled"}:
                    terminal = event.get("data") if isinstance(event.get("data"), dict) else {}
                    break
            if not terminal:
                snapshot = self.gateway.run(run_id)
                row = snapshot.get("run") if isinstance(snapshot.get("run"), dict) else {}
                terminal = {"status": row.get("status"), "reason": row.get("detail") or ""}
            status = str(terminal.get("status") or "")
            text = str(terminal.get("text") or terminal.get("reason") or "")
            result = {
                "ok": status == "succeeded",
                "output": text,
                "exit": False,
                "run_id": run_id,
            }
        except Exception as exc:  # noqa: BLE001 - one bad run must not end the screen
            result = {"ok": False, "output": f"{type(exc).__name__}: {exc}", "exit": False, "run_id": run_id}
        try:
            self.call_from_thread(self._finish_line, line, result)
        except Exception:  # noqa: BLE001 - the screen closed while the run was active
            return

    # -- approvals ---------------------------------------------------------
    def _approve_from_worker(self, decision: Any, action: str) -> bool:
        event = threading.Event()
        holder: dict[str, Any] = {"approved": False, "action": action, "expired": False}
        try:
            self.call_from_thread(self._open_approval, decision, action, event, holder)
        except Exception:  # noqa: BLE001 - the screen closed before the prompt
            return False
        if not event.wait(timeout=125.0):
            holder["approved"] = False
            holder["expired"] = True
        return bool(holder["approved"])

    def _open_approval(
        self,
        decision: Any,
        action: str,
        event: threading.Event,
        holder: dict[str, Any],
    ) -> None:
        if self._approval is not None:
            event.set()
            return
        if self._modal_kind is None:
            self._modal_kind = "approval"
        self._approval = (event, holder)
        self.push_screen(
            ApprovalScreen(
                str(action),
                reason=str(getattr(decision, "reason", "") or ""),
                rule=str(getattr(decision, "rule", "") or ""),
            ),
            callback=lambda result: self._approval_result(result, event, holder),
        )

    def _approval_result(self, result: bool | None, event: threading.Event, holder: dict[str, Any]) -> None:
        holder["approved"] = bool(result)
        self._approval = None
        if self._modal_kind == "approval":
            self._modal_kind = None
        event.set()

    def resolve_approval(self, approved: bool) -> None:
        """Resolve the pending approval; used by tests and an explicit owner key."""
        pending = self._approval
        if pending is None:
            return
        event, holder = pending
        holder["approved"] = bool(approved)
        self._approval = None
        if self._modal_kind == "approval":
            self._modal_kind = None
        event.set()
        with contextlib.suppress(Exception):
            if isinstance(self.screen, ApprovalScreen):
                self.pop_screen()

    # -- status ------------------------------------------------------------
    def _refresh_status(self) -> None:
        if self._status_busy:
            return
        self._status_busy = True
        self.run_worker(
            self._probe_status,
            name="console-status",
            group="status",
            thread=True,
            exclusive=True,
            exit_on_error=False,
        )

    def _probe_status(self) -> None:
        try:
            payload = self.state.snapshot().as_dict()
        except Exception as exc:  # noqa: BLE001 - a broken probe must not blank the screen
            payload = {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}
        try:
            self.call_from_thread(self._apply_status, payload)
        except Exception:  # noqa: BLE001 - the screen may be closing
            return

    def _apply_status(self, payload: dict[str, Any]) -> None:
        self._status_busy = False
        if self._eye.backend == "underlay" and not self._underlay_live():
            poll = getattr(self._eye.proc, "poll", None)
            code = poll() if callable(poll) else None
            self._eye.backend = "cells"
            self._eye.proc = None
            self._eye.notice = f"eye exited ({code})" if code not in (None, 0) else ""
            with contextlib.suppress(Exception):
                self._sync_screen_classes()
                self.query_one(ChatView).refresh_hero()
                self._apply_wallpaper(self.wallpaper_mode, announce=False, save=False)
                self.query_one(StatusLine).set_eye(self._mood.mood, self._eye.backend, self._eye.notice)
        with contextlib.suppress(Exception):
            self.query_one(StatusLine).set_snapshot(payload)

    # -- run actions -------------------------------------------------------
    def cancel_active_run(self) -> dict[str, Any] | None:
        if not self._active_run_id:
            self._cancel_requested.set()
            with contextlib.suppress(Exception):
                self.query_one(StatusLine).set_message(
                    "cancel requested; waiting for the provider to exit", kind="warning"
                )
            return None
        try:
            result = self.gateway.cancel(self._active_run_id)
        except Exception as exc:  # noqa: BLE001 - a visible refusal is the contract
            with contextlib.suppress(Exception):
                self.query_one(StatusLine).set_message(f"cancel refused: {exc}", kind="error")
            return None
        self._cancel_requested.set()
        return result

    def action_cancel_turn(self) -> None:
        self.cancel_active_run()


def run(
    state: repl_mod.ReplState,
    *,
    nebula: bool = False,
    cwd: str | os.PathLike[str] | None = None,
    backdrop: str | None = None,
    transparent: bool = False,
) -> int:
    FaradayConsole(
        state, nebula=nebula, cwd=cwd, backdrop=backdrop, transparent=transparent
    ).run()
    return 0


# The new app name for callers that import it from the app module. The package
# keeps ``FaradayTUI`` as the legacy compatibility class.
FaradayTUI = FaradayConsole


def run_if_interactive(
    state: repl_mod.ReplState,
    *,
    nebula: bool = False,
    cwd: str | os.PathLike[str] | None = None,
    backdrop: str | None = None,
    transparent: bool = False,
) -> bool:
    """Start the console only when both ends are a terminal."""
    if os.environ.get("FARADAY_TUI", "1").strip().lower() in ("0", "false", "no", "off"):
        return False
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return False
    run(state, nebula=nebula, cwd=cwd, backdrop=backdrop, transparent=transparent)
    return True
