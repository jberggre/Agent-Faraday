"""GET handlers for the control server, moved out of server.py."""

from __future__ import annotations

import logging
import os
import sqlite3

from .. import config as config_mod
from ..everywhere import EverywhereError
from ..folders import FolderError
from ..improve import apply as improve_apply
from ..improve import lessons as improve_lessons
from ..improve.store import OpportunityStore as ImproveStore
from ..improve.store import StoreError as ImproveStoreError
from ..outbox import Outbox, ascii_address
from . import api, box_api, outward_api, security_api

LOGGER = logging.getLogger("faraday.control")


class _GetHandlersMixin:
    """The GET handlers, moved byte for byte out of ControlHandler."""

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
        q = (query.get("q") or [""])[0][:200]
        browse = str((query.get("browse") or [""])[0]).strip().lower() in ("1", "true", "yes")
        source = str((query.get("source") or [""])[0])[:40]
        raw_limit = (query.get("limit") or [""])[0]
        try:
            limit = int(raw_limit) if raw_limit else (120 if browse else 60)
        except ValueError:
            limit = 60
        self._json(200, api.directories_search(q, browse=browse, source=source, limit=limit))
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

    def _get_workbench_journal(self, path, query) -> None:
        self._json(200, self.server.workbench.journal())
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

    def _get_workbench_roster(self, path, query) -> None:
        self._workbench_call(self.server.workbench.roster_grid)
        return

    def _get_workbench_keys(self, path, query) -> None:
        self._workbench_call(self.server.workbench.api_keys)
        return

    def _get_workbench_preferences(self, path, query) -> None:
        self._workbench_call(self.server.workbench.preferences)
        return

    def _get_box_status(self, path, query) -> None:
        try:
            limit = int((query.get("limit") or ["20"])[0])
        except ValueError:
            limit = 20
        self._workbench_call(lambda: box_api.box_status(self.server.cfg, limit=limit))
        return

    def _get_workbench_standing_grants(self, path, query) -> None:
        self._workbench_call(
            lambda: outward_api.list_standing_grants(self.server.workbench)
        )
        return

    def _get_workbench_outward_approvals(self, path, query) -> None:
        self._workbench_call(
            lambda: outward_api.list_outward_approvals(self.server.workbench)
        )
        return

    def _get_workbench_events(self, path, query) -> None:
        self._workbench_events(query)
        return

    def _get_security_audit_verify(self, path, query) -> None:
        try:
            limit = int((query.get("limit") or ["25"])[0])
        except ValueError:
            limit = 25
        self._workbench_call(lambda: security_api.audit_status(limit=limit))
        return

    def _get_workbench_providers(self, path, query) -> None:
        self._workbench_call(lambda: security_api.providers_status_payload(self.server.cfg))
        return

def _everywhere_status(exc: EverywhereError) -> int:
    message = str(exc).lower()
    if "journal" in message:
        return 409
    if "unknown add-on" in message or "is gone" in message:
        return 404
    return 400
