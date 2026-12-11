"""Project and team methods for the workbench service, moved out of service.py."""

from __future__ import annotations

import contextlib
import json
import unicodedata
from pathlib import Path
from typing import Any

from .. import offload
from . import context_items as context_items_mod
from . import gitsafe
from . import trust as trust_mod
from .errors import WorkbenchError
from .service_common import _now
from .workspaces import WorkspaceError


class _ProjectsMixin:
    """The project and team methods, moved byte for byte out of WorkbenchService."""
    def project_trust(self, project: Any) -> dict[str, Any]:
        path = self._listed_project(project)
        return {"ok": True, "project": path, **trust_mod.describe(path, self.store)}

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

    def roster_grid(self) -> dict[str, Any]:
        """Every job against every helper, for the Team section's "Helpers by job" tab."""
        from .. import roster as roster_mod
        from .. import router as router_mod

        try:
            grid = roster_mod.grid(self.cfg)
        except (router_mod.RoutingError, offload.OffloadError) as exc:
            raise WorkbenchError(409, "roster_unreadable", str(exc)) from exc
        return {"ok": True, "at": _now(), **grid}

    def roster_save(self, body: dict[str, Any]) -> dict[str, Any]:
        """Set one job's helpers in order, or put it back on Faraday's default."""
        from .. import roster as roster_mod
        from .. import router as router_mod

        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        role = body.get("role")
        if not isinstance(role, str) or not role:
            raise WorkbenchError(400, "invalid_body", "role must be a job name")
        try:
            if body.get("reset") is True:
                result = roster_mod.reset_role(self.cfg, role)
            else:
                helpers = body.get("helpers")
                if not isinstance(helpers, list) or not all(isinstance(item, str) for item in helpers):
                    raise WorkbenchError(400, "invalid_body", "helpers must be a list of helper names")
                result = roster_mod.set_role(self.cfg, role, helpers)
            grid = roster_mod.grid(self.cfg)
        except (router_mod.RoutingError, offload.OffloadError) as exc:
            raise WorkbenchError(400, "invalid_roster", str(exc)) from exc
        return {"ok": True, "at": _now(), "saved": result, **grid}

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
