"""A tiny HTTP server on a private Unix socket.

Why not another TCP port: the Cloudflare tunnel only needs the Node site, and a
mode-0600 UDS plus SO_PEERCRED means another local user cannot reach the control
plane even if they guess the path. The bearer token is a second lock for the
proxy itself.
"""

from __future__ import annotations

import collections
import hmac
import contextlib
import json
import logging
import os
import secrets
import signal
import socket
import socketserver
import sqlite3
import struct
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .. import budget as budget_mod, config as config_mod, paths
from ..everywhere import EverywhereError
from ..folders import FolderError
from ..parts import PartsError
from ..improve import apply as improve_apply
from ..improve import lessons as improve_lessons
from ..improve.store import OpportunityStore as ImproveStore
from ..improve.store import StoreError as ImproveStoreError
from ..outbox import (
    DigestMismatch,
    Outbox,
    ascii_address,
    transports as outbox_transports,
)
from ..workbench.service import WorkbenchError, WorkbenchService
from ..workbench.uploads import body_limit
from . import actions as actions_mod
from . import api, view
from . import chat as chat_mod

LOGGER = logging.getLogger("faraday.control")
# An idle run stream (model load, a long tool, an approval wait) sends an SSE
# comment this often, so clients and the web host can use short read timeouts.
RUN_STREAM_HEARTBEAT_S = 10.0
SNAPSHOT_EVENTS = 20
READ_ROUTES = {
    "/v1/health",
    "/v1/snapshot",
    "/v1/events",
    "/v1/logs",
    "/v1/config",
    "/v1/skills",
    "/v1/agents",
    "/v1/knowledge",
    "/v1/market",
    "/v1/addons",
    "/v1/addons/support",
    "/v1/addons/directories",
    "/v1/addons/folders",
    "/v1/addons/setup",
    "/v1/sessions",
    "/v1/connectors",
    "/v1/autonomy",
    "/v1/gpu",
    "/v1/desktop",
    "/v1/desktop/capture",
    "/v1/workbench/automations",
    "/v1/workbench/jobs",
    "/v1/workbench/workspaces",
    "/v1/workbench/projects",
    "/v1/workbench/chats",
    "/v1/workbench/projects/files",
    "/v1/workbench/projects/discover",
    "/v1/workbench/projects/instructions",
    "/v1/workbench/projects/git-status",
    "/v1/workbench/projects/scripts",
    "/v1/workbench/diff",
    "/v1/workbench/setup",
    "/v1/workbench/models",
    "/v1/workbench/devices",
    "/v1/workbench/remote/status",
    "/v1/voice/status",
    "/v1/google/status",
    "/v1/google/brief",
    "/v1/accounts/status",
    "/v1/accounts/brief",
    "/v1/accounts/list",
    "/v1/workbench/quotas",
    "/v1/workbench/usage",
    "/v1/workbench/preview",
    "/v1/workbench/sites",
    "/v1/workbench/sites/page",
    "/v1/workbench/sites/live",
    "/v1/workbench/sites/stage",
    "/v1/workbench/agents",
    "/v1/workbench/mcp",
    "/v1/workbench/plugins",
    "/v1/workbench/settings",
    "/v1/workbench/settings/schema",
    "/v1/workbench/settings/revisions",
    "/v1/workbench/customization/roster",
    "/v1/workbench/customization/skills",
    "/v1/workbench/customization/revisions",
    "/v1/workbench/team",
    "/v1/workbench/team/advice",
    "/v1/workbench/keys",
    "/v1/outbox",
    "/v1/improve/cards",
    "/v1/improve/lessons",
}
WRITE_ROUTES = {
    "/v1/connectors/install",
    "/v1/connectors/add",
    "/v1/connectors/remove",
    "/v1/connectors/enable",
    "/v1/connectors/disable",
    "/v1/market/scan",
    "/v1/market/enable",
    "/v1/market/approve",
    "/v1/market/disable",
    "/v1/market/share",
    "/v1/market/unshare",
    "/v1/addons/share",
    "/v1/addons/unshare",
    "/v1/addons/directories/refresh",
    "/v1/addons/directories/fetch",
    "/v1/addons/directories/install",
    "/v1/addons/tools",
    "/v1/addons/setup/folder",
    "/v1/addons/setup/test",
    "/v1/workbench/connectors/secret",
    "/v1/workbench/keys/remove",
    "/v1/autonomy",
    "/v1/gpu/extend",
    "/v1/chat",
    "/v1/chat/stream",
    "/v1/chat/approve",
    "/v1/voice/transcribe",
    "/v1/voice/speak",
    "/v1/workbench/preferences",
    "/v1/workbench/projects",
    "/v1/workbench/projects/add-found",
    "/v1/workbench/projects/create",
    "/v1/workbench/projects/remove",
    "/v1/workbench/projects/attach",
    "/v1/workbench/projects/attach-file",
    "/v1/workbench/projects/touch",
    "/v1/workbench/projects/trust",
    "/v1/workbench/projects/pin",
    "/v1/workbench/chats/create",
    "/v1/workbench/chats/update",
    "/v1/workbench/chats/move",
    "/v1/workbench/chats/remove",
    "/v1/workbench/chats/workspace",
    "/v1/workbench/projects/open-editor",
    "/v1/workbench/projects/git-commit-push",
    "/v1/workbench/projects/scripts/add",
    "/v1/workbench/projects/scripts/run",
    "/v1/workbench/jobs/create",
    "/v1/workbench/jobs/toggle-gpu",
    "/v1/workbench/jobs/run",
    "/v1/workbench/jobs/done",
    "/v1/workbench/usage/refresh",
    "/v1/workbench/system/refresh",
    "/v1/workbench/system/fix-plan",
    "/v1/workbench/system/fix",
    "/v1/workbench/sites/save",
    "/v1/workbench/sites/rename",
    "/v1/workbench/sites/stage/start",
    "/v1/workbench/sites/stage/merge",
    "/v1/workbench/sites/stage/discard",
    "/v1/workbench/sites/open",
    "/v1/workbench/runs",
    "/v1/workbench/devices/start",
    "/v1/workbench/helpers/signin",
    "/v1/workbench/helpers/check",
    "/v1/workbench/devices/stop",
    "/v1/workbench/devices/pair",
    "/v1/workbench/devices/forget",
    "/v1/workbench/devices/ping",
    "/v1/workbench/devices/sites",
    "/v1/workbench/devices/stop-site",
    "/v1/workbench/devices/publish",
    "/v1/workbench/remote/open",
    "/v1/workbench/remote/close",
    "/v1/workbench/remote/pair/qr",
    "/v1/workbench/remote/pair/confirm",
    "/v1/workbench/remote/revoke",
    "/v1/workbench/remote/revoke-all",
    "/v1/workbench/memory/reset",
    "/v1/workbench/automations/validate",
    "/v1/workbench/automations/preview",
    "/v1/workbench/automations/apply",
    "/v1/workbench/agents/run",
    "/v1/workbench/mcp/reload",
    "/v1/workbench/plugins/validate",
    "/v1/workbench/plugins/install",
    "/v1/workbench/settings/validate",
    "/v1/workbench/settings/preview",
    "/v1/workbench/settings/apply",
    "/v1/workbench/settings/revert",
    "/v1/workbench/customization/roster/validate",
    "/v1/workbench/customization/roster/preview",
    "/v1/workbench/customization/roster/apply",
    "/v1/workbench/customization/skills/validate",
    "/v1/workbench/customization/skills/preview",
    "/v1/workbench/customization/skills/apply",
    "/v1/workbench/customization/revert",
    "/v1/workbench/team/preview",
    "/v1/workbench/team/apply",
    "/v1/actions/preview",
    "/v1/actions/execute",
    "/v1/outbox/edit",
    "/v1/outbox/send",
    "/v1/outbox/delete",
    "/v1/outbox/reopen",
    "/v1/improve/apply",
    "/v1/improve/undo",
    "/v1/improve/decline",
    "/v1/improve/never",
    "/v1/improve/lessons/forget",
}


class BodyError(RuntimeError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _everywhere_status(exc: EverywhereError) -> int:
    message = str(exc).lower()
    if "journal" in message:
        return 409
    if "unknown add-on" in message or "is gone" in message:
        return 404
    return 400


class TokenError(RuntimeError):
    """The token file exists but cannot be read; it is not replaced."""


def ensure_token(path: Path) -> str:
    """The bearer token, minted once and never rotated by accident.

    Only an absent file is a request to mint one. A file that exists but
    cannot be read is a permissions or corruption problem: minting over it
    would invalidate the token the running service hands out and the proxy
    sends, so that case is refused by name instead.
    """
    try:
        existing = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        existing = ""
    except OSError as exc:
        raise TokenError(
            f"cannot read {path}: {exc}; refusing to replace a token file"
        ) from exc
    if existing:
        try:
            path.chmod(0o600)
        except OSError:
            pass
        return existing
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    token = secrets.token_urlsafe(32)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(token + "\n", encoding="utf-8")
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return token


class ControlServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(
        self,
        address: str,
        handler: type[BaseHTTPRequestHandler],
        *,
        cfg: dict[str, Any],
        token: str,
        snapshot_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        interval: float = 3.0,
        start_publisher: bool = False,
        workbench: WorkbenchService | None = None,
    ) -> None:
        self.cfg = cfg
        self.token = token
        self.workbench = workbench or WorkbenchService(cfg)
        self._outbox: Outbox | None = None
        self.snapshot_fn = snapshot_fn or view.snapshot
        self.interval = max(0.5, float(interval))
        self.chat = chat_mod.ChatManager(cfg)
        self.actions = actions_mod.ActionManager(cfg)
        self._post_times: list[float] = []
        self._post_lock = threading.Lock()
        self.stop_event = threading.Event()
        self._condition = threading.Condition()
        self._events: collections.deque[tuple[int, str]] = collections.deque(
            maxlen=SNAPSHOT_EVENTS
        )
        self._sequence = 0
        # Snapshot builds are expensive (systemctl, ss, a TLS probe). Nothing
        # needs one when no browser holds an SSE connection, so the publisher
        # sleeps instead of rebuilding the same document every interval. The
        # first subscriber triggers an immediate publish.
        self._subscribers = 0
        self._started = time.monotonic()
        super().__init__(address, handler)
        self.timeout = 0.5
        if start_publisher:
            self.start_publisher()

    @property
    def outbox(self) -> Outbox:
        if self._outbox is None:
            self._outbox = Outbox()
        return self._outbox

    def server_bind(self) -> None:
        path = Path(self.server_address)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if path.is_socket():
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                probe.connect(str(path))
            except OSError:
                path.unlink(missing_ok=True)
            else:
                raise RuntimeError(f"control socket already in use: {path}")
            finally:
                probe.close()
        elif path.exists():
            raise RuntimeError(f"refusing to replace non-socket {path}")
        super().server_bind()
        os.chmod(path, 0o600)

    def server_close(self) -> None:
        self.stop_event.set()
        self.wake()
        super().server_close()
        try:
            Path(self.server_address).unlink(missing_ok=True)
        except OSError:
            pass

    def verify_request(self, request: socket.socket, client_address: Any) -> bool:
        option = getattr(socket, "SO_PEERCRED", None)
        if option is None:  # non-Linux; the mode-0600 socket remains the gate
            return True
        try:
            raw = request.getsockopt(socket.SOL_SOCKET, option, struct.calcsize("3i"))
            _pid, uid, _gid = struct.unpack("3i", raw)
        except OSError:
            return False
        return uid == os.getuid()

    def uptime(self) -> float:
        return round(time.monotonic() - self._started, 1)

    def allow_post(self) -> bool:
        control = (
            self.cfg.get("control") if isinstance(self.cfg.get("control"), dict) else {}
        )
        try:
            limit = max(1, int(control.get("rate_limit_per_min", 120)))
        except (TypeError, ValueError):
            limit = 120
        now = time.monotonic()
        with self._post_lock:
            self._post_times = [
                moment for moment in self._post_times if now - moment < 60.0
            ]
            if len(self._post_times) >= limit:
                return False
            self._post_times.append(now)
        return True

    def start_publisher(self) -> None:
        thread = threading.Thread(
            target=self._publish_loop, name="faraday-control-sse", daemon=True
        )
        thread.start()

    def _publish_loop(self) -> None:
        while not self.stop_event.is_set():
            if self.subscriber_count() == 0:
                if self.stop_event.wait(self.interval):
                    break
                continue
            try:
                self.publish_snapshot()
            except Exception as exc:  # noqa: BLE001 - keep the loop alive
                LOGGER.warning("snapshot publish failed: %s", exc)
            if self.stop_event.wait(self.interval):
                break

    def subscribe(self) -> int:
        with self._condition:
            self._subscribers += 1
            return self._subscribers

    def unsubscribe(self) -> int:
        with self._condition:
            self._subscribers = max(0, self._subscribers - 1)
            return self._subscribers

    def subscriber_count(self) -> int:
        with self._condition:
            return self._subscribers

    def publish_snapshot(self) -> tuple[int, str]:
        payload = self.snapshot_fn(self.cfg)
        body = json.dumps(payload, default=str, separators=(",", ":"))
        with self._condition:
            self._sequence += 1
            self._events.append((self._sequence, body))
            self._condition.notify_all()
            return self._sequence, body

    def events_since(self, last_id: int) -> list[tuple[int, str]]:
        with self._condition:
            return [
                (event_id, body)
                for event_id, body in self._events
                if event_id > last_id
            ]

    def wait_for_events(self, last_id: int, timeout: float) -> list[tuple[int, str]]:
        with self._condition:
            # EventSource keeps its last ID across a reconnect. If the control
            # service restarted, its sequence starts over and the browser's ID
            # is ahead of every event. Returning nothing until the new sequence
            # catches up leaves the page stale for minutes, so send the latest
            # snapshot immediately and let the connection resume from there.
            if self._events and last_id > self._events[-1][0]:
                return [self._events[-1]]
            self._condition.wait_for(
                lambda: self._sequence > last_id or self.stop_event.is_set(),
                timeout=timeout,
            )
            if self._events and last_id > self._events[-1][0]:
                return [self._events[-1]]
            return [
                (event_id, body)
                for event_id, body in self._events
                if event_id > last_id
            ]

    def wake(self) -> None:
        with self._condition:
            self._condition.notify_all()


class ControlHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "FaradayControl/0.1"
    sys_version = ""
    # Per-connection socket timeout: an idle or half-sent request (or an idle
    # keep-alive) is dropped instead of holding a thread forever. 30 s, not 15,
    # because the same timeout bounds a write to a slow SSE or chat reader.
    timeout = 30

    def address_string(self) -> str:
        return "unix"

    def log_message(self, format: str, *args: Any) -> None:
        LOGGER.debug("%s - %s", self.address_string(), format % args)

    _GET_ROUTES: dict[str, str] = {
        "/v1/outbox": "_get_outbox",
        "/v1/improve/cards": "_get_improve_cards",
        "/v1/improve/lessons": "_get_improve_lessons",
        "/v1/health": "_get_health",
        "/v1/snapshot": "_get_snapshot",
        "/v1/events": "_get_events",
        "/v1/logs": "_get_logs",
        "/v1/config": "_get_config",
        "/v1/skills": "_get_skills",
        "/v1/agents": "_get_agents",
        "/v1/knowledge": "_get_knowledge",
        "/v1/connectors": "_get_connectors",
        "/v1/market": "_get_market",
        "/v1/addons": "_get_addons",
        "/v1/addons/directories": "_get_addons_directories",
        "/v1/addons/support": "_get_addons_support",
        "/v1/addons/folders": "_get_addons_folders",
        "/v1/addons/setup": "_get_addons_setup",
        "/v1/autonomy": "_get_autonomy",
        "/v1/gpu": "_get_gpu",
        "/v1/desktop": "_get_desktop",
        "/v1/desktop/capture": "_get_desktop_capture",
        "/v1/sessions": "_get_sessions",
        "/v1/accounts/status": "_get_accounts_status",
        "/v1/accounts/brief": "_get_accounts_status",
        "/v1/accounts/list": "_get_accounts_status",
        "/v1/google/status": "_get_google_status",
        "/v1/google/brief": "_get_google_status",
        "/v1/voice/status": "_get_voice_status",
        "/v1/workbench/bootstrap": "_get_workbench_bootstrap",
        "/v1/workbench/setup": "_get_workbench_setup",
        "/v1/workbench/preview": "_get_workbench_preview",
        "/v1/workbench/sites": "_get_workbench_sites",
        "/v1/workbench/sites/page": "_get_workbench_sites_page",
        "/v1/workbench/sites/live": "_get_workbench_sites_live",
        "/v1/workbench/sites/stage": "_get_workbench_sites_stage",
        "/v1/workbench/projects/instructions": "_get_workbench_projects_instructions",
        "/v1/workbench/diff": "_get_workbench_diff",
        "/v1/workbench/models": "_get_workbench_models",
        "/v1/workbench/devices": "_get_workbench_devices",
        "/v1/workbench/remote/status": "_get_workbench_remote_status",
        "/v1/workbench/quotas": "_get_workbench_quotas",
        "/v1/workbench/usage": "_get_workbench_usage",
        "/v1/workbench/runs": "_get_workbench_runs",
        "/v1/workbench/conversations": "_get_workbench_conversations",
        "/v1/workbench/automations": "_get_workbench_automations",
        "/v1/workbench/jobs": "_get_workbench_jobs",
        "/v1/workbench/workspaces": "_get_workbench_workspaces",
        "/v1/workbench/projects": "_get_workbench_projects",
        "/v1/workbench/chats": "_get_workbench_chats",
        "/v1/workbench/projects/files": "_get_workbench_projects_files",
        "/v1/workbench/projects/discover": "_get_workbench_projects_discover",
        "/v1/workbench/projects/git-status": "_get_workbench_projects_git_status",
        "/v1/workbench/projects/scripts": "_get_workbench_projects_scripts",
        "/v1/workbench/agents": "_get_workbench_agents",
        "/v1/workbench/mcp": "_get_workbench_mcp",
        "/v1/workbench/plugins": "_get_workbench_plugins",
        "/v1/workbench/settings": "_get_workbench_settings",
        "/v1/workbench/settings/schema": "_get_workbench_settings_schema",
        "/v1/workbench/settings/revisions": "_get_workbench_settings_revisions",
        "/v1/workbench/customization/roster": "_get_workbench_customization_roster",
        "/v1/workbench/customization/skills": "_get_workbench_customization_skills",
        "/v1/workbench/customization/revisions": "_get_workbench_customization_revisions",
        "/v1/workbench/team": "_get_workbench_team",
        "/v1/workbench/team/advice": "_get_workbench_team_advice",
        "/v1/workbench/keys": "_get_workbench_keys",
        "/v1/workbench/preferences": "_get_workbench_preferences",
        "/v1/workbench/events": "_get_workbench_events",
    }

    def _get_outbox(self, path, query) -> None:
        try:
            drafts = self.server.outbox.list(
                states=("draft", "sending", "failed", "unknown")
            )
            self._json(
                200,
                {
                    "ok": True,
                    "drafts": [
                        {
                            **draft.as_dict(),
                            "delivered": {
                                address: ascii_address(address)
                                for address in (*draft.to, *draft.cc, *draft.bcc)
                            },
                            "digest": Outbox.digest(draft),
                            "new_recipients": list(
                                self.server.outbox.new_recipients(draft)
                            ),
                        }
                        for draft in drafts
                    ],
                },
            )
        except Exception as exc:  # noqa: BLE001 - return a visible storage failure
            LOGGER.warning("outbox read failed: %s", exc)
            self._json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return

    def _get_improve_cards(self, path, query) -> None:
        try:
            store = ImproveStore(config_mod.data_dir(self.server.cfg) / "improve.db")
            self._json(200, {"ok": True, "cards": improve_apply.cards(store)})
        except (ImproveStoreError, OSError, ValueError) as exc:
            LOGGER.warning("improvement card read failed: %s", exc)
            self._json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return

    def _get_improve_lessons(self, path, query) -> None:
        try:
            store = improve_lessons.LessonStore(config_mod.data_dir(self.server.cfg) / "improve-lessons.db")
            self._json(200, {"ok": True, "lessons": store.list()})
        except (sqlite3.Error, OSError, ValueError) as exc:
            LOGGER.warning("improvement lessons read failed: %s", exc)
            self._json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return

    def _get_health(self, path, query) -> None:
        self._json(
            200,
            {
                "ok": True,
                "service": "faraday-control",
                "version": "0.1",
                "pid": os.getpid(),
                "uptime_s": self.server.uptime(),
                "snapshot_interval_s": self.server.interval,
                "token_ok": True,
            },
        )
        return

    def _get_snapshot(self, path, query) -> None:
        try:
            payload = self.server.snapshot_fn(self.server.cfg)
        except Exception as exc:  # noqa: BLE001 - answer instead of closing the socket
            LOGGER.warning("control snapshot failed: %s", exc)
            self._json(
                500,
                {"ok": False, "error": f"{type(exc).__name__}: {exc}"},
            )
            return
        self._json(200, payload)
        return

    def _get_events(self, path, query) -> None:
        self._events()
        return

    def _get_logs(self, path, query) -> None:
        unit = (query.get("unit") or ["site"])[0]
        try:
            lines = int((query.get("lines") or ["80"])[0])
        except ValueError:
            lines = 80
        self._json(200, api.logs(unit, lines=lines))
        return

    def _get_config(self, path, query) -> None:
        self._json(200, api.config_summary(self.server.cfg))
        return

    def _get_skills(self, path, query) -> None:
        self._json(200, api.skills())
        return

    def _get_agents(self, path, query) -> None:
        self._json(200, api.agents_payload())
        return

    def _get_knowledge(self, path, query) -> None:
        self._json(
            200, api.knowledge(self.server.cfg, query=(query.get("q") or [""])[0])
        )
        return

    def _get_connectors(self, path, query) -> None:
        self._json(200, api.connectors())
        return

    def _get_market(self, path, query) -> None:
        self._json(200, api.market_payload())
        return

    def _get_addons(self, path, query) -> None:
        self._json(200, api.addons_payload(self.server.workbench))
        return

    def _get_addons_directories(self, path, query) -> None:
        self._json(200, api.directories_search((query.get("q") or [""])[0][:200]))
        return

    def _get_addons_support(self, path, query) -> None:
        item_id = (query.get("id") or [""])[0]
        try:
            self._json(200, api.addons_support(item_id))
        except EverywhereError as exc:
            self._json(_everywhere_status(exc), {"ok": False, "error": str(exc)})
        return

    def _get_addons_folders(self, path, query) -> None:
        folder_path = (query.get("path") or [""])[0]
        try:
            self._json(200, api.addons_folders(folder_path))
        except FolderError as exc:
            self._json(400, {"ok": False, "error": {"code": "folder", "message": str(exc)}})
        return

    def _get_addons_setup(self, path, query) -> None:
        item_id = (query.get("id") or [""])[0]
        payload = api.addons_setup(item_id)
        if payload is None:
            self._json(
                404,
                {"ok": False, "error": {"code": "not_found", "message": f"unknown add-on {item_id!r}"}},
            )
        else:
            self._json(200, payload)
        return

    def _get_autonomy(self, path, query) -> None:
        self._json(200, api.autonomy_payload(self.server.cfg))
        return

    def _get_gpu(self, path, query) -> None:
        self._json(200, api.gpu_payload(self.server.cfg))
        return

    def _get_desktop(self, path, query) -> None:
        self._json(200, api.desktop_status(self.server.cfg))
        return

    def _get_desktop_capture(self, path, query) -> None:
        status, payload = api.desktop_capture(self.server.cfg)
        self._json(status, payload)
        return

    def _get_sessions(self, path, query) -> None:
        try:
            limit = int((query.get("limit") or ["10"])[0])
        except ValueError:
            limit = 10
        self._json(200, api.sessions_payload(limit))
        return

    def _get_accounts_status(self, path, query) -> None:
        from .. import accounts

        try:
            if path.endswith("brief"):
                self._json(200, accounts.brief())
            else:
                found, problems = accounts.store.scan()
                self._json(
                    200,
                    {"connected": bool(found or problems), "accounts": len(found)}
                    if path.endswith("status")
                    else {"accounts": found, "problems": problems},
                )
        except accounts.store.AccountError as exc:
            self._json(502, {"ok": False, "error": {"code": "accounts", "message": str(exc)}})
        return

    def _get_google_status(self, path, query) -> None:
        from .. import google_read

        try:
            self._json(200, google_read.brief() if path.endswith("brief") else google_read.status())
        except google_read.GoogleError as exc:
            self._json(502, {"ok": False, "error": {"code": "google", "message": str(exc)}})
        return

    def _get_voice_status(self, path, query) -> None:
        from .. import voice, voice_google

        cfg = self.server.cfg
        google = voice_google.ready(cfg, key=voice_google.api_key(cfg))
        self._json(200, {**voice.status(), "google_ready": google})
        return

    def _get_workbench_bootstrap(self, path, query) -> None:
        self._workbench_call(self.server.workbench.bootstrap)
        return

    def _get_workbench_setup(self, path, query) -> None:
        self._workbench_call(self.server.workbench.setup)
        return

    def _get_workbench_preview(self, path, query) -> None:
        project = (query.get("project") or [""])[0]
        self._workbench_call(lambda: self.server.workbench.preview(project))
        return

    def _get_workbench_sites(self, path, query) -> None:
        def load():
            try:
                snap = self.server.snapshot_fn(self.server.cfg)
            except Exception:  # noqa: BLE001
                snap = None
            return self.server.workbench.sites_overview(snapshot=snap)

        self._workbench_call(load)
        return

    def _get_workbench_sites_page(self, path, query) -> None:
        project = (query.get("project") or [""])[0]
        staging = (query.get("staging") or [""])[0] in ("1", "true")
        self._workbench_call(lambda: self.server.workbench.site_page(project, staging=staging))
        return

    def _get_workbench_sites_live(self, path, query) -> None:
        project = (query.get("project") or [""])[0]
        self._workbench_call(lambda: self.server.workbench.site_live(project))
        return

    def _get_workbench_sites_stage(self, path, query) -> None:
        project = (query.get("project") or [""])[0]
        want_diff = (query.get("diff") or [""])[0] in ("1", "true")
        service = self.server.workbench
        self._workbench_call(lambda: service.site_stage_diff(project) if want_diff else service.site_stage_status(project))
        return

    def _get_workbench_projects_instructions(self, path, query) -> None:
        project = (query.get("project") or [""])[0]
        self._workbench_call(lambda: self.server.workbench.project_trust(project))
        return

    def _get_workbench_diff(self, path, query) -> None:
        project = (query.get("project") or [""])[0]
        file = (query.get("file") or [""])[0]
        run = (query.get("run") or [""])[0]
        self._workbench_call(lambda: self.server.workbench.diff(project, file, run))
        return

    def _get_workbench_models(self, path, query) -> None:
        self._workbench_call(self.server.workbench.models)
        return

    def _get_workbench_devices(self, path, query) -> None:
        self._workbench_call(self.server.workbench.devices)
        return

    def _get_workbench_remote_status(self, path, query) -> None:
        self._workbench_call(self.server.workbench.remote_status)
        return

    def _get_workbench_quotas(self, path, query) -> None:
        self._workbench_call(self.server.workbench.quotas)
        return

    def _get_workbench_usage(self, path, query) -> None:
        self._workbench_call(self.server.workbench.usage_hub)
        return

    def _get_workbench_runs(self, path, query) -> None:
        try:
            limit = int((query.get("limit") or ["10"])[0])
        except ValueError:
            limit = 10
        workspace = (query.get("workspace") or [""])[0]
        self._workbench_call(lambda: self.server.workbench.runs(workspace, limit))
        return

    def _get_workbench_conversations(self, path, query) -> None:
        try:
            limit = int((query.get("limit") or ["30"])[0])
        except ValueError:
            self._json(
                400,
                {
                    "ok": False,
                    "error": {
                        "code": "invalid_limit",
                        "message": "limit must be an integer",
                    },
                },
            )
            return
        query_text = (query.get("q") or [""])[0]
        self._workbench_call(
            lambda: self.server.workbench.conversations(query_text, limit)
        )
        return

    def _get_workbench_automations(self, path, query) -> None:
        self._workbench_call(self.server.workbench.automations)
        return

    def _get_workbench_workspaces(self, path, query) -> None:
        self._workbench_call(self.server.workbench.workspaces)
        return

    def _get_workbench_projects(self, path, query) -> None:
        self._workbench_call(self.server.workbench.projects)
        return

    def _get_workbench_chats(self, path, query) -> None:
        self._workbench_call(self.server.workbench.chats)
        return

    def _get_workbench_projects_files(self, path, query) -> None:
        project = (query.get("project") or [""])[0]
        query_text = (query.get("q") or [""])[0]
        try:
            limit = int((query.get("limit") or ["50"])[0])
        except ValueError:
            self._json(
                400,
                {
                    "ok": False,
                    "error": {
                        "code": "invalid_file_search",
                        "message": "limit must be an integer",
                    },
                },
            )
            return
        self._workbench_call(
            lambda: self.server.workbench.project_files(project, query_text, limit)
        )

    def _get_workbench_jobs(self, path, query) -> None:
        self._workbench_call(self.server.workbench.list_jobs)

    def _get_workbench_projects_git_status(self, path, query) -> None:
        project = (query.get("project") or [""])[0]
        self._workbench_call(lambda: self.server.workbench.project_git_status(project))

    def _get_workbench_projects_scripts(self, path, query) -> None:
        project = (query.get("project") or [""])[0]
        self._workbench_call(lambda: self.server.workbench.project_scripts(project))
        return

    def _get_workbench_projects_discover(self, path, query) -> None:
        self._workbench_call(self.server.workbench.discover_projects)
        return

    def _get_workbench_agents(self, path, query) -> None:
        self._workbench_call(self.server.workbench.agents)
        return

    def _get_workbench_mcp(self, path, query) -> None:
        self._workbench_call(self.server.workbench.mcp_list)
        return

    def _get_workbench_plugins(self, path, query) -> None:
        self._workbench_call(self.server.workbench.plugins)
        return

    def _get_workbench_settings(self, path, query) -> None:
        self._workbench_call(self.server.workbench.settings)
        return

    def _get_workbench_settings_schema(self, path, query) -> None:
        self._workbench_call(self.server.workbench.settings_schema)
        return

    def _get_workbench_settings_revisions(self, path, query) -> None:
        self._workbench_call(self.server.workbench.settings_revisions)
        return

    def _get_workbench_customization_roster(self, path, query) -> None:
        self._workbench_call(self.server.workbench.customization_roster)
        return

    def _get_workbench_customization_skills(self, path, query) -> None:
        self._workbench_call(self.server.workbench.customization_skills)
        return

    def _get_workbench_customization_revisions(self, path, query) -> None:
        self._workbench_call(self.server.workbench.customization_revisions)
        return

    def _get_workbench_team(self, path, query) -> None:
        self._workbench_call(self.server.workbench.team_tree)
        return

    def _get_workbench_team_advice(self, path, query) -> None:
        self._workbench_call(self.server.workbench.team_advice)
        return

    def _get_workbench_keys(self, path, query) -> None:
        self._workbench_call(self.server.workbench.api_keys)
        return

    def _get_workbench_preferences(self, path, query) -> None:
        self._workbench_call(self.server.workbench.preferences)
        return

    def _get_workbench_events(self, path, query) -> None:
        self._workbench_events(query)
        return

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        if not self._authorized():
            self._json(401, {"ok": False, "error": "unauthorized"})
            return
        if path == "/v1/gpu/extend":
            self._json(405, {"ok": False, "error": "this route only accepts POST"})
            return
        query = parse_qs(parsed.query)
        route = self._GET_ROUTES.get(path)
        if route is not None:
            getattr(self, route)(path, query)
            return
        if path.startswith("/v1/workbench/conversations/"):
            rest = path[len("/v1/workbench/conversations/") :].strip("/")
            if rest.endswith("/export"):
                session_id = rest[: -len("/export")].strip("/")
                if not session_id or "/" in session_id:
                    self._json(404, {"ok": False, "error": f"unknown route {path}"})
                    return
                fmt = (query.get("format") or ["markdown"])[0]
                self._workbench_call(
                    lambda: self.server.workbench.export_conversation(session_id, fmt)
                )
                return
            session_id = rest
            if not session_id or "/" in session_id:
                self._json(404, {"ok": False, "error": f"unknown route {path}"})
                return
            self._workbench_call(lambda: self.server.workbench.conversation(session_id))
            return
        if path.startswith("/v1/workbench/workspaces/"):
            workspace_id = path[len("/v1/workbench/workspaces/") :].strip("/")
            if not workspace_id or "/" in workspace_id:
                self._json(404, {"ok": False, "error": f"unknown route {path}"})
                return
            self._workbench_call(lambda: self.server.workbench.workspace(workspace_id))
            return
        if path.startswith("/v1/workbench/plugins/"):
            rest = path[len("/v1/workbench/plugins/") :].strip("/")
            pieces = rest.split("/") if rest else []
            if len(pieces) == 2 and pieces[1] == "health":
                self._workbench_call(
                    lambda: self.server.workbench.plugin_health(pieces[0])
                )
                return
            plugin_id = rest
            if not plugin_id or "/" in plugin_id:
                self._json(404, {"ok": False, "error": f"unknown route {path}"})
                return
            self._workbench_call(lambda: self.server.workbench.plugin(plugin_id))
            return
        if path.startswith("/v1/workbench/customization/skills/"):
            rest = path[len("/v1/workbench/customization/skills/") :].strip("/")
            pieces = rest.split("/") if rest else []
            if len(pieces) != 2:
                self._json(404, {"ok": False, "error": f"unknown route {path}"})
                return
            self._workbench_call(
                lambda: self.server.workbench.customization_skill(pieces[0], pieces[1])
            )
            return
        if path.startswith("/v1/workbench/mcp/"):
            rest = path[len("/v1/workbench/mcp/") :].strip("/")
            pieces = rest.split("/") if rest else []
            if len(pieces) == 2 and pieces[1] == "health":
                self._workbench_call(
                    lambda: self.server.workbench.mcp_health(pieces[0])
                )
                return
            if len(pieces) == 2 and pieces[1] == "tools":
                refresh = (query.get("refresh") or [""])[0].lower() in {
                    "1",
                    "true",
                    "yes",
                }
                self._workbench_call(
                    lambda: self.server.workbench.mcp_tools(pieces[0], refresh)
                )
                return
            self._json(404, {"ok": False, "error": f"unknown route {path}"})
            return
        if path.startswith("/v1/workbench/automations/"):
            rest = path[len("/v1/workbench/automations/") :].strip("/")
            pieces = rest.split("/") if rest else []
            if len(pieces) == 2 and pieces[1] == "history":
                try:
                    limit = int((query.get("limit") or ["20"])[0])
                except ValueError:
                    self._json(
                        400,
                        {
                            "ok": False,
                            "error": {
                                "code": "invalid_limit",
                                "message": "limit must be an integer",
                            },
                        },
                    )
                    return
                self._workbench_call(
                    lambda: self.server.workbench.automation_history(pieces[0], limit)
                )
                return
            self._json(404, {"ok": False, "error": f"unknown route {path}"})
            return
        if path.startswith("/v1/workbench/runs/"):
            rest = path[len("/v1/workbench/runs/") :]
            if rest.endswith("/rollback"):
                run_id = rest[: -len("/rollback")].strip("/")
                if not run_id or "/" in run_id:
                    self._json(404, {"ok": False, "error": f"unknown route {path}"})
                    return
                self._workbench_call(lambda: self.server.workbench.rollback_preview(run_id))
                return
            if rest.endswith("/review"):
                run_id = rest[: -len("/review")].strip("/")
                if not run_id or "/" in run_id:
                    self._json(404, {"ok": False, "error": f"unknown route {path}"})
                    return
                self._workbench_call(lambda: self.server.workbench.review(run_id))
                return
            if rest.endswith("/copy"):
                run_id = rest[: -len("/copy")].strip("/")
                if not run_id or "/" in run_id:
                    self._json(404, {"ok": False, "error": f"unknown route {path}"})
                    return
                self._workbench_call(lambda: self.server.workbench.copy(run_id))
                return
            if rest.endswith("/events"):
                run_id = rest[: -len("/events")].strip("/")
                if not run_id or "/" in run_id:
                    self._json(404, {"ok": False, "error": f"unknown route {path}"})
                    return
                try:
                    after = int((query.get("after") or ["0"])[0])
                except ValueError:
                    self._json(
                        400,
                        {
                            "ok": False,
                            "error": {
                                "code": "invalid_after",
                                "message": "after must be an integer",
                            },
                        },
                    )
                    return
                self._workbench_call(
                    lambda: self.server.workbench.run_events(run_id, after)
                )
                return
            run_id = rest.strip("/")
            if not run_id or "/" in run_id:
                self._json(404, {"ok": False, "error": f"unknown route {path}"})
                return
            self._workbench_call(lambda: self.server.workbench.run(run_id))
            return
        self._json(404, {"ok": False, "error": f"unknown route {path}"})

    def do_POST(self) -> None:
        self._handle_mutation()

    def do_PUT(self) -> None:
        self._handle_mutation()

    _POST_ROUTES: dict[str, str] = {
        "/v1/improve/apply": "_post_improve_apply",
        "/v1/improve/undo": "_post_improve_apply",
        "/v1/improve/decline": "_post_improve_apply",
        "/v1/improve/never": "_post_improve_apply",
        "/v1/improve/lessons/forget": "_post_improve_lessons_forget",
        "/v1/outbox/edit": "_post_outbox_edit",
        "/v1/outbox/send": "_post_outbox_edit",
        "/v1/outbox/delete": "_post_outbox_edit",
        "/v1/outbox/reopen": "_post_outbox_edit",
        "/v1/connectors/install": "_post_connectors_install",
        "/v1/connectors/add": "_post_connectors_add",
        "/v1/connectors/remove": "_post_connectors_remove",
        "/v1/connectors/enable": "_post_connectors_enable",
        "/v1/connectors/disable": "_post_connectors_enable",
        "/v1/addons/share": "_post_addons_share",
        "/v1/addons/directories/refresh": "_post_addons_directories_refresh",
        "/v1/addons/tools": "_post_addons_tools",
        "/v1/addons/directories/fetch": "_post_addons_directories_fetch",
        "/v1/addons/directories/install": "_post_addons_directories_fetch",
        "/v1/addons/unshare": "_post_addons_unshare",
        "/v1/addons/setup/folder": "_post_addons_setup_folder",
        "/v1/addons/setup/test": "_post_addons_setup_test",
        "/v1/autonomy": "_post_autonomy",
        "/v1/gpu/extend": "_post_gpu_extend",
        "/v1/chat/stream": "_post_chat_stream",
        "/v1/workbench/chats/create": "_post_chats_create",
        "/v1/workbench/chats/update": "_post_chats_update",
        "/v1/workbench/chats/move": "_post_chats_move",
        "/v1/workbench/chats/remove": "_post_chats_remove",
        "/v1/workbench/chats/workspace": "_post_chats_workspace",
    }

    def _post_improve_apply(self, path, body) -> None:
        opportunity_id = str(body.get("id") or "")
        store = ImproveStore(config_mod.data_dir(self.server.cfg) / "improve.db")
        row = store.get(opportunity_id)
        card = row.get("card") if row else None
        if not isinstance(card, dict) or not card:
            raise BodyError(404, "no improvement card")
        try:
            improve_apply._verify_card(row)
        except ValueError:
            raise DigestMismatch("card is no longer valid") from None
        supplied = str(body.get("digest") or "")
        if not hmac.compare_digest(str(card.get("digest") or ""), supplied):
            raise DigestMismatch("card digest does not match the displayed card")
        if path == "/v1/improve/apply":
            token = store.issue_approval(opportunity_id)
            result = improve_apply.apply(store, opportunity_id, token)
        elif path == "/v1/improve/undo":
            result = improve_apply.undo(store, opportunity_id)
        else:
            state = "declined" if path.endswith("/decline") else "never"
            result = store.advance(
                opportunity_id,
                state,
                "owner chose not now" if state == "declined" else "owner marked never",
            )
        self._json(200, {"ok": True, "opportunity": result})
        return

    def _post_improve_lessons_forget(self, path, body) -> None:
        raw_id = body.get("id")
        if not isinstance(raw_id, str) or not raw_id:
            raise BodyError(404, "unknown lesson id")
        store = improve_lessons.LessonStore(config_mod.data_dir(self.server.cfg) / "improve-lessons.db")
        if not store.forget(raw_id):
            raise BodyError(404, "unknown lesson id")
        self._json(200, {"ok": True})
        return

    def _post_outbox_edit(self, path, body) -> None:
        draft_id = str(body.get("id") or "")
        if path == "/v1/outbox/edit":
            changes = body.get("changes")
            if not isinstance(changes, dict):
                changes = {
                    key: value
                    for key, value in body.items()
                    if key not in {"id", "digest"}
                }
            draft = self.server.outbox.edit(
                draft_id,
                changes,
                expected_digest=str(body.get("digest") or ""),
            )
        elif path == "/v1/outbox/send":
            draft = self.server.outbox.get(draft_id)
            if draft is None:
                raise ValueError("unknown draft")
            digest = str(body.get("digest") or "")
            if not Outbox.digest_matches(draft, digest):
                raise DigestMismatch(
                    "draft digest does not match the displayed draft"
                )
            transport = outbox_transports(self.server.outbox).get(draft.account)
            if transport is None:
                raise ValueError("no mail transport is configured for this account")
            draft = self.server.outbox.send(draft_id, digest, transport)
        elif path == "/v1/outbox/delete":
            draft = self.server.outbox.delete(draft_id)
        else:
            draft = self.server.outbox.reopen(draft_id)
        self._json(
            200,
            {
                "ok": True,
                "draft": draft.as_dict(),
                "digest": Outbox.digest(draft),
            },
        )
        return

    def _post_connectors_install(self, path, body) -> None:
        self._json(200, api.connector_install(body))
        return

    def _post_connectors_add(self, path, body) -> None:
        self._json(200, api.connector_add(body))
        return

    def _post_connectors_remove(self, path, body) -> None:
        self._json(200, api.connector_remove(body))
        return

    def _post_connectors_enable(self, path, body) -> None:
        on = path.endswith("/enable")
        self._json(200, api.connector_switch(body, on, self.server.workbench.mcp))
        return

    def _post_addons_share(self, path, body) -> None:
        self._json(200, api.addons_share(body))
        return

    def _post_addons_directories_refresh(self, path, body) -> None:
        self._json(200, api.directories_refresh())
        return

    def _post_addons_tools(self, path, body) -> None:
        self._json(200, api.tool_addons_payload())
        return

    def _post_addons_directories_fetch(self, path, body) -> None:
        act = api.directory_fetch if path.endswith("/fetch") else api.directory_install
        try:
            self._json(200, act(body))
        except PartsError as exc:
            self._json(409, {"ok": False, "error": {"code": "addon_refused", "message": str(exc)}})
        return

    def _post_addons_unshare(self, path, body) -> None:
        self._json(200, api.addons_unshare(body))
        return

    def _post_addons_setup_folder(self, path, body) -> None:
        self._json(200, api.addons_setup_folder(body, self.server.workbench))
        return

    def _post_addons_setup_test(self, path, body) -> None:
        self._json(200, api.addons_setup_test(body, self.server.workbench.mcp))
        return

    def _post_autonomy(self, path, body) -> None:
        self._json(200, api.autonomy_action(self.server.cfg, body))
        return

    def _post_gpu_extend(self, path, body) -> None:
        self._json(200, api.gpu_extend(self.server.cfg, body))
        return

    def _post_chat_stream(self, path, body) -> None:
        self._stream_chat(body)
        return

    def _post_chats_create(self, path, body) -> None:
        payload = self.server.workbench.create_chat(body)
        self._json(200, payload)
        return

    def _post_chats_update(self, path, body) -> None:
        payload = self.server.workbench.update_chat(body)
        self._json(200, payload)
        return

    def _post_chats_move(self, path, body) -> None:
        payload = self.server.workbench.move_chat(body)
        self._json(200, payload)
        return

    def _post_chats_remove(self, path, body) -> None:
        payload = self.server.workbench.remove_chat(body)
        self._json(200, payload)
        return

    def _post_chats_workspace(self, path, body) -> None:
        payload = self.server.workbench.chat_workspace(body)
        self._json(200, payload)
        return

    def _handle_mutation(self) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        if not self._authorized():
            # Read a small body first so the client sees the 401, not a broken pipe. The per-connection
            # socket timeout already bounds how long a stalled sender can hold this thread.
            self._drain_body()
            self._json(401, {"ok": False, "error": "unauthorized"})
            return
        if path in READ_ROUTES and path not in WRITE_ROUTES:
            self._drain_body()
            self._json(405, {"ok": False, "error": "this route is read-only"})
            return
        if path not in WRITE_ROUTES and not self._workbench_mutation(path):
            self._drain_body()
            self._json(404, {"ok": False, "error": f"unknown route {path}"})
            return
        if path.startswith("/v1/market/") and self.command != "POST":
            self._drain_body()
            self._json(405, {"ok": False, "error": "this route only accepts POST"})
            return
        if not self.server.allow_post():
            self._drain_body()
            self._json(
                429, {"ok": False, "error": "too many control requests; wait a minute"}
            )
            return
        try:
            body = self._read_json()
            route = self._POST_ROUTES.get(path)
            if route is not None:
                getattr(self, route)(path, body)
                return
            # These two answer and return: the workbench chain below has its own
            # fall-through, which would otherwise overwrite their payload.
            if path.startswith("/v1/market/"):
                action = path.removeprefix("/v1/market/")
                self._json(200, api.market_action(action, body))
                return
            if path == "/v1/workbench/preferences":
                payload = self.server.workbench.save_preferences(body)
            elif path == "/v1/workbench/connectors/secret":
                payload = self.server.workbench.save_connector_secret(
                    body.get("env") if isinstance(body, dict) else "",
                    body.get("value") if isinstance(body, dict) else "",
                )
            elif path == "/v1/workbench/keys/remove":
                payload = self.server.workbench.remove_api_key(body)
            elif path == "/v1/workbench/projects":
                payload = self.server.workbench.add_project(body)
            elif path == "/v1/workbench/projects/add-found":
                payload = self.server.workbench.add_found_project(body)
            elif path == "/v1/workbench/projects/create":
                payload = self.server.workbench.create_project(body)
            elif path == "/v1/workbench/projects/remove":
                payload = self.server.workbench.remove_project(body)
            elif path == "/v1/workbench/projects/attach":
                payload = self.server.workbench.attach_image(
                    body.get("project") if isinstance(body, dict) else "",
                    body.get("name") if isinstance(body, dict) else "",
                    body.get("data_base64") if isinstance(body, dict) else "",
                )
            elif path == "/v1/workbench/projects/attach-file":
                payload = self.server.workbench.attach_file(
                    body.get("project") if isinstance(body, dict) else "",
                    body.get("name") if isinstance(body, dict) else "",
                    body.get("data_base64") if isinstance(body, dict) else "",
                )
            elif path == "/v1/workbench/projects/trust":
                payload = self.server.workbench.trust_project(body)
            elif path == "/v1/workbench/projects/touch":
                payload = self.server.workbench.touch_project(body)
            elif path == "/v1/workbench/projects/pin":
                payload = self.server.workbench.pin_project(body)
            elif path == "/v1/workbench/projects/open-editor":
                payload = self.server.workbench.open_project_editor(body)
            elif path == "/v1/workbench/projects/git-commit-push":
                payload = self.server.workbench.project_git_commit_push(body)
            elif path == "/v1/workbench/projects/scripts/add":
                payload = self.server.workbench.add_project_script(body)
            elif path == "/v1/workbench/projects/scripts/run":
                payload = self.server.workbench.run_project_script(body)
            elif path == "/v1/workbench/jobs/create":
                payload = self.server.workbench.create_job(body)
            elif path == "/v1/workbench/jobs/toggle-gpu":
                payload = self.server.workbench.toggle_job_gpu(body)
            elif path == "/v1/workbench/jobs/run":
                payload = self.server.workbench.run_custom_job(body)
            elif path == "/v1/workbench/jobs/done":
                payload = self.server.workbench.mark_job_done(body)
            elif path == "/v1/workbench/usage/refresh":
                payload = self.server.workbench.usage_refresh(body)
            elif path == "/v1/workbench/system/refresh":
                payload = self.server.workbench.system_refresh()
            elif path == "/v1/workbench/system/fix-plan":
                payload = self.server.workbench.system_fix_plan(body)
            elif path == "/v1/workbench/system/fix":
                payload = self.server.workbench.system_fix(body)
            elif path == "/v1/workbench/sites/save":
                payload = self.server.workbench.save_site_page(body)
            elif path == "/v1/workbench/sites/rename":
                payload = self.server.workbench.rename_site(body)
            elif path == "/v1/workbench/sites/stage/start":
                payload = self.server.workbench.site_stage_start(body)
            elif path == "/v1/workbench/sites/stage/merge":
                payload = self.server.workbench.site_stage_merge(body)
            elif path == "/v1/workbench/sites/stage/discard":
                payload = self.server.workbench.site_stage_discard(body)
            elif path == "/v1/workbench/sites/open":
                payload = self.server.workbench.open_site(body)
            elif path == "/v1/workbench/automations/validate":
                payload = self.server.workbench.validate_automation(body)
            elif path == "/v1/workbench/automations/preview":
                payload = self.server.workbench.preview_automation(body)
            elif path == "/v1/workbench/automations/apply":
                payload = self.server.workbench.apply_automation(body)
            elif path.startswith("/v1/workbench/automations/") and path.endswith(
                "/run"
            ):
                name = path[len("/v1/workbench/automations/") : -len("/run")].strip("/")
                if not name or "/" in name:
                    raise WorkbenchError(404, "not_found", f"unknown route {path}")
                payload = self.server.workbench.run_automation(name)
            elif path == "/v1/workbench/helpers/signin":
                payload = self.server.workbench.signin_helper(body)
            elif path == "/v1/workbench/helpers/check":
                payload = self.server.workbench.check_helper(body)
            elif path == "/v1/workbench/devices/start":
                start_body = body if isinstance(body, dict) else {}
                try:
                    device_port = int(start_body.get("port") or 0)
                except (TypeError, ValueError):
                    device_port = 0
                payload = self.server.workbench.start_devices(
                    str(start_body.get("scope") or ""), device_port
                )
            elif path == "/v1/workbench/devices/stop":
                payload = self.server.workbench.stop_devices()
            elif path == "/v1/workbench/devices/pair":
                payload = self.server.workbench.pair_device(
                    body.get("name") if isinstance(body, dict) else ""
                )
            elif path == "/v1/workbench/devices/forget":
                payload = self.server.workbench.forget_device(
                    body.get("name") if isinstance(body, dict) else ""
                )
            elif path == "/v1/workbench/devices/ping":
                payload = self.server.workbench.ping_device(
                    body.get("name") if isinstance(body, dict) else ""
                )
            elif path == "/v1/workbench/devices/sites":
                payload = self.server.workbench.device_sites(
                    body.get("name") if isinstance(body, dict) else ""
                )
            elif path == "/v1/workbench/devices/stop-site":
                payload = self.server.workbench.stop_device_site(
                    body.get("name") if isinstance(body, dict) else "",
                    body.get("site") if isinstance(body, dict) else "",
                )
            elif path == "/v1/workbench/devices/publish":
                payload = self.server.workbench.publish_device(body)
            elif path == "/v1/workbench/remote/open":
                payload = self.server.workbench.remote_open(body)
            elif path == "/v1/workbench/remote/close":
                payload = self.server.workbench.remote_close()
            elif path == "/v1/workbench/remote/pair/qr":
                payload = self.server.workbench.remote_pair_qr()
            elif path == "/v1/workbench/remote/pair/confirm":
                payload = self.server.workbench.remote_pair_confirm(body)
            elif path == "/v1/workbench/remote/revoke":
                payload = self.server.workbench.remote_revoke(body)
            elif path == "/v1/workbench/remote/revoke-all":
                payload = self.server.workbench.remote_revoke_all()
            elif path == "/v1/workbench/memory/reset":
                payload = self.server.workbench.reset_memory(body)
            elif path == "/v1/workbench/runs":
                payload = self.server.workbench.start_run(body)
            elif path == "/v1/workbench/agents/run":
                payload = self.server.workbench.run_agent(body)
            elif path == "/v1/workbench/mcp/reload":
                payload = self.server.workbench.mcp_reload()
            elif path == "/v1/workbench/plugins/validate":
                payload = self.server.workbench.validate_plugin(body)
            elif path == "/v1/workbench/plugins/install":
                payload = self.server.workbench.install_plugin(body)
            elif path.startswith("/v1/workbench/plugins/") and path.endswith(
                ("/enable", "/disable", "/remove")
            ):
                rest = path[len("/v1/workbench/plugins/") :].strip("/")
                pieces = rest.split("/")
                if len(pieces) != 2 or pieces[1] not in {"enable", "disable", "remove"}:
                    raise WorkbenchError(404, "not_found", f"unknown route {path}")
                if pieces[1] == "enable":
                    payload = self.server.workbench.enable_plugin(pieces[0])
                elif pieces[1] == "disable":
                    payload = self.server.workbench.disable_plugin(pieces[0])
                else:
                    payload = self.server.workbench.remove_plugin(pieces[0])
            elif path == "/v1/workbench/settings/validate":
                payload = self.server.workbench.validate_settings(body)
            elif path == "/v1/workbench/settings/preview":
                payload = self.server.workbench.preview_settings(body)
            elif path == "/v1/workbench/settings/apply":
                payload = self.server.workbench.apply_settings(body)
            elif path == "/v1/workbench/settings/revert":
                payload = self.server.workbench.revert_settings(body)
            elif path == "/v1/workbench/customization/roster/validate":
                payload = self.server.workbench.validate_roster(body)
            elif path == "/v1/workbench/customization/roster/preview":
                payload = self.server.workbench.preview_roster(body)
            elif path == "/v1/workbench/customization/roster/apply":
                payload = self.server.workbench.apply_roster(body)
            elif path == "/v1/workbench/customization/skills/validate":
                payload = self.server.workbench.validate_skill(body)
            elif path == "/v1/workbench/customization/skills/preview":
                payload = self.server.workbench.preview_skill(body)
            elif path == "/v1/workbench/customization/skills/apply":
                payload = self.server.workbench.apply_skill(body)
            elif path == "/v1/workbench/customization/revert":
                payload = self.server.workbench.revert_customization(body)
            elif path == "/v1/workbench/team/preview":
                payload = self.server.workbench.team_preview(body)
            elif path == "/v1/workbench/team/apply":
                payload = self.server.workbench.team_apply(body)
            elif path.startswith("/v1/workbench/mcp/") and path.endswith("/call"):
                rest = path[len("/v1/workbench/mcp/") : -len("/call")].strip("/")
                if not rest or "/" in rest:
                    raise WorkbenchError(404, "not_found", f"unknown route {path}")
                arguments = body.get("arguments") if isinstance(body, dict) else None
                payload = self.server.workbench.mcp_call(
                    rest,
                    str(body.get("tool") or "") if isinstance(body, dict) else "",
                    arguments,
                )
            elif path.startswith("/v1/workbench/conversations/"):
                rest = path[len("/v1/workbench/conversations/") :].strip("/")
                pieces = rest.split("/")
                if len(pieces) == 2 and pieces[1] == "rename":
                    payload = self.server.workbench.rename_conversation(
                        pieces[0], body.get("title", "")
                    )
                elif len(pieces) == 2 and pieces[1] == "trash":
                    payload = self.server.workbench.trash_conversation(
                        pieces[0], body.get("confirm", "")
                    )
                else:
                    raise WorkbenchError(404, "not_found", f"unknown route {path}")
            elif path.startswith("/v1/workbench/runs/"):
                rest = path[len("/v1/workbench/runs/") :].strip("/")
                pieces = rest.split("/")
                if len(pieces) == 2 and pieces[1] == "cancel":
                    payload = self.server.workbench.cancel(pieces[0])
                elif len(pieces) == 2 and pieces[1] == "rollback":
                    payload = self.server.workbench.rollback(pieces[0], force=body.get("force") is True)
                elif len(pieces) == 3 and pieces[1:] == ["copy", "bring"]:
                    digest = body.get("digest")
                    payload = self.server.workbench.copy_bring(
                        pieces[0], digest if isinstance(digest, str) else ""
                    )
                elif len(pieces) == 3 and pieces[1:] == ["copy", "drop"]:
                    payload = self.server.workbench.copy_drop(pieces[0])
                elif len(pieces) == 2 and pieces[1] == "steer":
                    payload = self.server.workbench.steer(pieces[0], body.get("text"))
                elif len(pieces) == 3 and pieces[1] == "approvals":
                    if "answer" in body:
                        payload = self.server.workbench.answer(
                            pieces[0], pieces[2], body.get("answer")
                        )
                    else:
                        payload = self.server.workbench.approve(
                            pieces[0],
                            pieces[2],
                            body.get("approved"),
                            grant_run=bool(body.get("grant_run") is True) if isinstance(body, dict) else False,
                        )
                else:
                    raise WorkbenchError(404, "not_found", f"unknown route {path}")
            elif path in ("/v1/voice/transcribe", "/v1/voice/speak"):
                from .. import voice, voice_google

                try:
                    if path == "/v1/voice/transcribe":
                        payload = voice.transcribe(body.get("audio_base64"))
                    elif body.get("engine") == "google":
                        key = voice_google.api_key(self.server.cfg)
                        voice_google.check(
                            self.server.cfg, self.server.workbench.store, body.get("run_id"), body.get("text"), key=key
                        )
                        payload = voice_google.speak(body.get("text"), body.get("persona"), key=key)
                    else:
                        payload = voice.speak(body.get("text"))
                except voice.VoiceError as exc:
                    missing = "not installed" in str(exc) or "sandbox" in str(exc)
                    raise WorkbenchError(503 if missing else 400, "voice", str(exc)) from exc
            elif path == "/v1/chat":
                payload = self.server.chat.handle(body)
            elif path == "/v1/chat/approve":
                payload = self.server.chat.approve(body)
            elif path == "/v1/actions/preview":
                payload = self.server.actions.preview(body)
            else:
                payload = self.server.actions.execute(body)
        except BodyError as exc:
            self._json(exc.status, {"ok": False, "error": str(exc)})
            return
        except WorkbenchError as exc:
            self._json(
                exc.status,
                {"ok": False, "error": {"code": exc.code, "message": exc.message}},
            )
            return
        except DigestMismatch as exc:
            self._json(409, {"ok": False, "error": str(exc)})
            return
        except (chat_mod.ChatError, actions_mod.ActionError) as exc:
            self._json(exc.status, {"ok": False, "error": str(exc)})
            return
        except budget_mod.BudgetError as exc:
            self._json(
                409,
                {
                    "ok": False,
                    "error": {"code": "budget_unreadable", "message": str(exc)},
                },
            )
            return
        except EverywhereError as exc:
            self._json(
                _everywhere_status(exc),
                {"ok": False, "error": {"code": "sharing", "message": str(exc)}},
            )
            return
        except FolderError as exc:
            self._json(
                400, {"ok": False, "error": {"code": "folder", "message": str(exc)}}
            )
            return
        except ValueError as exc:
            # A bad autonomy action or facet is the request's fault, not a crash.
            self._json(
                400, {"ok": False, "error": {"code": "invalid_request", "message": str(exc)}}
            )
            return
        except Exception as exc:  # noqa: BLE001 - one bad request must not end the service
            LOGGER.warning("control POST failed: %s", exc)
            self._json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
            return
        self._json(200, payload)

    @staticmethod
    def _workbench_mutation(path: str) -> bool:
        if path.startswith("/v1/workbench/runs/"):
            return path.endswith(("/cancel", "/rollback", "/steer", "/copy/bring", "/copy/drop")) or "/approvals/" in path
        if path.startswith("/v1/workbench/conversations/"):
            return path.endswith(("/rename", "/trash"))
        if path.startswith("/v1/workbench/automations/"):
            return path.endswith("/run")
        if path.startswith("/v1/workbench/mcp/"):
            return path.endswith("/call")
        if path.startswith("/v1/workbench/plugins/"):
            return path.endswith(("/enable", "/disable", "/remove"))
        if path.startswith("/v1/workbench/settings/"):
            return path.endswith(("/validate", "/preview", "/apply", "/revert"))
        if path.startswith("/v1/workbench/customization/"):
            return path in {
                "/v1/workbench/customization/roster/validate",
                "/v1/workbench/customization/roster/preview",
                "/v1/workbench/customization/roster/apply",
                "/v1/workbench/customization/skills/validate",
                "/v1/workbench/customization/skills/preview",
                "/v1/workbench/customization/skills/apply",
                "/v1/workbench/customization/revert",
            }
        return path in {
            "/v1/workbench/agents/run",
            "/v1/workbench/mcp/reload",
            "/v1/workbench/plugins/validate",
            "/v1/workbench/plugins/install",
            "/v1/workbench/team/preview",
            "/v1/workbench/team/apply",
        }

    def _workbench_events(self, query: dict[str, list[str]]) -> None:
        run_id = (query.get("run_id") or [""])[0].strip()
        if not run_id:
            self._json(
                400,
                {
                    "ok": False,
                    "error": {
                        "code": "missing_run_id",
                        "message": "run_id is required",
                    },
                },
            )
            return
        raw_after = (query.get("after") or [""])[0].strip() or self.headers.get(
            "Last-Event-ID", ""
        ).strip()
        try:
            after = int(raw_after or 0)
        except ValueError:
            self._json(
                400,
                {
                    "ok": False,
                    "error": {
                        "code": "invalid_after",
                        "message": "after must be an integer",
                    },
                },
            )
            return
        try:
            stream = self.server.workbench.stream_events(
                run_id, after, heartbeat_s=RUN_STREAM_HEARTBEAT_S
            )
        except WorkbenchError as exc:
            self._json(
                exc.status,
                {"ok": False, "error": {"code": exc.code, "message": exc.message}},
            )
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            self.wfile.write(b"retry: 1000\n\n")
            self.wfile.flush()
            for event in stream:
                if event.get("kind") == "stream.keepalive":
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    continue
                body = json.dumps(event, default=str, separators=(",", ":")).encode(
                    "utf-8"
                )
                self.wfile.write(
                    f"id: {event.get('id')}\nevent: {event.get('kind')}\ndata: ".encode()
                    + body
                    + b"\n\n"
                )
                self.wfile.flush()
                if event.get("kind") in ("run.done", "run.failed", "run.cancelled"):
                    break
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True
        except Exception as exc:  # noqa: BLE001 - a stream must end with a visible reason
            LOGGER.warning("workbench event stream failed: %s", exc)
        finally:
            close = getattr(stream, "close", None)
            if close is not None:
                close()

    def _workbench_call(self, call: Callable[[], dict[str, Any]]) -> None:
        try:
            payload = call()
        except WorkbenchError as exc:
            self._json(
                exc.status,
                {"ok": False, "error": {"code": exc.code, "message": exc.message}},
            )
        except Exception as exc:  # noqa: BLE001 - the HTTP response must stay JSON
            LOGGER.warning("workbench route failed: %s", exc)
            self._json(
                500,
                {
                    "ok": False,
                    "error": {
                        "code": "internal",
                        "message": f"{type(exc).__name__}: {exc}",
                    },
                },
            )
        else:
            self._json(200, payload)

    def _drain_body(self, limit: int = 65_536) -> None:
        """Read and discard a request body before answering without using it.

        Answering early and leaving the body unread breaks the client (a broken pipe instead of the
        status) and, on a kept-alive connection, turns the leftover bytes into the next request. A body
        too large to drain closes the connection instead of being read.
        """
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.close_connection = True
            return
        if length <= 0:
            return
        if length > limit:
            self.close_connection = True
            return
        with contextlib.suppress(OSError):
            self.rfile.read(length)

    def _read_json(self) -> dict[str, Any]:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            raise BodyError(411, "Content-Length is required")
        try:
            length = int(raw_length)
        except EverywhereError as exc:
            self._json(
                _everywhere_status(exc),
                {"ok": False, "error": {"code": "sharing", "message": str(exc)}},
            )
            return
        except ValueError as exc:
            raise BodyError(400, "invalid Content-Length") from exc
        if length < 0:
            raise BodyError(400, "invalid Content-Length")
        control = self.server.cfg.get("control")
        if not isinstance(control, dict):
            control = {}
        try:
            limit = max(1024, int(control.get("max_body_bytes", 1_048_576)))
        except (TypeError, ValueError):
            limit = 1_048_576
        limit = body_limit(self.path, limit)
        if length > limit:
            raise BodyError(413, f"request body is larger than {limit} bytes")
        body = self.rfile.read(length)
        try:
            payload = json.loads(body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BodyError(400, "send a JSON object") from exc
        if not isinstance(payload, dict):
            raise BodyError(400, "send a JSON object")
        return payload

    def _authorized(self) -> bool:
        expected = f"Bearer {self.server.token}"
        supplied = self.headers.get("Authorization", "")
        # Bytes, not text: compare_digest raises on a non-ASCII str, which dropped the connection.
        return hmac.compare_digest(supplied.encode("utf-8", "replace"), expected.encode("utf-8", "replace"))

    def _stream_chat(self, body: dict[str, Any]) -> None:
        """Run one chat turn as newline-delimited JSON events.

        Validation happens before the headers so yolo and malformed messages are
        ordinary 400/413 answers, not a successful stream that happens to carry
        an error. Once the headers are out, every completion path emits a final
        event so the browser never has to guess why the stream ended.
        """
        try:
            prepared = self.server.chat.prepare(body)
        except chat_mod.ChatError as exc:
            self._json(exc.status, {"ok": False, "error": str(exc)})
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-transform")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        def emit(event: dict[str, Any]) -> None:
            try:
                self.wfile.write(
                    json.dumps(event, default=str, separators=(",", ":")).encode(
                        "utf-8"
                    )
                    + b"\n"
                )
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                self.close_connection = True

        try:
            payload = self.server.chat.stream(prepared, emit)
            if payload is not None:
                emit({"type": "final", **payload})
        except chat_mod.ChatError as exc:
            emit(
                {"type": "final", "ok": False, "error": str(exc), "status": exc.status}
            )
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True
        except Exception as exc:  # noqa: BLE001 - the stream must end with a reason
            LOGGER.warning("control chat stream failed: %s", exc)
            emit(
                {"type": "final", "ok": False, "error": f"{type(exc).__name__}: {exc}"}
            )

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _events(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        last_id = 0
        raw_last = self.headers.get("Last-Event-ID", "")
        if raw_last.isdigit():
            last_id = int(raw_last)
        self.server.subscribe()
        try:
            self.wfile.write(b"retry: 3000\n\n")
            self.wfile.flush()
            # The publisher is idle while nobody is listening, so the first
            # event cannot be assumed to exist yet. Build it for this client.
            if not self.server.events_since(last_id):
                try:
                    self.server.publish_snapshot()
                except Exception as exc:  # noqa: BLE001 - keep the stream open
                    LOGGER.warning("initial snapshot publish failed: %s", exc)
            for event_id, body in self.server.events_since(last_id):
                self.wfile.write(
                    f"id: {event_id}\nevent: snapshot\ndata: {body}\n\n".encode()
                )
                last_id = max(last_id, event_id)
            self.wfile.flush()
            while not self.server.stop_event.is_set():
                events = self.server.wait_for_events(last_id, timeout=15.0)
                if self.server.stop_event.is_set():
                    break
                if not events:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    continue
                for event_id, body in events:
                    self.wfile.write(
                        f"id: {event_id}\nevent: snapshot\ndata: {body}\n\n".encode()
                    )
                    last_id = max(last_id, event_id)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.server.unsubscribe()


def make_server(
    cfg: dict[str, Any],
    *,
    socket_path: str | os.PathLike[str] | None = None,
    token_path: str | os.PathLike[str] | None = None,
    snapshot_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    interval: float = 3.0,
    start_publisher: bool = False,
    workbench: WorkbenchService | None = None,
) -> ControlServer:
    socket_file = (
        Path(socket_path).expanduser() if socket_path else paths.control_socket_path()
    )
    token_file = (
        Path(token_path).expanduser() if token_path else paths.control_token_path()
    )
    token = ensure_token(token_file)
    # The composite view reports the socket the service is actually using,
    # including an explicit --socket argument, not only the default path.
    effective_cfg = {
        **cfg,
        "_control_socket": str(socket_file),
        "_control_token": str(token_file),
    }
    return ControlServer(
        str(socket_file),
        ControlHandler,
        cfg=effective_cfg,
        token=token,
        snapshot_fn=snapshot_fn,
        interval=interval,
        start_publisher=start_publisher,
        workbench=workbench,
    )


def run(
    cfg: dict[str, Any],
    *,
    socket_path: str | os.PathLike[str] | None = None,
    token_path: str | os.PathLike[str] | None = None,
) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    socket_file = (
        Path(socket_path).expanduser() if socket_path else paths.control_socket_path()
    )
    token_file = (
        Path(token_path).expanduser() if token_path else paths.control_token_path()
    )
    control_cfg = cfg.get("control") if isinstance(cfg.get("control"), dict) else {}
    try:
        interval = float(control_cfg.get("snapshot_interval_s", 3.0))
    except (TypeError, ValueError):
        interval = 3.0
    server = make_server(
        cfg,
        socket_path=socket_file,
        token_path=token_file,
        interval=interval,
        start_publisher=True,
    )
    stop = threading.Event()

    def handle_signal(_signum: int, _frame: Any) -> None:
        stop.set()
        server.stop_event.set()
        server.wake()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)
    LOGGER.info("control listening on %s", socket_file)
    try:
        while not stop.is_set():
            server.handle_request()
    finally:
        server.server_close()
    return 0
