"""Apply-team: preview then apply a team edit draft as a service.

``TeamService`` builds the team tree, validates a draft through
:func:`team_edit.preview`, stores the result under a random ``preview_id``,
and applies it only after the owner confirms with ``"APPLY TEAM"``.  It
records a customization revision so that :meth:`CustomizationService.revisions`
and revert work as expected.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import os
import secrets
import stat
import tempfile
import threading
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover - pinned dependency
    yaml = None

from ..offload import helper_states
from .errors import WorkbenchError
from .team_edit import TeamEditError, preview as team_edit_preview

CONFIRM_APPLY_TEAM = "APPLY TEAM"


class TeamService:
    """Preview-and-apply a team edit draft."""

    def __init__(
        self,
        cfg: dict[str, Any],
        customization: Any,  # CustomizationService
        *,
        config_path: str | os.PathLike[str],
    ) -> None:
        self.cfg = cfg
        self.customization = customization
        self.config_path = Path(config_path).expanduser()
        self._pending: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ helpers

    def _build_tree(self) -> dict[str, Any]:
        roster_data = self.customization.roster()
        agents_map: dict[str, Any] = {}
        for agent in roster_data["agents"]:
            agents_map[agent["name"]] = agent
        seats_cfg = self.cfg.get("seats", {})
        from ..offload import helper_states

        helpers = helper_states(self.cfg)
        from .team_tree import build as team_tree_build

        return team_tree_build(agents_map, seats_cfg, helpers, self.cfg.get("images"))

    def _build_catalogue(self) -> list[str]:
        provs = self.catalogue_providers()
        return [m["model"] for p in provs for m in p["models"]]

    def catalogue_providers(self):
        from .catalogue import catalogue as wb_catalogue

        return wb_catalogue(self.cfg, probe=False)["providers"]

    def _build_chat_providers(self) -> list[str]:
        return list(self.cfg["seats"]["chat_providers"])

    def _build_chat_models(self) -> dict[str, str]:
        providers = self.cfg["seats"]["chat_providers"]
        return {name: str(spec.get("model", "")) for name, spec in providers.items() if isinstance(spec, dict)}

    # -------------------------------------------------------------- preview / apply

    def preview(self, body: dict[str, Any]) -> dict[str, Any]:
        tree = self._build_tree()
        catalogue_list = self._build_catalogue()
        chat_providers = self._build_chat_providers()

        agents_text = self.customization._read_roster_text()
        config_text = self.config_path.read_text(encoding="utf-8")

        try:
            result = team_edit_preview(
                body,
                agents_text=agents_text,
                config_text=config_text,
                tree=tree,
                catalogue=catalogue_list,
                chat_providers=chat_providers,
                chat_models=self._build_chat_models(),
                helpers=helper_states(self.cfg),
                skills_dir=str(self.customization.skills_dir),
                image_providers=list(self.cfg.get("images", {}).get("providers", {}).keys()),
            )
        except TeamEditError as exc:
            raise WorkbenchError(400, "team_refused", str(exc)) from exc

        lint_info = result.get("lint", {})
        if not lint_info.get("ok", True):
            problems = lint_info.get("problems", [])
            raise WorkbenchError(
                400, "team_lint_failed", " · ".join(problems)
            )

        preview_id = secrets.token_urlsafe(12)
        agents_sha = hashlib.sha256(agents_text.encode("utf-8")).hexdigest()
        config_sha = hashlib.sha256(config_text.encode("utf-8")).hexdigest()

        with self._lock:
            self._pending[preview_id] = {
                "new_agents": result["agents_text"],
                "new_config": result["config_text"],
                "agents_diff": result["agents_diff"],
                "config_diff": result["config_diff"],
                "skill_files": result["skill_files"],
                "lint": lint_info,
                "restart_needed": result["restart_needed"],
                "words": result["words"],
                "agents_sha": agents_sha,
                "config_sha": config_sha,
            }

        return {
            "ok": True,
            "preview_id": preview_id,
            "confirm": CONFIRM_APPLY_TEAM,
            "agents_diff": result["agents_diff"],
            "config_diff": result["config_diff"],
            "skill_files": result["skill_files"],
            "lint": lint_info,
            "restart_needed": result["restart_needed"],
            "words": result["words"],
        }

    def apply(self, body: dict[str, Any]) -> dict[str, Any]:
        preview_id = body.get("preview_id", "")
        confirm = body.get("confirm", "")

        if not hmac.compare_digest(confirm, CONFIRM_APPLY_TEAM):
            raise WorkbenchError(
                403,
                "confirmation_mismatch",
                f"type {CONFIRM_APPLY_TEAM} exactly to apply",
            )

        with self._lock:
            pending = self._pending.get(preview_id)

        if pending is None:
            raise WorkbenchError(
                404, "preview_not_found", f"unknown preview {preview_id}"
            )

        # Check files haven't changed since preview.
        current_agents = self.customization._read_roster_text()
        current_config = self.config_path.read_text(encoding="utf-8")

        if (
            hashlib.sha256(current_agents.encode("utf-8")).hexdigest()
            != pending["agents_sha"]
        ):
            raise WorkbenchError(409, "changed", "agents.yaml changed since preview")
        if (
            hashlib.sha256(current_config.encode("utf-8")).hexdigest()
            != pending["config_sha"]
        ):
            raise WorkbenchError(409, "changed", "config.yaml changed since preview")

        # Write skill stub files (only if they do not already exist).
        created_stubs: list[Path] = []
        for sf in pending["skill_files"]:
            rel = Path(sf["path"])
            # Strip the leading "skills/" prefix so we write under skills_dir directly.
            parts = rel.parts
            if len(parts) >= 1 and parts[0] == "skills":
                parts = parts[1:]
            full_path = self.customization.skills_dir / Path(*parts)
            if not full_path.exists():
                full_path.parent.mkdir(parents=True, exist_ok=True)
                full_path.write_text(sf["text"], encoding="utf-8")
                created_stubs.append(full_path)

        revision_id = ""

        try:
            # Apply roster change if agents text changed.
            if pending["agents_diff"]:
                new_agents_text = pending["new_agents"]
                roster_preview = self.customization.preview_roster(new_agents_text)
                roster_result = self.customization.apply_roster(
                    {"preview_id": roster_preview["preview_id"], "confirm": "APPLY ROSTER"}
                )
                revision_id = str(roster_result.get("revision", "") or "")

            # Apply config change if config text changed.
            if pending["config_diff"]:
                new_config = pending["new_config"]
                dir_path = self.config_path.parent
                fd, tmp_path = tempfile.mkstemp(dir=str(dir_path), suffix=".tmp")
                try:
                    os.write(fd, new_config.encode("utf-8"))
                    os.close(fd)
                    # Preserve the original file's mode.
                    os.chmod(tmp_path, stat.S_IMODE(os.stat(self.config_path).st_mode))
                    os.replace(tmp_path, str(self.config_path))
                except BaseException:
                    os.unlink(tmp_path)
                    raise
        except BaseException:
            # Clean up any stub files that were created.
            for stub in created_stubs:
                with contextlib.suppress(OSError):
                    stub.unlink()
            # Also remove empty parent directories left behind.
            for stub in created_stubs:
                parent = stub.parent
                with contextlib.suppress(OSError):
                    while parent != self.customization.skills_dir and parent.is_dir() and not any(parent.iterdir()):
                        parent.rmdir()
                        parent = parent.parent
            raise

        # Clean up pending entry.
        with self._lock:
            self._pending.pop(preview_id, None)

        return {
            "ok": True,
            "applied": True,
            "restart_needed": pending["restart_needed"],
            "words": pending["words"],
            "revision": revision_id,
        }
