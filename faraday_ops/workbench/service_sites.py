"""Website overview, page editing, and staging branch methods for the workbench service."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any

from . import site_hub as site_hub_mod
from . import site_labels as site_labels_mod
from . import site_live as site_live_mod
from . import site_stage as site_stage_mod
from .errors import WorkbenchError
from .service_common import _now


class _SitesMixin:
    """Site studio, preview, rename, and staging branch operations on WorkbenchService."""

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
            raise WorkbenchError(
                409,
                "no_staging",
                "Start a staging branch first; edits are not saved to the live site.",
            )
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
        return site_live_mod.build(
            str(serve.get("local_url") or ""),
            name=str(card.get("name") or root.name),
            start_hint=hint,
        )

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
            return site_stage_mod.merge(
                root,
                str((body or {}).get("digest") or ""),
                confirmed=(body or {}).get("confirm") is True,
            )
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
