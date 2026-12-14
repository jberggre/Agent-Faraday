"""Project script, custom jobs, usage/system checks, and chat thread methods for the workbench service."""

from __future__ import annotations

import contextlib
import json
import shutil
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .errors import WorkbenchError
from .workspaces import WorkspaceError


class _JobsChatsMixin:
    """Project scripts, custom jobs, usage/system checks, and chats on WorkbenchService."""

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

    def _scripts_file(self, root: Path) -> Path:
        return root / ".faraday" / "scripts.json"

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
        from faraday_ops.workbench import jobs_store

        return jobs_store.jobs_file(self.cfg)

    def _load_jobs_doc(self, *, strict: bool = False) -> dict[str, Any]:
        from faraday_ops.workbench import jobs_store

        return jobs_store.load(self.cfg, strict=strict)

    def _save_jobs_doc(self, doc: dict[str, Any]) -> None:
        from faraday_ops.workbench import jobs_store

        jobs_store.save(self.cfg, doc)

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
        doc = self._load_jobs_doc(strict=True)
        target_list = "day_jobs" if job["kind"] == "day" else "side_jobs"
        doc[target_list].insert(0, job)
        self._save_jobs_doc(doc)
        return {"ok": True, "job": job, **doc}

    def usage_hub(self) -> dict[str, Any]:
        """Dashboard -> Usage: free sources read now, paid checks only as last kept. Never asks a provider."""
        from . import usage_hub

        return usage_hub.snapshot(self.cfg)

    def usage_check(self) -> dict[str, Any]:
        """Dashboard -> Usage -> Check now: every connected provider's usage page, once. No tokens spent."""
        from . import usage_hub

        return usage_hub.check_now(self.cfg)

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
        doc = self._load_jobs_doc(strict=True)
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
        project_path = str(body.get("project") or "").strip()
        if project_path:
            listed = {r["path"] for r in self.store.list_projects()}
            if project_path not in listed:
                raise WorkbenchError(404, "project_not_found", "choose one of your projects")
        chat_id = uuid.uuid4().hex[:16]
        self.store.add_chat(chat_id, title=title, project=project_path)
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
