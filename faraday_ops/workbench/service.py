"""The local workbench contract above the store, conversations and runtime."""

from __future__ import annotations

import contextlib
import base64
import binascii
import os
import shutil
import stat
import threading
import time
import unicodedata
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import agents as agents_mod
from .. import budget as budget_mod
from .. import connectors as connectors_mod
from .. import init_wizard
from .. import offload
from .. import quota_pools
from .. import usage_widget as usage_widget_mod
from .. import runner as agent_runner_mod
from . import discover as discover_mod
from . import gitsafe
from . import context_items as context_items_mod
from . import modelcheck as modelcheck_mod
from . import preview as preview_mod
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
        self.automation_service = automations or AutomationService()
        self.plugin_registry = plugins or PluginRegistry(self.store)
        self.settings_service = settings or SettingsService(store=self.store)
        self.customization_service = customization or CustomizationService(
            store=self.store
        )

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
            "workspaces": workspaces,
            "recent_runs": recent_runs,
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
        has_helper = any(
            installed[name] and not (health.get(name) or {}).get("needs_login")
            for name in configured
        )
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

    def approve(self, run_id: str, approval_id: str, approved: bool) -> dict[str, Any]:
        return self.runtime.approve(
            run_id, approval_id, approved, remember=True, owner_press=True
        )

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

        attachment_dir = root.resolve() / ".faraday_attachments"
        attachment_dir.mkdir(parents=True, exist_ok=True)
        stem = Path(leaf).stem.lstrip(".") or "image"
        suffix = Path(leaf).suffix.lower()
        candidate = f"{stem}{suffix}"
        target = (attachment_dir / candidate).resolve(strict=False)
        if not target.is_relative_to(attachment_dir.resolve()):
            raise WorkbenchError(400, "invalid_image_name", "image must stay inside project")
        if target.exists():
            candidate = f"{stem}-{uuid.uuid4().hex[:6]}{suffix}"
            target = (attachment_dir / candidate).resolve(strict=False)
        target.write_bytes(decoded)
        return {"ok": True, "path": f".faraday_attachments/{candidate}"}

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

        allowed = {
            "GITHUB_TOKEN",
            "OPENROUTER_API_KEY",
            "ANTHROPIC_API_KEY",
            "OPENAI_API_KEY",
            "GEMINI_API_KEY",
            "HA_TOKEN",
            "EXA_API_KEY",
        }
        for connector in connectors_mod.load():
            allowed.update(connector.needs)
        if name not in allowed:
            raise WorkbenchError(
                400,
                "invalid_env_name",
                f"unknown connector environment variable {name}",
            )

        secret = str(value or "").strip()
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
        init_wizard.write_secret_env(secret_path, {name: secret})
        os.environ[name] = secret
        return {"ok": True, "env": name, "saved": True}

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
