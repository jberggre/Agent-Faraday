"""Allowlisted owner actions with preview, typed confirmation, and an audit.

There is no generic command endpoint here. The browser may ask only for one of
the named actions below; the server owns the argv and runs it without a shell.
Preview creates a one-use, expiring approval. Execute requires the exact phrase
the preview showed, which is the second factor for a restart that drops the
admin connection.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .. import config as config_mod
from .. import paths

ACTION_TTL_S = 60.0


class ActionError(RuntimeError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class ActionSpec:
    id: str
    title: str
    summary: str
    confirm: str
    argv: tuple[str, ...]
    timeout_s: float = 30.0
    deferred: bool = False
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class PendingAction:
    preview_id: str
    action_id: str
    created: float
    expires: float


def _specs(cfg: dict[str, Any]) -> dict[str, ActionSpec]:
    site = config_mod.get(cfg, "operator", "site", default={}) or {}
    tunnel = config_mod.get(cfg, "operator", "tunnel", default={}) or {}
    site_unit = str(site.get("unit") or "faraday-site.service")
    tunnel_unit = str(tunnel.get("unit") or "faraday-tunnel.service")
    return {
        "site.restart": ActionSpec(
            id="site.restart",
            title=f"Restart the {config_mod.SITE_LABEL}",
            summary=f"Restart {site_unit}. The admin page will disconnect briefly.",
            confirm="RESTART SITE",
            argv=("systemctl", "--user", "restart", site_unit),
            timeout_s=45.0,
            deferred=True,
            warnings=("The page will lose its connection while Node comes back.",),
        ),
        "tunnel.restart": ActionSpec(
            id="tunnel.restart",
            title="Restart the public tunnel",
            summary=f"Restart {tunnel_unit}; the public URL may be unavailable for a few seconds.",
            confirm="RESTART TUNNEL",
            argv=("systemctl", "--user", "restart", tunnel_unit),
            timeout_s=45.0,
            warnings=("Remote visitors may see a brief connection error.",),
        ),
        "watchdog.run": ActionSpec(
            id="watchdog.run",
            title="Run one watchdog tick",
            summary="Run faraday-watchdog.service, the same unit and secrets file as the timer.",
            confirm="RUN WATCHDOG",
            argv=("systemctl", "--user", "start", "--wait", "faraday-watchdog.service"),
            timeout_s=120.0,
            warnings=("It can restart the site or send a Telegram alert if a check fails.", "The timer may also start this unit; systemd serializes the run."),
        ),
    }


class ActionManager:
    def __init__(
        self,
        cfg: dict[str, Any],
        *,
        runner: Callable[[ActionSpec], dict[str, Any]] | None = None,
        audit_path: str | os.PathLike[str] | None = None,
        clock: Callable[[], float] = time.monotonic,
        ttl_s: float = ACTION_TTL_S,
    ) -> None:
        self.cfg = cfg
        self.specs = _specs(cfg)
        self._runner = runner or self._run_spec
        self._audit_path = Path(audit_path).expanduser() if audit_path else None
        self._clock = clock
        self.ttl_s = max(10.0, float(ttl_s))
        self._pending: dict[str, PendingAction] = {}
        self._lock = threading.Lock()

    def preview(self, body: dict[str, Any]) -> dict[str, Any]:
        action_id = str(body.get("action") or "").strip()
        spec = self.specs.get(action_id)
        if spec is None:
            self._audit(
                {
                    "at": datetime.now(UTC).isoformat(),
                    "action": action_id[:80],
                    "status": "rejected",
                    "detail": "unknown action",
                }
            )
            raise ActionError(404, f"unknown action {action_id!r}")
        preview_id = secrets.token_urlsafe(12)
        now = self._clock()
        with self._lock:
            self._prune(now)
            self._pending[preview_id] = PendingAction(
                preview_id=preview_id,
                action_id=action_id,
                created=now,
                expires=now + self.ttl_s,
            )
        audit_error = self._audit(
            {
                "at": datetime.now(UTC).isoformat(),
                "action": action_id,
                "preview_id": preview_id,
                "status": "previewed",
            }
        )
        if audit_error:
            with self._lock:
                self._pending.pop(preview_id, None)
            raise ActionError(500, f"audit unavailable; preview refused: {audit_error}")
        return {
            "ok": True,
            "preview_id": preview_id,
            "action": spec.id,
            "title": spec.title,
            "summary": spec.summary,
            "confirm": spec.confirm,
            "warnings": list(spec.warnings),
            "expires_at": (datetime.now(UTC) + timedelta(seconds=self.ttl_s)).isoformat(),
        }

    def execute(self, body: dict[str, Any]) -> dict[str, Any]:
        preview_id = str(body.get("preview_id") or "").strip()
        confirm = str(body.get("confirm") or "").strip()
        now = self._clock()
        with self._lock:
            pending = self._pending.pop(preview_id, None)
        if pending is None:
            self._audit(
                {
                    "at": datetime.now(UTC).isoformat(),
                    "action": "unknown",
                    "preview_id": preview_id[:80],
                    "status": "rejected",
                    "detail": "preview not found or already used",
                }
            )
            raise ActionError(404, "preview not found or already used")
        if now > pending.expires:
            self._audit(
                {
                    "at": datetime.now(UTC).isoformat(),
                    "action": pending.action_id,
                    "preview_id": preview_id,
                    "status": "expired",
                }
            )
            raise ActionError(410, "preview expired; make a new one")
        spec = self.specs.get(pending.action_id)
        if spec is None:
            raise ActionError(404, f"unknown action {pending.action_id!r}")
        if not hmac.compare_digest(confirm, spec.confirm):
            self._audit(
                {
                    "at": datetime.now(UTC).isoformat(),
                    "action": spec.id,
                    "preview_id": preview_id,
                    "status": "denied",
                    "detail": "confirmation mismatch",
                }
            )
            raise ActionError(403, f"type {spec.confirm} exactly to run this action")

        if spec.deferred:
            audit_error = self._audit(
                {
                    "at": datetime.now(UTC).isoformat(),
                    "action": spec.id,
                    "preview_id": preview_id,
                    "status": "scheduled",
                }
            )
            if audit_error:
                raise ActionError(
                    500,
                    f"audit unavailable; action not scheduled: {audit_error}",
                )
            timer = threading.Timer(0.4, self._run_deferred, args=(spec, preview_id))
            timer.daemon = True
            timer.start()
            return {
                "ok": True,
                "deferred": True,
                "action": spec.id,
                "message": "Scheduled. The page may disconnect while the service restarts.",
            }

        return self._run_and_audit(spec, preview_id)

    # -- internals ------------------------------------------------------
    def _run_deferred(self, spec: ActionSpec, preview_id: str) -> None:
        self._run_and_audit(spec, preview_id)

    def _run_and_audit(self, spec: ActionSpec, preview_id: str) -> dict[str, Any]:
        at = datetime.now(UTC).isoformat()
        start_error = self._audit(
            {
                "at": at,
                "action": spec.id,
                "preview_id": preview_id,
                "status": "started",
            }
        )
        if start_error:
            return {
                "ok": False,
                "deferred": False,
                "action": spec.id,
                "at": at,
                "error": f"audit unavailable; action not run: {start_error}",
                "audit_error": start_error,
            }
        try:
            result = self._runner(spec)
        except Exception as exc:  # noqa: BLE001 - report the failed action, then audit it
            result = {
                "ok": False,
                "returncode": None,
                "output": f"{type(exc).__name__}: {exc}",
            }
        audit = {
            "at": at,
            "action": spec.id,
            "preview_id": preview_id,
            "status": "ok" if result.get("ok") else "failed",
            "returncode": result.get("returncode"),
            "output": str(result.get("output") or "")[-3000:],
        }
        audit_error = self._audit(audit)
        return {
            "ok": bool(result.get("ok")) and not audit_error,
            "deferred": False,
            "action": spec.id,
            "returncode": result.get("returncode"),
            "output": str(result.get("output") or ""),
            "at": at,
            **({"audit_error": audit_error} if audit_error else {}),
        }

    def _run_spec(self, spec: ActionSpec) -> dict[str, Any]:
        completed = subprocess.run(
            list(spec.argv),
            capture_output=True,
            text=True,
            timeout=spec.timeout_s,
            stdin=subprocess.DEVNULL,
            check=False,
        )
        output = (completed.stdout or "") + (completed.stderr or "")
        return {
            "ok": completed.returncode == 0,
            "returncode": completed.returncode,
            "output": output.strip(),
        }

    def _audit(self, record: dict[str, Any]) -> str:
        path = self._audit_path or paths.control_audit_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, sort_keys=True) + "\n")
            # The audit is a private record even when an older run left a
            # permissive file behind. Always enforce the mode, not only on create.
            os.chmod(path, 0o600)
        except OSError as exc:
            return str(exc)
        return ""

    def _prune(self, now: float) -> None:
        for preview_id, pending in list(self._pending.items()):
            if now > pending.expires:
                self._pending.pop(preview_id, None)