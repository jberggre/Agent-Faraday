"""The local workbench contract above the store, conversations and runtime."""

from __future__ import annotations

import contextlib
import base64
import binascii
import json
import os
import shutil
import stat
import subprocess
import threading
import time
import unicodedata
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import plugin_data
from .. import agents as agents_mod
from .. import budget as budget_mod
from .. import connectors as connectors_mod
from .. import init_wizard
from .. import offload
from .. import quota_pools
from .. import usage_widget as usage_widget_mod
from . import site_labels as site_labels_mod
from . import site_live as site_live_mod
from . import site_stage as site_stage_mod
from .. import runner as agent_runner_mod
from . import discover as discover_mod
from . import gitsafe
from . import context_items as context_items_mod
from . import keys
from . import modelcheck as modelcheck_mod
from . import preview as preview_mod
from . import site_hub as site_hub_mod
from . import trust as trust_mod
from .automations import AutomationService
from .conversations import ConversationError, ConversationIndex
from .customization import CustomizationService
from .errors import WorkbenchError
from .events import EventBus
from .mcp import McpError, McpManager
from .plugins import PluginRegistry
from .preferences import PreferencesService
from .runtime import AgentRuntime, RunRequest
from .settings import SettingsService
from .store import StoreError, WorkbenchStore
from .workspaces import (
    ProjectsHomeError,
    WorkspaceError,
    WorkspaceService,
    configured_projects_home,
    configured_roots,
)

WORKBENCH_VERSION = "0.2"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _monotonic() -> float:
    """Monotonic clock for TTL checks on measured model status."""
    return time.monotonic()


MEASURED_TTL_S = 30.0

# Shared lock for secrets read-modify-write (save_connector_secret + remove_api_key).
_secrets_lock = threading.Lock()


class WorkbenchService:
    def __init__(
        self,
        cfg: dict[str, Any],
        *,
        store: WorkbenchStore | None = None,
        conversations: ConversationIndex | None = None,
        runtime: AgentRuntime | None = None,
        automations: AutomationService | None = None,
        workspaces: WorkspaceService | None = None,
        mcp: McpManager | None = None,
        plugins: PluginRegistry | None = None,
        settings: SettingsService | None = None,
        customization: CustomizationService | None = None,
        agent_runner: Callable[..., dict[str, Any]] | None = None,
        home: str | os.PathLike[str] | None = None,
    ) -> None:
        self.cfg = cfg
        self._measured: tuple[float, bool, str, int] | None = None
        self._measured_lock = threading.Lock()
        self.home = (
            Path(home).expanduser().resolve() if home is not None else Path.home().resolve()
        )
        self.store = store or WorkbenchStore()
        self.store.migrate()
        self.conversations_index = conversations or ConversationIndex(self.store)
        # Index canonical sessions once at startup; new runs index only their
        # own session so starting a run never blocks on a full rescan.
        self.conversations_index.rebuild()
        self.preferences_service = PreferencesService(self.store)
        self.events = EventBus(self.store)
        self.workspace_service = workspaces
        if self.workspace_service is None:
            try:
                configured = configured_roots(cfg)
                projects_home = configured_projects_home(cfg)
            except ProjectsHomeError as exc:
                raise WorkbenchError(400, "invalid_projects_home", str(exc)) from exc
            except WorkspaceError as exc:
                raise WorkbenchError(400, "invalid_workspace_roots", str(exc)) from exc
            if configured is not None or projects_home is not None:
                self.workspace_service = WorkspaceService(cfg, home=self.home)
        if self.workspace_service is not None:
            self.home = self.workspace_service.home
        self.mcp = mcp or McpManager()
        self.agent_runner = agent_runner or agent_runner_mod.run_agent
        self.runtime = runtime or AgentRuntime(
            cfg, store=self.store, bus=self.events, mcp=self.mcp
        )
        self.automation_service = automations or AutomationService(cfg=self.cfg)
        self.plugin_registry = plugins or PluginRegistry(self.store)
        self.settings_service = settings or SettingsService(store=self.store)
        self.customization_service = customization or CustomizationService(
            store=self.store
        )
        # D4 standing grants and outward approval queue (scoped to data_dir or store dir, never real home in tests)
        from ..safety.approvals import OutwardApprovalQueue, StandingGrantStore

        approval_dir = Path((self.cfg.get("paths") or {}).get("data_dir") or self.store.path.parent)
        self.standing_grants = StandingGrantStore(approval_dir / "standing_grants.json")
        self.outward_approvals = OutwardApprovalQueue(approval_dir / "outward_approvals.json")

    def bootstrap(self) -> dict[str, Any]:
        connection = self.store.connection()
        count = int(
            connection.execute("SELECT COUNT(*) FROM conversation_index").fetchone()[0]
        )
        approvals = int(
            connection.execute(
                "SELECT COUNT(*) FROM approvals WHERE status = 'pending'"
            ).fetchone()[0]
        )
        if self.workspace_service is not None:
            workspaces = self.workspace_service.list()["rows"]
        else:
            workspaces = [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM workspaces ORDER BY created_at"
                ).fetchall()
            ]
        runs = int(connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0])
        recent_runs = [
            dict(row)
            for row in connection.execute(
                "SELECT id, session_id, workspace, agent, mode, perms, status, reason, prompt, created_at, updated_at "
                "FROM runs ORDER BY created_at DESC LIMIT 5"
            ).fetchall()
        ]
        return {
            "ok": True,
            "at": _now(),
            "version": WORKBENCH_VERSION,
            "features": {
                "chat": True,
                "runs": True,
                "automations": True,
                "workspaces": True,
                "agents": True,
                "mcp": True,
                "plugins": True,
                "settings": True,
                "customization": True,
            },
            "counts": {
                "conversations": count,
                "open_approvals": approvals,
                "workspaces": len(workspaces),
                "runs": runs,
            },
            "workspaces": workspaces, "recent_runs": recent_runs, "plugin_tabs": plugin_data.web_tabs(),
        }

    def runs(self, workspace: str = "", limit: int = 10) -> dict[str, Any]:
        rows = self.store.list_runs(workspace=workspace, limit=limit)
        for row in rows:
            row["prompt"] = str(row.get("prompt") or "")[:500]
        return {"ok": True, "at": _now(), "runs": rows}

    def setup(self) -> dict[str, Any]:
        preferences = self.preferences().get("preferences", {})
        experience_level = preferences.get("experience_level", "know_a_little")
        connection = self.store.connection()
        has_projects = (
            connection.execute("SELECT 1 FROM projects LIMIT 1").fetchone() is not None
        )
        has_runs = (
            connection.execute("SELECT 1 FROM runs LIMIT 1").fetchone() is not None
        )
        configured = {
            name: provider
            for name, provider in offload.providers(self.cfg).items()
            if not getattr(provider, "blocked_reason", "")
        }
        health = offload.provider_health(self.cfg)
        installed = {
            name: shutil.which(provider.binary) is not None
            for name, provider in configured.items()
        }
        # Installed is not signed in: only a helper with a successful run on record counts.
        has_helper = any(
            installed[name]
            and not (health.get(name) or {}).get("needs_login")
            and (health.get(name) or {}).get("last_ok")
            for name in configured
        )
        unchecked = [
            name
            for name in configured
            if installed[name]
            and not (health.get(name) or {}).get("needs_login")
            and not (health.get(name) or {}).get("last_ok")
        ]
        installable = [
            provider.name for provider in configured.values() if provider.install
        ]
        model_ready, model_hint, local_models = self._measured_parts()
        steps = [
            {"id": "model", "label": "Choose a model", "done": model_ready, "hint": model_hint},
            {
                "id": "project",
                "label": "A project is added" if has_projects else "Add a project",
                "done": has_projects,
                "hint": ""
                if has_projects
                else "Create a project to give Faraday a place to work.",
            },
            {
                "id": "helper",
                "label": "Connect an AI helper",
                "done": has_helper,
                "hint": ""
                if has_helper
                else f"{', '.join(unchecked)} {'is' if len(unchecked) == 1 else 'are'} installed, not checked yet"
                if unchecked
                else f"Install one of: {', '.join(installable)}",
            },
            {
                "id": "build",
                "label": "Ask for your first build",
                "done": has_projects and has_runs,
                "hint": ""
                if (has_projects and has_runs)
                else "Add a project first, then tell Faraday what to build."
                if not has_projects
                else "Open a project and tell Faraday what to build.",
            },
        ]
        needs = [
            {
                "id": f"signin:{provider.name}",
                "kind": "signin",
                "label": (
                    f"{provider.name.replace('-', ' ').title()} needs you to sign in"
                ),
                "how": provider.login_hint
                or f"Open a terminal, run {provider.binary} once and follow the sign-in steps.",
            }
            for name, provider in configured.items()
            if installed[name] and (health.get(name) or {}).get("needs_login")
        ]
        gpu_day = budget_mod.local_day(self.cfg)
        gpu_state = budget_mod.load_state(self.cfg)
        gpu_remaining = max(
            0.0,
            budget_mod.daily_cap(self.cfg) - budget_mod.spent_minutes(gpu_state, gpu_day),
        )
        if gpu_remaining < 10:
            needs.append(
                {
                    "id": "budget",
                    "kind": "budget",
                    "label": "Computer time is nearly used up",
                    "how": "Add more time from the Dashboard.",
                }
            )
        return {
            "ok": True,
            "steps": steps,
            "needs": needs,
            "experience_level": experience_level,
            # What Faraday measured, so Connections never shows a guessed status.
            "helpers": offload.helper_states(self.cfg),
            "local_models": local_models,
        }

    def _measured_parts(self) -> tuple[bool, str, int]:
        """Return cached (ready, hint, count) or probe fresh model status."""
        # A service built without __init__ (tests, subclasses) still gets its cache.
        if not hasattr(self, "_measured_lock"):
            self._measured_lock = threading.Lock()
            self._measured = None
        with self._measured_lock:
            now = _monotonic()
            if self._measured is not None and now - self._measured[0] < MEASURED_TTL_S:
                return (self._measured[1], self._measured[2], self._measured[3])
            probe = modelcheck_mod.SharedProbe()
            ready, hint = modelcheck_mod.status(self.cfg, probe)
            from . import catalogue as catalogue_mod

            count = len(catalogue_mod.local_tags(self.cfg, installed=probe))
            self._measured = (now, ready, hint, count)
            return (ready, hint, count)

    def preview(self, project: str) -> dict[str, Any]:
        """The project's static page with its local files inlined; the project must be an approved folder."""
        if self.workspace_service is None:
            raise WorkbenchError(409, "no_workspaces", "no project folders are configured")
        try:
            path = self.workspace_service.resolve(project)
        except WorkspaceError as exc:
            raise WorkbenchError(400, "bad_project", str(exc)) from exc
        return preview_mod.build(path)

    def sites_overview(
        self,
        *,
        snapshot: dict[str, Any] | None = None,
        probe_http: bool = True,
        include_logs: bool = True,
    ) -> dict[str, Any]:
        """Aggregate Websites & Apps cards with GitHub links, serves, orders, activity, and network."""
        snap = snapshot
        if snap is None:
            with contextlib.suppress(Exception):
                from ..control.view import snapshot as control_snapshot

                snap = control_snapshot(self.cfg)
        discover_fn = self.discover_projects if self.workspace_service is not None else None
        sites = site_hub_mod.collect_sites(
            self.cfg,
            self.store,
            home=self.home,
            discover_fn=discover_fn,
            snapshot=snap,
            probe_http=probe_http,
        )
        telemetry = site_hub_mod.collect_telemetry(
            self.cfg, snapshot=snap, include_logs=include_logs
        )
        labels = site_labels_mod.load()
        for card in sites:
            card["folder"] = Path(str(card.get("path") or "")).name
            label = labels.get(str(card.get("path")))
            if label:
                card["name"] = label
                card["label"] = label
        return {"ok": True, "at": _now(), "sites": sites, "telemetry": telemetry}

    def site_page(self, project: str, staging: bool = False) -> dict[str, Any]:
        """Return editable HTML/CSS source and built preview for a site or web project."""
        discover_fn = self.discover_projects if self.workspace_service is not None else None
        override = self._staging_root(project) if staging else None
        page = site_hub_mod.read_site_page(
            self.cfg,
            self.store,
            self.workspace_service,
            self.home,
            project,
            discover_fn=discover_fn,
            root_override=override,
        )
        page["staging"] = bool(override)
        return page

    def _site_root(self, project: str) -> Path:
        discover_fn = self.discover_projects if self.workspace_service is not None else None
        return site_hub_mod.resolve_site_root(
            self.cfg, self.store, self.workspace_service, self.home, project, discover_fn
        )

    def _staging_root(self, project: str) -> Path:
        """The site's staging folder, which must already exist."""
        try:
            info = site_stage_mod.status(self._site_root(project))
        except site_stage_mod.StageError as exc:
            raise WorkbenchError(409, "staging_unavailable", str(exc)) from exc
        if info is None:
            raise WorkbenchError(409, "no_staging", "Start a staging branch first; edits are not saved to the live site.")
        return Path(info["path"])

    def rename_site(self, body: dict[str, Any]) -> dict[str, Any]:
        """Give a site or app a display name. The folder keeps its name; an empty name puts the folder's back."""
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        root = self._site_root(str(body.get("project") or ""))
        label = site_labels_mod.clean(body.get("name"))
        site_labels_mod.save(str(root), label)
        folder = root.name
        return {"ok": True, "project": str(root), "name": label or folder, "label": label, "folder": folder}

    def site_live(self, project: str) -> dict[str, Any]:
        """A self-contained copy of the page a local site is serving, for the sandboxed preview frame."""
        root = self._site_root(project)
        card = next(
            (c for c in self.sites_overview(probe_http=False, include_logs=False)["sites"] if c.get("path") == str(root)),
            {},
        )
        serve = card.get("serve") or {}
        hint = str((card.get("dev_server") or {}).get("command") or "")
        return site_live_mod.build(str(serve.get("local_url") or ""), name=str(card.get("name") or root.name), start_hint=hint)

    def site_stage_start(self, body: dict[str, Any]) -> dict[str, Any]:
        try:
            info = site_stage_mod.start(self._site_root(str((body or {}).get("project") or "")))
        except site_stage_mod.StageError as exc:
            raise WorkbenchError(409, "staging_unavailable", str(exc)) from exc
        return {"ok": True, **info}

    def site_stage_status(self, project: str) -> dict[str, Any]:
        root = self._site_root(project)
        try:
            info = site_stage_mod.status(root)
            return {"ok": True, "active": info is not None, **(info or {})}
        except site_stage_mod.StageError as exc:
            raise WorkbenchError(409, "staging_unavailable", str(exc)) from exc

    def site_stage_diff(self, project: str) -> dict[str, Any]:
        root = self._site_root(project)
        try:
            site_stage_mod.commit(root, "Studio edit")
            return {"ok": True, **site_stage_mod.diff(root)}
        except site_stage_mod.StageError as exc:
            raise WorkbenchError(409, "staging_unavailable", str(exc)) from exc

    def site_stage_merge(self, body: dict[str, Any]) -> dict[str, Any]:
        root = self._site_root(str((body or {}).get("project") or ""))
        try:
            return site_stage_mod.merge(root, str((body or {}).get("digest") or ""), confirmed=(body or {}).get("confirm") is True)
        except site_stage_mod.StageError as exc:
            raise WorkbenchError(409, "staging_unavailable", str(exc)) from exc

    def site_stage_discard(self, body: dict[str, Any]) -> dict[str, Any]:
        root = self._site_root(str((body or {}).get("project") or ""))
        try:
            site_stage_mod.discard(root)
        except site_stage_mod.StageError as exc:
            raise WorkbenchError(409, "staging_unavailable", str(exc)) from exc
        return {"ok": True}

    def save_site_page(self, body: dict[str, Any]) -> dict[str, Any]:
        """Persist visual or code edits to an editable HTML/CSS file inside a known site.

        With `staging: true` the edit goes to the site's staging branch, never to the live folder.
        """
        discover_fn = self.discover_projects if self.workspace_service is not None else None
        staging = isinstance(body, dict) and body.get("staging") is True
        override = self._staging_root(str(body.get("project") or "")) if staging else None
        saved = site_hub_mod.save_site_page(
            self.cfg,
            self.store,
            self.workspace_service,
            self.home,
            body,
            discover_fn=discover_fn,
            root_override=override,
        )
        if staging:
            root = self._site_root(str(body.get("project") or ""))
            try:
                site_stage_mod.commit(root, "Studio edit")
            except site_stage_mod.StageError as exc:
                raise WorkbenchError(409, "staging_unavailable", str(exc)) from exc
            saved["branch"] = site_stage_mod.STAGING_BRANCH
        return saved

    def open_site(self, body: dict[str, Any]) -> dict[str, Any]:
        """Register a site folder cleanly into workbench projects so prompts can target it."""
        discover_fn = self.discover_projects if self.workspace_service is not None else None
        opened = site_hub_mod.open_site_project(
            self.cfg,
            self.store,
            self.workspace_service,
            self.home,
            body,
            discover_fn=discover_fn,
        )
        return {**opened, **self.projects()}

    def quotas(self) -> dict[str, Any]:
        """What is left to spend: local GPU minutes, the helper pools, and hosted spend this month."""
        day = budget_mod.local_day(self.cfg)
        state = budget_mod.load_state(self.cfg)
        cap = budget_mod.daily_cap(self.cfg)
        spent = budget_mod.spent_minutes(state, day)
        try:
            pools = quota_pools.pool_status(self.cfg)
        except Exception as exc:  # noqa: BLE001 - a broken pool file must not hide the rest
            pools = []
            pool_error = f"{type(exc).__name__}: {exc}"
        else:
            pool_error = ""
        from .spend import SpendLedger

        try:
            spend = SpendLedger(self.cfg, self.store.path if hasattr(self.store, "path") else None).status()
        except Exception as exc:  # noqa: BLE001
            spend = {"error": f"{type(exc).__name__}: {exc}"}
        return {
            "ok": True,
            "at": _now(),
            "gpu": {
                "day": day,
                "spent_minutes": round(spent, 1),
                "cap_minutes": round(cap, 1),
                "remaining_minutes": round(max(0.0, cap - spent), 1),
            },
            "pools": pools,
            "pools_error": pool_error,
            "spend": spend,
            "allowance": usage_widget_mod.read(self.cfg),
        }

    def conversations(self, query: str = "", limit: int = 30) -> dict[str, Any]:
        rows = self.conversations_index.search(query, limit)
        return {
            "ok": True,
            "at": _now(),
            "query": query,
            "count": len(rows),
            "rows": rows,
        }

    def conversation(self, session_id: str) -> dict[str, Any]:
        result = self.conversations_index.get(session_id)
        if not result.get("available"):
            raise WorkbenchError(
                404,
                "not_found",
                str(result.get("detail") or "conversation is not available"),
            )
        return {"ok": True, "conversation": result}

    def rename_conversation(self, session_id: str, title: str) -> dict[str, Any]:
        try:
            row = self.conversations_index.rename(session_id, title)
        except ConversationError as exc:
            raise WorkbenchError(400, "invalid_conversation", str(exc)) from exc
        return {"ok": True, "conversation": row}

    def export_conversation(
        self, session_id: str, fmt: str = "markdown"
    ) -> dict[str, Any]:
        try:
            return self.conversations_index.export(session_id, fmt)
        except ConversationError as exc:
            raise WorkbenchError(400, "invalid_conversation", str(exc)) from exc

    def trash_conversation(self, session_id: str, confirm: str = "") -> dict[str, Any]:
        try:
            return self.conversations_index.trash(session_id, confirm=confirm)
        except ConversationError as exc:
            raise WorkbenchError(400, "invalid_conversation", str(exc)) from exc

    def preferences(self) -> dict[str, Any]:
        try:
            preferences = self.preferences_service.read()
        except StoreError as exc:
            raise WorkbenchError(500, "preferences_unavailable", str(exc)) from exc
        return {"ok": True, "preferences": preferences}

    def save_preferences(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        try:
            if body.get("reset") is True:
                saved = self.preferences_service.reset()
            else:
                saved = self.preferences_service.save(body)
        except StoreError as exc:
            raise WorkbenchError(400, "invalid_preferences", str(exc)) from exc
        return {"ok": True, "preferences": saved}

    def start_run(self, body: dict[str, Any]) -> dict[str, Any]:
        if (
            isinstance(body, dict)
            and self.workspace_service is not None
            and body.get("workspace")
        ):
            try:
                body = {
                    **body,
                    "workspace": str(
                        self.workspace_service.resolve(str(body["workspace"]))
                    ),
                }
            except WorkspaceError as exc:
                raise WorkbenchError(403, "workspace_not_allowed", str(exc)) from exc
        result = self.runtime.start(RunRequest.from_body(body), own_tree=True)
        # A new run creates a canonical session; refresh the read-only index so
        # the Home/chat lists see it immediately without a service restart.
        with contextlib.suppress(Exception):
            self.conversations_index.index(str(result.get("session_id") or ""))
        return result

    def run(self, run_id: str) -> dict[str, Any]:
        return self.runtime.inspect(run_id)

    def run_events(self, run_id: str, after: int = 0) -> dict[str, Any]:
        return self.runtime.events(run_id, after)

    def stream_events(
        self, run_id: str, after_id: int = 0, *, heartbeat_s: float | None = None
    ):
        if heartbeat_s is None:
            return self.runtime.stream_events(run_id, after_id)
        return self.runtime.stream_events(run_id, after_id, heartbeat_s=heartbeat_s)

    def cancel(self, run_id: str) -> dict[str, Any]:
        return self.runtime.cancel(run_id)

    def rollback_preview(self, run_id: str) -> dict[str, Any]:
        return self.runtime.rollback_preview(run_id)

    def rollback(self, run_id: str, force: bool = False) -> dict[str, Any]:
        return self.runtime.rollback(run_id, force=force)

    def review(self, run_id: str) -> dict[str, Any]:
        return self.runtime.review(run_id)

    def copy(self, run_id: str) -> dict[str, Any]:
        return self.runtime.copy(run_id)

    def copy_bring(self, run_id: str, digest: str) -> dict[str, Any]:
        return self.runtime.copy_bring(run_id, digest)

    def copy_drop(self, run_id: str) -> dict[str, Any]:
        return self.runtime.copy_drop(run_id)

    def approve(
        self,
        run_id: str,
        approval_id: str,
        approved: bool,
        *,
        grant_run: bool = False,
        remember: bool = True,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"remember": bool(remember), "owner_press": True}
        if grant_run:
            kwargs["grant_run"] = True
        return self.runtime.approve(run_id, approval_id, approved, **kwargs)

    def answer(self, run_id: str, approval_id: str, text: Any) -> dict[str, Any]:
        return self.runtime.answer(run_id, approval_id, text)

    def steer(self, run_id: str, text: Any) -> dict[str, Any]:
        return self.runtime.steer(run_id, text)

    def automations(self) -> dict[str, Any]:
        return self.automation_service.list()

    def validate_automation(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.automation_service.validate(body)

    def preview_automation(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.automation_service.preview(body)

    def apply_automation(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.automation_service.apply(body)

    def run_automation(self, name: str) -> dict[str, Any]:
        return self.automation_service.run_now(name)

    def automation_history(self, name: str, limit: int = 20) -> dict[str, Any]:
        return self.automation_service.history(name, limit)

    def workspaces(self) -> dict[str, Any]:
        if self.workspace_service is None:
            return {
                "ok": True,
                "at": _now(),
                "roots": [],
                "rows": [],
                "detail": "no workspace roots are configured",
            }
        return self.workspace_service.list()

    def workspace(self, workspace_id: str) -> dict[str, Any]:
        if self.workspace_service is None:
            raise WorkbenchError(
                404, "workspace_not_found", "no workspace roots are configured"
            )
        try:
            return self.workspace_service.get(workspace_id)
        except WorkspaceError as exc:
            raise WorkbenchError(404, "workspace_not_found", str(exc)) from exc

    def models(self) -> dict[str, Any]:
        """Providers and models this install can answer with, and why not."""
        from .catalogue import catalogue

        return catalogue(self.cfg)

    def devices(self) -> dict[str, Any]:
        """Other computers Faraday can use, and whether this one is open to them."""
        from . import devices as devices_mod

        return devices_mod.status()

    def queue_outward_approval(self, card: dict[str, Any]) -> dict[str, Any]:
        """Queue an outward approval card for D4 review."""
        return self.outward_approvals.enqueue(card)

    def list_outward_approvals(self) -> list[dict[str, Any]]:
        """Return pending outward approval cards."""
        return self.outward_approvals.list_pending()

    def decide_outward_approval(
        self,
        card_id: str,
        decision: str,
        *,
        grant_standing: bool = False,
    ) -> dict[str, Any]:
        """Decide a pending outward approval card."""
        return self.outward_approvals.decide(
            card_id, decision, standing_store=self.standing_grants, grant_standing=grant_standing
        )

    def _remote_manager(self):
        mgr = getattr(self, "_remote_mgr", None)
        if mgr is None:
            from ..remote.manager import RemoteManager
            from ..remote.bridge import WorkbenchRemoteBridge

            bridge = WorkbenchRemoteBridge(self)
            mgr = RemoteManager(cfg=self.cfg, bridge=bridge)
            self._remote_mgr = mgr
        return mgr

    def remote_status(self) -> dict[str, Any]:
        """Status of the Tailscale-only phone Remote Control gateway (off by default)."""
        return self._remote_manager().status()

    def remote_open(self, body: Any = None) -> dict[str, Any]:
        """Open the phone gateway on the Tailscale interface only (never 0.0.0.0 or LAN)."""
        from ..remote.manager import RemoteError

        data = body if isinstance(body, dict) else {}
        host = str(data.get("host") or "").strip()
        raw_port = data.get("port")
        port: int | None = None
        if raw_port is not None and str(raw_port).strip():
            try:
                port = int(raw_port)
            except (TypeError, ValueError) as exc:
                raise WorkbenchError(400, "remote", "port must be an integer between 1024 and 65535") from exc
            if not (1024 <= port <= 65535):
                raise WorkbenchError(400, "remote", "port must be between 1024 and 65535")
        try:
            return self._remote_manager().open_gateway(host=host, port=port, allow_loopback=False)
        except RemoteError as exc:
            raise WorkbenchError(400, "remote", str(exc)) from exc

    def remote_close(self) -> dict[str, Any]:
        return self._remote_manager().close_gateway()

    def remote_pair_qr(self) -> dict[str, Any]:
        from ..remote.manager import RemoteError

        try:
            return self._remote_manager().create_pairing_qr()
        except RemoteError as exc:
            raise WorkbenchError(400, "remote", str(exc)) from exc

    def remote_pair_confirm(self, body: Any) -> dict[str, Any]:
        from ..remote.manager import RemoteError

        data = body if isinstance(body, dict) else {}
        attempt_id = str(data.get("attempt_id") or "").strip()
        digits = str(data.get("digits") or "").strip()
        try:
            return self._remote_manager().confirm_pairing(attempt_id, digits)
        except RemoteError as exc:
            raise WorkbenchError(400, "remote", str(exc)) from exc

    def remote_revoke(self, body: Any) -> dict[str, Any]:
        data = body if isinstance(body, dict) else {}
        device_id = str(data.get("device_id") or "").strip()
        return self._remote_manager().revoke_device(device_id)

    def remote_revoke_all(self) -> dict[str, Any]:
        return self._remote_manager().revoke_all()

    def reset_memory(self, body: Any) -> dict[str, Any]:
        """Clear Faraday memory artifacts only after exact RESET MEMORY confirmation."""
        from ..memory_reset import reset_memory as do_reset

        data = body if isinstance(body, dict) else {}
        phrase = str(data.get("confirm_phrase") or "")
        try:
            return do_reset(self.cfg, confirm_phrase=phrase)
        except ValueError as exc:
            raise WorkbenchError(400, "memory_reset", str(exc)) from exc

    def signin_helper(self, body: Any) -> dict[str, Any]:
        """Open a terminal running one helper's own sign-in (the owner finishes it there)."""
        from . import helper_signin

        name = str(body.get("name") or "") if isinstance(body, dict) else ""
        try:
            return {"ok": True, **helper_signin.open_signin(self.cfg, name)}
        except helper_signin.SigninError as exc:
            raise WorkbenchError(400, "helper", str(exc)) from exc

    def check_helper(self, body: Any) -> dict[str, Any]:
        """Ask one helper a tiny question to confirm it is signed in and answering."""
        from . import helper_signin

        name = str(body.get("name") or "") if isinstance(body, dict) else ""
        try:
            return helper_signin.check(self.cfg, name)
        except helper_signin.SigninError as exc:
            raise WorkbenchError(400, "helper", str(exc)) from exc

    def start_devices(self, scope: str = "local", port: int = 0) -> dict[str, Any]:
        from . import devices as devices_mod

        try:
            return devices_mod.start_hub(scope=scope, port=port)
        except devices_mod.DeviceError as exc:
            raise WorkbenchError(400, "device", str(exc)) from exc

    def stop_devices(self) -> dict[str, Any]:
        from . import devices as devices_mod

        try:
            return devices_mod.stop_hub()
        except devices_mod.DeviceError as exc:
            raise WorkbenchError(400, "device", str(exc)) from exc

    def pair_device(self, name: str) -> dict[str, Any]:
        from . import devices as devices_mod

        try:
            return devices_mod.pair(name)
        except devices_mod.DeviceError as exc:
            raise WorkbenchError(400, "device", str(exc)) from exc

    def forget_device(self, name: str) -> dict[str, Any]:
        from . import devices as devices_mod

        try:
            return devices_mod.forget(name)
        except devices_mod.DeviceError as exc:
            raise WorkbenchError(400, "device", str(exc)) from exc

    def ping_device(self, name: str) -> dict[str, Any]:
        from . import devices as devices_mod

        try:
            return devices_mod.ping(name)
        except devices_mod.DeviceError as exc:
            raise WorkbenchError(502, "device_offline", str(exc)) from exc

    def device_sites(self, name: str) -> dict[str, Any]:
        from . import devices as devices_mod

        try:
            return devices_mod.sites(name)
        except devices_mod.DeviceError as exc:
            raise WorkbenchError(502, "device_offline", str(exc)) from exc

    def stop_device_site(self, name: str, site: str) -> dict[str, Any]:
        from . import devices as devices_mod

        try:
            return devices_mod.stop_site(name, site)
        except devices_mod.DeviceError as exc:
            raise WorkbenchError(502, "device_offline", str(exc)) from exc

    def publish_device(self, body: Any) -> dict[str, Any]:
        """Publish one listed project to one connected device as a static site."""
        from . import devices as devices_mod

        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid", "Choose a device and a project first.")
        device = str(body.get("device") or "")
        project = str(body.get("project") or "")
        site = str(body.get("site") or "")
        if not device:
            raise WorkbenchError(400, "invalid", "Choose the device that should host the site.")
        known = {row["path"] for row in self.store.list_projects()}
        if project not in known:
            raise WorkbenchError(
                400,
                "unknown_project",
                "That project is not in Faraday's list. Add it before publishing.",
            )
        try:
            return devices_mod.publish(
                Path(project),
                device=device,
                site=site,
                public=body.get("public") is True,
            )
        except devices_mod.DeviceError as exc:
            raise WorkbenchError(502, "device_offline", str(exc)) from exc

    def projects(self) -> dict[str, Any]:
        # `exists` lets a client show "folder missing" for a project that was moved or deleted.
        listed = [{**row, "exists": Path(row["path"]).is_dir()} for row in self.store.list_projects()]
        return {"ok": True, "projects": listed}

    def _listed_project(self, raw: Any) -> str:
        path = str(raw or "")
        if path not in {row["path"] for row in self.store.list_projects()}:
            raise WorkbenchError(404, "project_not_found", "choose one of your projects")
        return path

    def project_trust(self, project: Any) -> dict[str, Any]:
        path = self._listed_project(project)
        return {"ok": True, "project": path, **trust_mod.describe(path, self.store)}

    def trust_project(self, body: dict[str, Any]) -> dict[str, Any]:
        path = self._listed_project(body.get("project") if isinstance(body, dict) else "")
        if body.get("trusted") is False:
            trust_mod.forget(path)
        elif body.get("digest") != trust_mod.describe(path)["digest"]:
            raise WorkbenchError(409, "instructions_changed", "the instructions changed; read them again")
        else:
            trust_mod.trust(path)
        return self.project_trust(path)

    def diff(self, project: str, rel_path: str, run_id: str = "") -> dict[str, Any]:
        if self.workspace_service is None:
            raise WorkbenchError(400, "bad_project", "no workspace roots are configured")
        try:
            root = self.workspace_service.resolve(project)
        except WorkspaceError as exc:
            raise WorkbenchError(400, "bad_project", str(exc)) from exc
        if not isinstance(rel_path, str) or not rel_path.strip():
            raise WorkbenchError(400, "invalid_file", "file is required")
        raw = rel_path.strip().replace("\\", "/")
        path = Path(raw)
        if path.is_absolute() or ".." in path.parts:
            raise WorkbenchError(400, "invalid_file", "file must stay inside the project")
        root = root.resolve()
        if run_id:  # a conversation's own copy of this project
            root = self.runtime.folder_of(run_id, root)
        target = (root / path).resolve(strict=False)
        if not target.is_relative_to(root):
            raise WorkbenchError(400, "invalid_file", "file must stay inside the project")

        safe_path = path.as_posix()
        git = ["git", *gitsafe.SAFE_OPTIONS, "-C", str(root)]
        completed = gitsafe.run([*git, "diff", "--no-ext-diff", "--no-textconv", "--", safe_path], root)
        text = completed.stdout
        if not text and target.is_file():
            tracked = gitsafe.run([*git, "ls-files", "--error-unmatch", "--", safe_path], root)
            if tracked.returncode != 0:
                try:
                    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    lines = []
                text = "\n".join(f"+{line}" for line in lines)
        return {"ok": True, "file": safe_path, "diff": text[:16000]}

    def attach_image(
        self, project: str, name: str, data_base64: str
    ) -> dict[str, Any]:
        if self.workspace_service is None:
            raise WorkbenchError(400, "bad_project", "no workspace roots are configured")
        try:
            root = self.workspace_service.resolve(project)
        except WorkspaceError as exc:
            raise WorkbenchError(400, "bad_project", str(exc)) from exc
        if not isinstance(name, str) or not name.strip():
            raise WorkbenchError(400, "invalid_image_name", "image name is required")
        leaf = Path(name.strip().replace("\\", "/")).name
        leaf = "".join(char for char in leaf if unicodedata.category(char) != "Cc").strip()
        leaf = leaf[:160] or "image"
        if not leaf.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
            raise WorkbenchError(
                400, "invalid_image_type", "only PNG, JPG, JPEG, and WEBP images are allowed"
            )
        if not isinstance(data_base64, str):
            raise WorkbenchError(400, "invalid_image_data", "base64 image data is required")
        encoded = data_base64.strip()
        if len(encoded) > ((5 * 1024 * 1024) * 4 // 3) + 4:
            raise WorkbenchError(400, "invalid_image_size", "image exceeds 5 MiB")
        try:
            decoded = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise WorkbenchError(
                400, "invalid_image_data", "image data must be valid base64"
            ) from exc
        if len(decoded) > 5 * 1024 * 1024:
            raise WorkbenchError(400, "invalid_image_size", "image exceeds 5 MiB")

        try:
            attachment_dir = context_items_mod._safe_attachment_dir(root)
        except context_items_mod.ContextItemError as exc:
            raise WorkbenchError(400, "invalid_image_name", str(exc)) from exc
        resolved_root = root.resolve()
        resolved_dir = attachment_dir.resolve()
        if attachment_dir.is_symlink() or not resolved_dir.is_relative_to(resolved_root):
            raise WorkbenchError(400, "invalid_image_name", "image must stay inside project")
        stem = Path(leaf).stem.lstrip(".") or "image"
        suffix = Path(leaf).suffix.lower()
        for attempt in range(100):
            candidate = (
                f"{stem}{suffix}"
                if attempt == 0
                else f"{stem}-{uuid.uuid4().hex[:6]}{suffix}"
            )
            candidate_path = attachment_dir / candidate
            if candidate_path.is_symlink():
                raise WorkbenchError(
                    400, "invalid_image_name", "image target must not be a symlink"
                )
            target = candidate_path.resolve(strict=False)
            if not (target.is_relative_to(resolved_dir) and target.is_relative_to(resolved_root)):
                raise WorkbenchError(400, "invalid_image_name", "image must stay inside project")
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            try:
                fd = os.open(target, flags, 0o600)
            except FileExistsError:
                continue
            except OSError as exc:
                raise WorkbenchError(400, "invalid_image_name", f"could not save image: {exc}") from exc
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(decoded)
            except OSError as exc:
                target.unlink(missing_ok=True)
                raise WorkbenchError(400, "invalid_image_name", f"could not save image: {exc}") from exc
            return {"ok": True, "path": f".faraday_attachments/{candidate}"}
        raise WorkbenchError(400, "invalid_image_name", "could not choose a unique image name")

    def attach_file(
        self, project: str, name: str, data_base64: str
    ) -> dict[str, Any]:
        if self.workspace_service is None:
            raise WorkbenchError(400, "bad_project", "no workspace roots are configured")
        try:
            root = self.workspace_service.resolve(project)
        except WorkspaceError as exc:
            raise WorkbenchError(400, "bad_project", str(exc)) from exc
        try:
            return context_items_mod.attach_file(root, name, data_base64)
        except context_items_mod.ContextItemError as exc:
            raise WorkbenchError(400, "invalid_context_file", str(exc)) from exc

    def project_files(
        self, project: str, q: str = "", limit: int | str = 50
    ) -> dict[str, Any]:
        if self.workspace_service is None:
            raise WorkbenchError(400, "bad_project", "no workspace roots are configured")
        try:
            root = self.workspace_service.resolve(project)
        except WorkspaceError as exc:
            raise WorkbenchError(400, "bad_project", str(exc)) from exc
        try:
            return context_items_mod.list_project_files(root, q, limit)
        except context_items_mod.ContextItemError as exc:
            raise WorkbenchError(400, "invalid_file_search", str(exc)) from exc

    def _project_path(self, body: dict[str, Any]) -> str:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        raw = body.get("path")
        if not isinstance(raw, str) or not raw.strip():
            raise WorkbenchError(400, "invalid_project_path", "path is required")
        text = raw.strip()
        if not Path(text).expanduser().is_absolute():
            raise WorkbenchError(400, "invalid_project_path", "path must be absolute")
        if self.workspace_service is None:
            raise WorkbenchError(
                400, "workspace_not_allowed", "no workspace roots are configured"
            )
        try:
            return str(self.workspace_service.resolve(text))
        except WorkspaceError as exc:
            raise WorkbenchError(400, "invalid_project_path", str(exc)) from exc

    @staticmethod
    def _project_name(body: dict[str, Any], path: str) -> str:
        raw = body.get("name")
        if raw is None or raw == "":
            name = Path(path).name or path
        elif isinstance(raw, str):
            name = raw
        else:
            raise WorkbenchError(400, "invalid_body", "name must be a string")
        cleaned = "".join(
            char for char in name if unicodedata.category(char) != "Cc"
        ).strip()
        return (cleaned or Path(path).name or path)[:80]

    def add_project(self, body: dict[str, Any]) -> dict[str, Any]:
        path = self._project_path(body)
        self.store.add_project(path, self._project_name(body, path))
        return self.projects()

    def add_found_project(self, body: dict[str, Any]) -> dict[str, Any]:
        raw = body.get("path") if isinstance(body, dict) else None
        message = "project not found"
        if not isinstance(raw, str) or not raw.strip():
            raise WorkbenchError(400, "project_not_found", message)
        candidate = Path(raw.strip()).expanduser()
        if not candidate.is_absolute() or ".." in candidate.parts:
            raise WorkbenchError(400, "project_not_found", message)
        if self.workspace_service is None:
            raise WorkbenchError(400, "project_not_found", message)
        try:
            info = candidate.lstat()
            resolved = candidate.resolve(strict=True)
        except OSError as exc:
            raise WorkbenchError(400, "project_not_found", message) from exc
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise WorkbenchError(400, "project_not_found", message)
        if not resolved.is_relative_to(self.home):
            raise WorkbenchError(400, "project_not_found", message)
        found = {
            str(Path(item["path"]).resolve())
            for item in self.discover_projects()["found"]
        }
        if str(resolved) not in found:
            raise WorkbenchError(400, "project_not_found", message)
        self.workspace_service.add_extra_root(resolved)
        self.store.add_project(str(resolved), self._project_name(body, str(resolved)))
        return self.projects()

    def discover_projects(self) -> dict[str, Any]:
        if self.workspace_service is None:
            return {"ok": True, "found": [], "scanned": [], "truncated": False}
        stored = {row["path"] for row in self.store.list_projects()}
        try:
            roots = self.workspace_service.scan_roots()
        except ProjectsHomeError as exc:
            raise WorkbenchError(400, "invalid_projects_home", str(exc)) from exc
        return discover_mod.discover_projects(
            roots,
            stored,
            home=self.home,
            install_root=self.workspace_service.install_root,
        )

    def create_project(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        if self.workspace_service is None:
            raise WorkbenchError(
                400, "workspace_not_allowed", "no workspace roots are configured"
            )
        try:
            home = self.workspace_service.ensure_projects_home()
        except ProjectsHomeError as exc:
            raise WorkbenchError(400, "invalid_projects_home", str(exc)) from exc
        roots = self.workspace_service.roots
        if not roots:
            raise WorkbenchError(
                400, "workspace_not_allowed", "no workspace roots are configured"
            )
        created = discover_mod.create_project(
            home or roots[0], body.get("name"), body.get("template")
        )
        self.store.add_project(created["path"], created["name"])
        trust_mod.trust(created["path"])  # Faraday wrote everything in it
        return {**self.projects(), "created": created}

    def remove_project(self, body: dict[str, Any]) -> dict[str, Any]:
        raw = body.get("path") if isinstance(body, dict) else None
        stored = {row["path"] for row in self.store.list_projects()}
        # A registered project can always be removed, even when its folder is gone (and so
        # cannot be resolved); anything else must be a valid path like every other action.
        path = raw.strip() if isinstance(raw, str) and raw.strip() in stored else self._project_path(body)
        self.store.remove_project(path)
        trust_mod.forget(path)
        return self.projects()

    def touch_project(self, body: dict[str, Any]) -> dict[str, Any]:
        path = self._project_path(body)
        if self.store.touch_project(path) is None:
            raise WorkbenchError(404, "project_not_found", "project is not registered")
        return self.projects()

    def pin_project(self, body: dict[str, Any]) -> dict[str, Any]:
        path = self._project_path(body)
        if not isinstance(body, dict) or not isinstance(body.get("pinned"), bool):
            raise WorkbenchError(400, "invalid_body", "pinned must be a boolean")
        if self.store.pin_project(path, body["pinned"]) is None:
            raise WorkbenchError(404, "project_not_found", "project is not registered")
        return self.projects()

    def agents(self) -> dict[str, Any]:
        try:
            roster = agents_mod.load_roster()
        except agents_mod.RosterError as exc:
            raise WorkbenchError(503, "roster_unavailable", str(exc)) from exc
        return {
            "ok": True,
            "at": _now(),
            "lint": agents_mod.lint(roster),
            **roster.as_dict(),
        }

    def run_agent(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        agent = str(body.get("agent") or "").strip()
        task = str(body.get("task") or "").strip()
        prompt = str(body.get("prompt") or "").strip()
        if not agent or not task:
            raise WorkbenchError(
                400, "invalid_agent_request", "agent and task are required"
            )
        if not prompt:
            raise WorkbenchError(400, "invalid_prompt", "prompt is required")
        if len(prompt) > 16_000:
            raise WorkbenchError(
                413,
                "prompt_too_large",
                "prompt is longer than the 16000-character limit",
            )
        try:
            roster = agents_mod.load_roster()
        except agents_mod.RosterError as exc:
            raise WorkbenchError(503, "roster_unavailable", str(exc)) from exc
        decision = agents_mod.authorize(roster, agent, task)
        if not decision.get("allowed"):
            raise WorkbenchError(
                403,
                "agent_scope_refused",
                str(decision.get("reason") or "agent task refused"),
            )
        # A model or runtime refusal is a bad gateway, not a process crash.
        try:
            result = self.agent_runner(self.cfg, agent, task, prompt, timeout_s=120.0)
        except Exception as exc:
            raise WorkbenchError(
                502, "agent_run_failed", f"{type(exc).__name__}: {exc}"
            ) from exc
        return {
            "ok": True,
            "at": _now(),
            "agent": agent,
            "task": task,
            "result": result,
        }

    def mcp_list(self) -> dict[str, Any]:
        try:
            return self.mcp.list()
        except McpError as exc:
            raise WorkbenchError(exc.status, exc.code, exc.message) from exc

    def mcp_health(self, server_id: str) -> dict[str, Any]:
        try:
            return self.mcp.health(server_id)
        except McpError as exc:
            raise WorkbenchError(exc.status, exc.code, exc.message) from exc

    def mcp_tools(self, server_id: str, refresh: bool = False) -> dict[str, Any]:
        try:
            return self.mcp.tools(server_id, refresh=refresh)
        except McpError as exc:
            raise WorkbenchError(exc.status, exc.code, exc.message) from exc

    def mcp_call(
        self, server_id: str, tool: str, arguments: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        try:
            return self.mcp.call(server_id, tool, arguments or {}, owner=True)
        except McpError as exc:
            raise WorkbenchError(exc.status, exc.code, exc.message) from exc

    def mcp_reload(self) -> dict[str, Any]:
        try:
            return self.mcp.reload()
        except McpError as exc:
            raise WorkbenchError(exc.status, exc.code, exc.message) from exc

    def save_connector_secret(self, env_name: str, value: str) -> dict[str, Any]:
        name = str(env_name or "").strip()
        try:
            connectors_mod.validate_env_name(name)
        except ValueError as exc:
            raise WorkbenchError(
                400,
                "invalid_env_name",
                "env_name must be a safe uppercase identifier",
            ) from exc

        # keys.known lists only *_KEY and *_TOKEN names; a connector may also need
        # a folder or a URL (CONNECTOR_ROOT), so its declared needs stay allowed.
        allowed_names = {row["name"] for row in keys.known(self.cfg)}
        for connector in connectors_mod.load():
            allowed_names.update(connector.needs)
        if name not in allowed_names:
            raise WorkbenchError(
                400,
                "invalid_env_name",
                f"unknown connector environment variable {name}",
            )

        secret = ("" if value is None else str(value)).strip()
        if any(ch in secret for ch in ("\r", "\n", "\x00")):
            raise WorkbenchError(
                400,
                "invalid_secret",
                "secret value must be a single line without control characters",
            )
        if not secret:
            raise WorkbenchError(
                400,
                "invalid_secret",
                "secret value must not be empty",
            )

        offload_cfg = self.cfg.get("offload")
        configured = (
            offload_cfg.get("secrets_file")
            if isinstance(offload_cfg, dict)
            else None
        )
        secret_path = (
            offload.secrets_path(self.cfg)
            if configured
            else init_wizard.DEFAULT_SECRETS
        )
        # Check whether the name was already present before writing.
        with _secrets_lock:
            existing = offload.read_secrets(self.cfg)
            was_present = name in existing
            init_wizard.write_secret_env(secret_path, {name: secret})

        os.environ[name] = secret

        action = "replaced" if was_present else "added"
        keys.log_event(self.cfg, name, action)
        return {"ok": True, "env": name, "saved": True}

    def api_keys(self) -> dict[str, Any]:
        return {
            "ok": True,
            "keys": keys.known(self.cfg),
            "log": keys.recent(self.cfg),
        }

    def remove_api_key(self, body: dict[str, Any]) -> dict[str, Any]:
        name = str(body.get("name") if isinstance(body, dict) else "").strip()
        if not name:
            raise WorkbenchError(400, "invalid_env_name", "name is required")

        allowed_names = {row["name"] for row in keys.known(self.cfg)}
        if name not in allowed_names:
            raise WorkbenchError(
                400, "invalid_env_name", f"unknown key name {name}"
            )

        with _secrets_lock:
            offload_cfg = self.cfg.get("offload")
            configured = (
                offload_cfg.get("secrets_file")
                if isinstance(offload_cfg, dict)
                else None
            )
            secret_path = (
                offload.secrets_path(self.cfg)
                if configured
                else init_wizard.DEFAULT_SECRETS
            )

            try:
                text = secret_path.read_text(encoding="utf-8")
            except FileNotFoundError:
                text = ""

            lines = text.splitlines()
            new_lines = [ln for ln in lines if not ln.strip().startswith(name + "=")]
            removed = len(new_lines) < len(lines)

            secret_path.write_text(
                "\n".join(new_lines) + ("\n" if new_lines else ""),
                encoding="utf-8",
            )
            secret_path.chmod(0o600)

            os.environ.pop(name, None)

        if removed:
            keys.log_event(self.cfg, name, "removed")
        return {"ok": True, "name": name, "removed": removed}

    def plugins(self) -> dict[str, Any]:
        return self.plugin_registry.list()

    def plugin(self, plugin_id: str) -> dict[str, Any]:
        return self.plugin_registry.health(plugin_id)

    def plugin_health(self, plugin_id: str) -> dict[str, Any]:
        return self.plugin_registry.health(plugin_id)

    def validate_plugin(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        manifest = body.get("manifest")
        if not isinstance(manifest, dict):
            path = str(body.get("path") or "").strip()
            if not path:
                raise WorkbenchError(
                    400, "invalid_plugin", "manifest or local path is required"
                )
            manifest = path
        normalized = self.plugin_registry.validate(manifest)
        return {"ok": True, "at": _now(), "manifest": normalized}

    def install_plugin(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        path = str(body.get("path") or "").strip()
        if not path:
            raise WorkbenchError(
                400, "invalid_plugin", "a local plugin directory path is required"
            )
        return self.plugin_registry.install(path)

    def enable_plugin(self, plugin_id: str) -> dict[str, Any]:
        return self.plugin_registry.enable(plugin_id)

    def disable_plugin(self, plugin_id: str) -> dict[str, Any]:
        return self.plugin_registry.disable(plugin_id)

    def remove_plugin(self, plugin_id: str) -> dict[str, Any]:
        return self.plugin_registry.remove(plugin_id)

    def settings(self) -> dict[str, Any]:
        payload = self.settings_service.read()
        schema = self.settings_service.schema()
        payload.update(
            {
                "schema": schema["sections"],
                "confirm": schema["confirm"],
                "revert_confirm": schema["revert_confirm"],
            }
        )
        return payload

    def settings_schema(self) -> dict[str, Any]:
        return self.settings_service.schema()

    def validate_settings(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.settings_service.validate(body)

    def preview_settings(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.settings_service.preview(body)

    def apply_settings(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.settings_service.apply(body)

    def settings_revisions(self) -> dict[str, Any]:
        return self.settings_service.revisions()

    def revert_settings(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.settings_service.revert(body)

    # -- Task 8B: agent and skill customization -------------------------
    def customization_roster(self) -> dict[str, Any]:
        return self.customization_service.roster()

    def customization_skills(self) -> dict[str, Any]:
        return self.customization_service.skills()

    def customization_skill(self, agent: str, name: str) -> dict[str, Any]:
        return self.customization_service.read_skill(agent, name)

    def customization_revisions(self) -> dict[str, Any]:
        return self.customization_service.revisions()

    def validate_roster(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        return self.customization_service.validate_roster(body.get("draft", body))

    def preview_roster(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        return self.customization_service.preview_roster(body.get("draft", body))

    def apply_roster(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        return self.customization_service.apply_roster(body)

    def validate_skill(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        return self.customization_service.validate_skill(
            str(body.get("agent") or ""),
            str(body.get("name") or body.get("skill") or ""),
            str(body.get("text") or body.get("content") or ""),
        )

    def preview_skill(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        return self.customization_service.preview_skill(body)

    def apply_skill(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        return self.customization_service.apply_skill(body)

    def revert_customization(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        return self.customization_service.revert(body)

    def team_tree(self) -> dict[str, Any]:
        from . import team_tree as _tt
        from urllib.parse import urlparse

        roster = self.customization_service.roster()
        agents: dict[str, Any] = {a["name"]: a for a in roster.get("agents", [])}
        seats_cfg: dict[str, Any] = self.cfg.get("seats", {})
        try:
            helpers = offload.helper_states(self.cfg)
        except Exception:  # noqa: BLE001
            helpers = []
        tree = _tt.build(agents, seats_cfg, helpers, self.cfg.get("images"))

        # Build chat_providers list from cfg["seats"]["chat_providers"].
        chat_providers_raw: dict[str, Any] = seats_cfg.get("chat_providers") or {}
        chat_providers: list[dict[str, Any]] = []
        for name, spec in sorted(chat_providers_raw.items()):
            if not isinstance(spec, dict):
                continue
            provider = str(spec.get("provider") or "ollama").strip().lower()
            model = str(spec.get("model") or "").strip()
            hosted = False
            if provider == "anthropic":
                hosted = True
            elif provider == "ollama":
                host = urlparse(str(spec.get("host") or "")).hostname or ""
                hosted = host not in ("", "localhost", "127.0.0.1", "::1")
            elif provider == "openai":
                url = spec.get("base_url") or ""
                host = urlparse(str(url)).hostname or ""
                hosted = host not in ("", "localhost", "127.0.0.1", "::1")
            # Also consider allow_hosted on the seat itself.
            if spec.get("allow_hosted"):
                hosted = True
            chat_providers.append({
                "id": name,
                "model": model or provider,
                "hosted": hosted,
            })

        return {"ok": True, "at": _now(), "tree": tree, "chat_providers": chat_providers}

    def team_advice(self) -> dict[str, Any]:
        """Build the team tree, enrich it, read GPU, and return advice."""
        from . import team_tree as _tt
        from . import team_advice as _adv
        from . import catalogue as _cat
        from .. import gpu as _gpu
        from . import keys as _keys
        from urllib.parse import urlparse

        roster = self.customization_service.roster()
        agents: dict[str, Any] = {a["name"]: a for a in roster.get("agents", [])}
        seats_cfg: dict[str, Any] = self.cfg.get("seats", {})
        try:
            helpers = offload.helper_states(self.cfg)
        except Exception:  # noqa: BLE001
            helpers = []
        tree = _tt.build(agents, seats_cfg, helpers, self.cfg.get("images"))

        # Build chat_providers list from cfg["seats"]["chat_providers"].
        chat_providers_raw: dict[str, Any] = seats_cfg.get("chat_providers") or {}
        chat_providers: list[dict[str, Any]] = []
        for name, spec in sorted(chat_providers_raw.items()):
            if not isinstance(spec, dict):
                continue
            provider = str(spec.get("provider") or "ollama").strip().lower()
            model = str(spec.get("model") or "").strip()
            hosted = False
            if provider == "anthropic":
                hosted = True
            elif provider == "ollama":
                host = urlparse(str(spec.get("host") or "")).hostname or ""
                hosted = host not in ("", "localhost", "127.0.0.1", "::1")
            elif provider == "openai":
                url = spec.get("base_url") or ""
                host = urlparse(str(url)).hostname or ""
                hosted = host not in ("", "localhost", "127.0.0.1", "::1")
            # Also consider allow_hosted on the seat itself.
            if spec.get("allow_hosted"):
                hosted = True
            chat_providers.append({
                "id": name,
                "model": model or provider,
                "hosted": hosted,
            })

        # Enrich catalogue with size, tools_measured, key_env, key_set, vision.
        providers = _cat.catalogue(self.cfg, probe=False)["providers"]
        tag_sizes: dict[str, float] = {}
        try:
            tag_sizes = _cat.local_sizes(self.cfg)
        except Exception:  # noqa: BLE001
            tag_sizes = {}
        key_names_set: set[str] = set()
        for row in _keys.known(self.cfg):
            if row.get("set"):
                key_names_set.add(row["name"])
        seats_list: list[dict[str, Any]] = (seats_cfg.get("seats") or {}).values()
        has_vision = False
        for seat in seats_list:
            if not isinstance(seat, dict):
                continue
            chat_members = seat.get("chat") or []
            vision_flag = seat.get("vision")
            if vision_flag:
                for member in chat_members:
                    mid = str(member)[5:] if str(member).startswith("chat:") else ""
                    spec_entry = chat_providers_raw.get(mid)
                    if isinstance(spec_entry, dict):
                        m = str(spec_entry.get("model") or "").strip()
                        if m:
                            has_vision = True
                            break
            if has_vision:
                break
        providers = _adv.enrich_catalogue(self.cfg, providers, tag_sizes, key_names_set, has_vision)

        # GPU reading.
        gpu_read: dict[str, float] | None = None
        try:
            reading = _gpu.read_gpu()
            if reading.total_mb is not None and reading.free_mb is not None:
                gpu_read = {"total_mb": reading.total_mb, "free_mb": reading.free_mb}
        except Exception:  # noqa: BLE001
            gpu_read = None

        advice = _adv.advise(tree, providers, helpers, gpu_read)
        return {"ok": True, "at": _now(), "advice": advice}

    def team_preview(self, body: dict[str, Any]) -> dict[str, Any]:
        """Preview a team edit draft without applying it."""
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        service = self._team_service
        return service.preview(body)

    def team_apply(self, body: dict[str, Any]) -> dict[str, Any]:
        """Apply a previewed team edit draft."""
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        service = self._team_service
        return service.apply(body)

    @property
    def _team_service(self):
        """Lazily-built, cached TeamService."""
        if not hasattr(self, "_team_service_cache"):
            from .team_apply import TeamService
            config_path = self.cfg.get("_source_path", "")
            self._team_service_cache = TeamService(
                cfg=self.cfg,
                customization=self.customization_service,
                config_path=config_path,
            )
        return self._team_service_cache

    def _resolve_project_dir(self, project: str) -> Path:
        raw = str(project or "").strip()
        if not raw:
            raise WorkbenchError(400, "missing_project", "project path is required")
        if self.workspace_service is not None:
            try:
                return Path(str(self.workspace_service.resolve(raw)))
            except WorkspaceError as exc:
                raise WorkbenchError(403, "workspace_not_allowed", str(exc)) from exc
        resolved = Path(raw).expanduser().resolve()
        if not resolved.is_dir():
            raise WorkbenchError(404, "not_found", f"project folder not found: {raw}")
        return resolved

    def open_project_editor(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        root = self._resolve_project_dir(str(body.get("project") or ""))
        editor = str(body.get("editor") or "vscode").strip().lower()
        # The name arrives in the request body: only editors Faraday knows, never any program on PATH.
        known = ("code", "codium", "cursor")
        candidates = list(known) if editor in ("vscode", "code") else [editor] if editor in known else []
        binary = next((shutil.which(cmd) for cmd in candidates if shutil.which(cmd)), None)
        if not binary:
            raise WorkbenchError(404, "editor_not_found", "VS Code CLI ('code') is not installed on PATH")
        subprocess.Popen(
            [binary, str(root)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return {"ok": True, "editor": Path(binary).name, "path": str(root)}

    def project_git_status(self, project: str) -> dict[str, Any]:
        root = self._resolve_project_dir(project)
        if not (root / ".git").exists():
            return {"ok": True, "is_git": False, "branch": "main", "changed": 0, "insertions": 0, "deletions": 0}
        # gitsafe: a project's own .git/config must not choose a program git runs (fsmonitor, filters).
        branch_res = gitsafe.run_git(root, "rev-parse", "--abbrev-ref", "HEAD", timeout=5)
        branch = (branch_res.stdout or "").strip() or "main"
        status_res = gitsafe.run_git(root, "status", "--porcelain", timeout=5)
        changed = len([ln for ln in (status_res.stdout or "").splitlines() if ln.strip()])
        diff_res = gitsafe.run_git(root, "diff", "--shortstat", timeout=5)
        ins, dels = 0, 0
        stat_text = diff_res.stdout or ""
        for part in stat_text.split(","):
            tokens = part.strip().split()
            if tokens and tokens[0].isdigit():
                if "insertion" in part:
                    ins = int(tokens[0])
                elif "deletion" in part:
                    dels = int(tokens[0])
        return {"ok": True, "is_git": True, "branch": branch, "changed": changed, "insertions": ins, "deletions": dels}

    def project_git_commit_push(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        root = self._resolve_project_dir(str(body.get("project") or ""))
        if not (root / ".git").exists():
            raise WorkbenchError(400, "not_git_repo", "This project folder is not a git repository")
        msg = str(body.get("message") or "").strip() or "Update project from Faraday Workbench"
        if body.get("force"):
            raise WorkbenchError(400, "push_refused", "Force-push is never allowed.")
        status_res = gitsafe.run_git(root, "status", "--porcelain")
        if (status_res.stdout or "").strip():
            gitsafe.run_git(root, "add", "-A", write=True)
            commit_res = gitsafe.run_git(root, "commit", "-m", msg, write=True)
            if commit_res.returncode != 0:
                raise WorkbenchError(400, "git_commit_failed", (commit_res.stderr or commit_res.stdout or "commit failed").strip())
        push_res = gitsafe.run_git(root, "push", write=True)
        if push_res.returncode != 0:
            raise WorkbenchError(400, "git_push_failed", (push_res.stderr or push_res.stdout or "push failed").strip())
        return {"ok": True, "pushed": True, "status": self.project_git_status(str(root))}

    def project_branch_panel(self, body: dict[str, Any]) -> dict[str, Any]:
        """G3 branch panel — delegate to ``branch_panel`` functions via gitsafe."""
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        action = str(body.get("action") or "summary").strip().lower()
        root = self._resolve_project_dir(str(body.get("project") or ""))
        if not (root / ".git").exists():
            raise WorkbenchError(400, "not_git_repo", "This project folder is not a git repository")

        from . import branch_panel as bp

        if action == "summary":
            return {"ok": True, **bp.branch_summary(root)}
        if action == "commit":
            message = str(body.get("message") or "").strip()
            paths = body.get("paths") or []
            if not isinstance(paths, list):
                raise WorkbenchError(400, "invalid_paths", "paths must be a list")
            return {"ok": True, **bp.commit_scoped(root, message, paths=paths)}
        if action == "merge":
            source = str(body.get("source_branch") or "").strip()
            target = str(body.get("target_branch") or "main").strip() or "main"
            return {"ok": True, **bp.merge_into_main(root, source, target_branch=target)}
        if action == "push":
            remote = str(body.get("remote") or "origin").strip() or "origin"
            branch = str(body.get("branch") or "").strip()
            confirmed = bool(body.get("confirmed", False))
            force = bool(body.get("force", False))
            try:
                return {"ok": True, **bp.push_branch(root, remote=remote, branch=branch, confirmed=confirmed, force=force)}
            except ValueError as exc:
                raise WorkbenchError(400, "push_refused", str(exc)) from exc
        raise WorkbenchError(400, "invalid_action", f"unknown action: {action}")

    def _scripts_file(self, root: Path) -> Path:
        return root / ".faraday" / "scripts.json"

    def project_scripts(self, project: str) -> dict[str, Any]:
        root = self._resolve_project_dir(project)
        scripts: list[dict[str, str]] = []
        custom_file = self._scripts_file(root)
        if custom_file.is_file():
            with contextlib.suppress(OSError, json.JSONDecodeError):
                data = json.loads(custom_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for k, v in data.items():
                        scripts.append({"name": str(k), "cmd": str(v), "source": "faraday"})
        pkg_file = root / "package.json"
        if pkg_file.is_file():
            with contextlib.suppress(OSError, json.JSONDecodeError):
                pkg = json.loads(pkg_file.read_text(encoding="utf-8"))
                for k in (pkg.get("scripts") or {}):
                    if not any(s["name"] == str(k) for s in scripts):
                        scripts.append({"name": str(k), "cmd": f"npm run {k}", "source": "package.json"})
        return {"ok": True, "scripts": scripts}

    def add_project_script(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        root = self._resolve_project_dir(str(body.get("project") or ""))
        name = str(body.get("name") or "").strip()
        cmd = str(body.get("cmd") or "").strip()
        if not name or not cmd:
            raise WorkbenchError(400, "invalid_script", "script name and command are required")
        sf = self._scripts_file(root)
        sf.parent.mkdir(parents=True, exist_ok=True)
        current: dict[str, str] = {}
        if sf.is_file():
            with contextlib.suppress(Exception):
                loaded = json.loads(sf.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    current = {str(k): str(v) for k, v in loaded.items()}
        current[name] = cmd
        sf.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
        return self.project_scripts(str(root))

    def run_project_script(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        root = self._resolve_project_dir(str(body.get("project") or ""))
        name = str(body.get("name") or "").strip()
        listing = self.project_scripts(str(root))["scripts"]
        match = next((s for s in listing if s["name"] == name), None)
        if not match:
            raise WorkbenchError(404, "script_not_found", f"unknown project script: {name}")
        res = subprocess.run(
            ["/bin/sh", "-c", match["cmd"]],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        return {
            "ok": res.returncode == 0,
            "name": name,
            "exit_code": res.returncode,
            "stdout": (res.stdout or "")[-4000:],
            "stderr": (res.stderr or "")[-2000:],
        }

    def _jobs_file(self) -> Path:
        data_dir = Path(str((self.cfg.get("paths") or {}).get("data_dir") or Path.home() / ".faraday" / "data")).expanduser()
        return data_dir / "jobs.json"

    def _load_jobs_doc(self) -> dict[str, Any]:
        jf = self._jobs_file()
        if jf.is_file():
            with contextlib.suppress(Exception):
                doc = json.loads(jf.read_text(encoding="utf-8"))
                if isinstance(doc, dict):
                    return {
                        "side_jobs": list(doc.get("side_jobs") or []),
                        "day_jobs": list(doc.get("day_jobs") or []),
                        "gpu_exempt": list(doc.get("gpu_exempt") or []),
                    }
        return {"side_jobs": [], "day_jobs": [], "gpu_exempt": []}

    def _save_jobs_doc(self, doc: dict[str, Any]) -> None:
        jf = self._jobs_file()
        jf.parent.mkdir(parents=True, exist_ok=True)
        jf.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

    def list_jobs(self) -> dict[str, Any]:
        doc = self._load_jobs_doc()
        from faraday_ops.jobs.runner import list_job_runs
        return {"ok": True, **doc, "runs": list_job_runs(self.cfg)}

    def create_job(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        kind = str(body.get("kind") or "side").strip().lower()
        prompt = str(body.get("prompt") or "").strip()
        title = str(body.get("title") or "").strip() or (prompt[:48] + ("…" if len(prompt) > 48 else ""))
        if not prompt and not title:
            raise WorkbenchError(400, "invalid_job", "Describe the job you want Faraday to build")
        job = {
            "id": uuid.uuid4().hex[:10],
            "kind": kind if kind in {"automation", "side", "day"} else "side",
            "title": title,
            "prompt": prompt,
            "schedule": str(body.get("schedule") or "on_demand"),
            "website_url": str(body.get("website_url") or "").strip(),
            "drive_enabled": bool(body.get("drive_enabled", False)),
            "walkthrough_mode": bool(body.get("walkthrough_mode", False)),
            "observer_model": str(body.get("observer_model") or "").strip(),
            "gate_mode": str(body.get("gate_mode") or "shadow"),
            "count_gpu": bool(body.get("count_gpu", True)),
            "enabled": True,
            "created_at": datetime.now(UTC).isoformat(),
        }
        doc = self._load_jobs_doc()
        target_list = "day_jobs" if job["kind"] == "day" else "side_jobs"
        doc[target_list].insert(0, job)
        self._save_jobs_doc(doc)
        return {"ok": True, "job": job, **doc}

    def usage_hub(self) -> dict[str, Any]:
        """Dashboard -> Usage: free sources read now, paid checks only as last kept. Never asks a provider."""
        from . import usage_hub

        return usage_hub.snapshot(self.cfg)

    def usage_refresh(self, body: dict[str, Any]) -> dict[str, Any]:
        """The one paid check the owner clicked."""
        from . import usage_hub

        provider = str((body or {}).get("provider") or "")
        if not provider:
            raise WorkbenchError(400, "invalid_provider", "a provider is required")
        return usage_hub.refresh(self.cfg, provider)

    def system_refresh(self) -> dict[str, Any]:
        """Dashboard -> System Refresh: probe accounts and model lists now, then read helpers again."""
        from . import system_checks

        report = system_checks.refresh(self.cfg)
        return {"ok": True, **report, "setup": self.setup()}

    def system_fix_plan(self, body: dict[str, Any]) -> dict[str, Any]:
        from . import system_checks

        check_id = str((body or {}).get("id") or "")
        if not check_id:
            raise WorkbenchError(400, "invalid_check", "a check id is required")
        return system_checks.fix_plan(self.cfg, check_id)

    def system_fix(self, body: dict[str, Any]) -> dict[str, Any]:
        from . import system_checks

        check_id = str((body or {}).get("id") or "")
        if not check_id:
            raise WorkbenchError(400, "invalid_check", "a check id is required")
        result = system_checks.apply_fix(self.cfg, check_id, confirmed=(body or {}).get("confirm") is True)
        return {**result, "setup": self.setup()}

    def toggle_job_gpu(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        job_id = str(body.get("id") or "").strip()
        if not job_id:
            raise WorkbenchError(400, "invalid_job_id", "job id is required")
        count_gpu = bool(body.get("count_gpu", True))
        doc = self._load_jobs_doc()
        updated = False
        for key in ("side_jobs", "day_jobs"):
            for item in doc[key]:
                if isinstance(item, dict) and item.get("id") == job_id:
                    item["count_gpu"] = count_gpu
                    updated = True
        if not updated:
            exempt = set(doc["gpu_exempt"])
            if count_gpu:
                exempt.discard(job_id)
            else:
                exempt.add(job_id)
            doc["gpu_exempt"] = sorted(exempt)
        self._save_jobs_doc(doc)
        return {"ok": True, **doc}

    def run_custom_job(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        job_id = str(body.get("id") or "").strip()
        if not job_id:
            raise WorkbenchError(400, "invalid_job_id", "job id is required")
        doc = self._load_jobs_doc()
        for key in ("side_jobs", "day_jobs"):
            for item in doc[key]:
                if isinstance(item, dict) and item.get("id") == job_id:
                    from faraday_ops.jobs.runner import run_job
                    return {"ok": True, **run_job(item, self.cfg)}
        raise WorkbenchError(404, "not_found", f"job {job_id} not found")

    def mark_job_done(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        run_id = str(body.get("run_id") or "").strip()
        if not run_id:
            raise WorkbenchError(400, "invalid_run_id", "run_id is required")
        from faraday_ops.jobs.runner import mark_job_run_done
        return {"ok": True, **mark_job_run_done(self.cfg, run_id)}

    def chats(self) -> dict[str, Any]:
        rows = self.store.list_chats()
        return {"ok": True, "chats": rows}

    def create_chat(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        title = str(body.get("title") or "").strip()
        chat_id = uuid.uuid4().hex[:16]
        self.store.add_chat(chat_id, title=title)
        return {
            "created": self.store.get_chat(chat_id),
            "chats": self.store.list_chats(),
        }

    def update_chat(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        chat_id = str(body.get("id") or "").strip()
        if not chat_id:
            raise WorkbenchError(400, "invalid_chat_id", "id is required")
        row = self.store.get_chat(chat_id)
        if row is None:
            raise WorkbenchError(404, "not_found", "chat not found")
        updates: dict[str, Any] = {}
        title = str(body.get("title") or "").strip()
        if title:
            updates["title"] = title
        session_id = str(body.get("session_id") or "").strip()
        if session_id:
            updates["session_id"] = session_id
        if updates:
            self.store.update_chat(chat_id, **updates)
            row = self.store.get_chat(chat_id)
        return {"updated": row, "chats": self.store.list_chats()}

    def move_chat(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        chat_id = str(body.get("id") or "").strip()
        if not chat_id:
            raise WorkbenchError(400, "invalid_chat_id", "id is required")
        row = self.store.get_chat(chat_id)
        if row is None:
            raise WorkbenchError(404, "not_found", "chat not found")
        project_path = str(body.get("project") or "").strip()
        if project_path:
            listed = {r["path"] for r in self.store.list_projects()}
            if project_path not in listed:
                raise WorkbenchError(404, "project_not_found", "choose one of your projects")
        self.store.update_chat(chat_id, project=project_path)
        row = self.store.get_chat(chat_id)
        return {"moved": row, "chats": self.store.list_chats()}

    def remove_chat(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        chat_id = str(body.get("id") or "").strip()
        if not chat_id:
            raise WorkbenchError(400, "invalid_chat_id", "id is required")
        self.store.remove_chat(chat_id)
        return {"chats": self.store.list_chats()}

    def chat_workspace(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        chat_id = str(body.get("id") or "").strip()
        if not chat_id:
            raise WorkbenchError(400, "invalid_chat_id", "id is required")
        row = self.store.get_chat(chat_id)
        if row is None:
            raise WorkbenchError(404, "not_found", "chat not found")
        project_path = str(row.get("project") or "").strip()
        if project_path:
            workspace = project_path
        else:
            store_parent = self.store.path.parent
            workspace = str((store_parent / "chats" / chat_id).resolve())
            Path(workspace).mkdir(parents=True, exist_ok=True)
            if self.workspace_service is not None:
                try:
                    self.workspace_service.register_internal_root(Path(workspace))
                except WorkspaceError:
                    pass
        return {"ok": True, "workspace": workspace, "chat": row}
