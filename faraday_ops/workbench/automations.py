"""Owner-editable systemd automation declarations.

The declaration stays canonical in `~/.faraday/daemons.json`; this service only
edits a valid declaration and then asks `units.apply` to render it. Commands,
working directories and environment values are not editable here, and no
request can supply an argv or a shell. Every apply is previewed, single-use and
requires the exact confirmation phrase.
"""

from __future__ import annotations

import difflib
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .. import paths, units
from .errors import WorkbenchError

CONFIRM_APPLY = "APPLY AUTOMATIONS"
AUTOMATION_TTL_S = 90.0
CALENDAR_TIERS = ("daily_light", "weekly_heavy", "cron")
EDITABLE_FIELDS = {"name", "description", "enabled", "cadence", "model"}
MAX_HISTORY = 50
PROTECTED_NAMES = frozenset({"control", "site"})

Runner = Callable[[list[str]], subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class PendingAutomation:
    preview_id: str
    name: str
    specs: tuple[units.DaemonSpec, ...]
    old_digest: str
    new_text: str
    diff: str
    next_run: str | None
    created: float
    expires: float


class AutomationService:
    def __init__(
        self,
        *,
        daemons_path: str | os.PathLike[str] | None = None,
        unit_dir: str | os.PathLike[str] | None = None,
        user_dir: str | os.PathLike[str] | None = None,
        runner: Runner | None = None,
        analyze_runner: Runner | None = None,
        journal_runner: Runner | None = None,
        audit_path: str | os.PathLike[str] | None = None,
        ttl_s: float = AUTOMATION_TTL_S,
        clock: Callable[[], float] = time.monotonic,
        cfg: dict[str, Any] | None = None,
    ) -> None:
        self.daemons_path = (
            Path(daemons_path).expanduser() if daemons_path else paths.daemons_file()
        )
        self.unit_dir = Path(unit_dir).expanduser() if unit_dir else None
        self.user_dir = Path(user_dir).expanduser() if user_dir else None
        self._runner = runner
        self._analyze_runner = analyze_runner or self._default_analyze
        self._journal_runner = journal_runner or self._default_runner
        self._audit_path = Path(audit_path).expanduser() if audit_path else None
        self._clock = clock
        self.ttl_s = max(10.0, float(ttl_s))
        self._pending: dict[str, PendingAutomation] = {}
        self._lock = threading.Lock()
        self.cfg = cfg

    # -- read ------------------------------------------------------------
    def list(self) -> dict[str, Any]:
        specs = self._load()
        rows = self._rows(specs)
        return {
            "ok": True,
            "at": datetime.now(UTC).isoformat(),
            "confirm": CONFIRM_APPLY,
            "cadence_options": list(units.CADENCES),
            "rows": rows,
        }

    def validate(self, body: dict[str, Any]) -> dict[str, Any]:
        _, current, new_spec = self._candidate(body)
        next_run, warnings = self._check_calendar(new_spec)
        return {
            "ok": True,
            "automation": self._safe_spec(new_spec),
            "changes": self._changes(current, new_spec),
            "next_run": next_run,
            "warnings": warnings,
        }

    def history(self, name: str, limit: int = 20) -> dict[str, Any]:
        specs = self._load()
        spec = units.find(specs, str(name).strip())
        if spec is None:
            raise WorkbenchError(
                404, "unknown_automation", f"unknown automation {name!r}"
            )
        capped = max(1, min(MAX_HISTORY, int(limit)))
        argv = [
            "journalctl",
            "--user",
            "--unit",
            f"{spec.unit}.service",
            "--lines",
            str(capped),
            "--no-pager",
            "--output=json",
        ]
        try:
            result = self._journal_runner(argv)
        except (OSError, subprocess.SubprocessError) as exc:
            return {
                "ok": True,
                "available": False,
                "name": spec.name,
                "unit": f"{spec.unit}.service",
                "detail": f"journal unavailable: {exc}",
                "entries": [],
            }
        if result.returncode != 0:
            return {
                "ok": True,
                "available": False,
                "name": spec.name,
                "unit": f"{spec.unit}.service",
                "detail": (
                    result.stderr or result.stdout or "journalctl failed"
                ).strip(),
                "entries": [],
            }
        entries: list[dict[str, Any]] = []
        malformed = 0
        for line in (result.stdout or "").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                malformed += 1
                continue
            if not isinstance(row, dict):
                malformed += 1
                continue
            entries.append(
                {
                    "at": self._journal_time(row.get("__REALTIME_TIMESTAMP")),
                    "message": self._redact_values(
                        self._journal_message(row.get("MESSAGE")), spec
                    ),
                    "priority": row.get("PRIORITY"),
                    "invocation": row.get("_SYSTEMD_INVOCATION_ID"),
                }
            )
        return {
            "ok": True,
            "available": True,
            "name": spec.name,
            "unit": f"{spec.unit}.service",
            "entries": entries,
            "malformed": malformed,
        }

    # -- write -----------------------------------------------------------
    def preview(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        old_raw = self._raw()
        old_specs, current, new_spec = self._candidate(body)
        new_specs = units.upsert(old_specs, new_spec)
        new_text = units.document_text(new_specs)
        if new_text == old_raw:
            raise WorkbenchError(
                400, "no_changes", "the declaration already matches this preview"
            )
        next_run, warnings = self._check_calendar(new_spec)
        diff = self._declaration_diff(
            self._redacted_document(old_specs), self._redacted_document(new_specs)
        )
        unit_diffs = self._unit_diffs(old_specs, new_specs)
        if unit_diffs:
            diff = f"{diff}\n{unit_diffs}".strip() + "\n"
        preview_id = secrets.token_urlsafe(12)
        now = self._clock()
        with self._lock:
            self._prune(now)
            self._pending[preview_id] = PendingAutomation(
                preview_id=preview_id,
                name=new_spec.name,
                specs=tuple(new_specs),
                old_digest=hashlib.sha256(old_raw.encode("utf-8")).hexdigest(),
                new_text=new_text,
                diff=diff,
                next_run=next_run,
                created=now,
                expires=now + self.ttl_s,
            )
        audit_error = self._audit(
            {
                "at": datetime.now(UTC).isoformat(),
                "action": "automation.preview",
                "name": new_spec.name,
                "preview_id": preview_id,
                "status": "previewed",
            }
        )
        if audit_error:
            with self._lock:
                self._pending.pop(preview_id, None)
            raise WorkbenchError(
                500,
                "audit_unavailable",
                f"audit unavailable; preview refused: {audit_error}",
            )
        return {
            "ok": True,
            "preview_id": preview_id,
            "name": new_spec.name,
            "confirm": CONFIRM_APPLY,
            "expires_at": (
                datetime.now(UTC) + timedelta(seconds=self.ttl_s)
            ).isoformat(),
            "automation": self._safe_spec(new_spec),
            "changes": self._changes(current, new_spec),
            "next_run": next_run,
            "warnings": warnings,
            "diff": diff,
        }

    def apply(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        preview_id = str(body.get("preview_id") or "").strip()
        confirm = str(body.get("confirm") or "").strip()
        now = self._clock()
        with self._lock:
            pending = self._pending.pop(preview_id, None)
        if pending is None:
            self._audit_rejected(
                "automation.apply", preview_id, "preview not found or already used"
            )
            raise WorkbenchError(
                404, "preview_not_found", "preview not found or already used"
            )
        if now > pending.expires:
            self._audit_rejected(
                "automation.apply", preview_id, "preview expired", pending.name
            )
            raise WorkbenchError(
                410, "preview_expired", "preview expired; make a new one"
            )
        if not hmac.compare_digest(confirm, CONFIRM_APPLY):
            self._audit_rejected(
                "automation.apply", preview_id, "confirmation mismatch", pending.name
            )
            raise WorkbenchError(
                403, "confirmation_mismatch", f"type {CONFIRM_APPLY} exactly to apply"
            )
        try:
            current_raw = self._raw()
        except WorkbenchError:
            current_raw = ""
        digest = hashlib.sha256(current_raw.encode("utf-8")).hexdigest()
        if digest != pending.old_digest:
            self._audit_rejected(
                "automation.apply", preview_id, "declaration changed", pending.name
            )
            raise WorkbenchError(
                409,
                "declaration_changed",
                "daemons.json changed after this preview; make a new preview",
            )
        started = self._audit(
            {
                "at": datetime.now(UTC).isoformat(),
                "action": "automation.apply",
                "name": pending.name,
                "preview_id": preview_id,
                "status": "started",
            }
        )
        if started:
            raise WorkbenchError(
                500, "audit_unavailable", f"audit unavailable; apply refused: {started}"
            )
        try:
            units.save(pending.specs, self.daemons_path)
            report = units.apply(
                pending.specs,
                unit_dir=self.unit_dir,
                user_dir=self.user_dir,
                runner=self._runner,
                only={pending.name},
            )
        except Exception as exc:
            self._audit(
                {
                    "at": datetime.now(UTC).isoformat(),
                    "action": "automation.apply",
                    "name": pending.name,
                    "preview_id": preview_id,
                    "status": "failed",
                    "detail": str(exc)[:3000],
                }
            )
            raise WorkbenchError(
                502,
                "apply_failed",
                f"declaration saved but units.apply failed: {type(exc).__name__}: {exc}",
            ) from exc
        report_dict = report.as_dict()
        next_run: str | None = None
        try:
            runtime = units.runtime(pending.specs, runner=self._runner, cache_s=0)
            next_run = next(
                (
                    row.get("next_run")
                    for row in runtime
                    if row.get("name") == pending.name
                ),
                None,
            )
        except Exception:  # noqa: BLE001 - the apply report is still the durable result
            next_run = pending.next_run
        status = "ok" if not report.failed else "failed"
        self._audit(
            {
                "at": datetime.now(UTC).isoformat(),
                "action": "automation.apply",
                "name": pending.name,
                "preview_id": preview_id,
                "status": status,
                "written": report_dict["written"],
                "failed": report_dict["failed"],
            }
        )
        return {
            "ok": True,
            "name": pending.name,
            "applied": True,
            "report": report_dict,
            "next_run": next_run,
        }

    def run_now(self, name: str) -> dict[str, Any]:
        specs = self._load()
        spec = units.find(specs, str(name).strip())
        if spec is None:
            raise WorkbenchError(
                404, "unknown_automation", f"unknown automation {name!r}"
            )
        if spec.cadence.tier == "continuous":
            raise WorkbenchError(
                400, "not_scheduled", "continuous daemons are not run-now automations"
            )
        if not spec.enabled:
            raise WorkbenchError(
                409, "automation_disabled", "enable the declaration before running it"
            )
        unit = f"{spec.unit}.service"
        started = self._audit(
            {
                "at": datetime.now(UTC).isoformat(),
                "action": "automation.run_now",
                "name": spec.name,
                "unit": unit,
                "status": "started",
            }
        )
        if started:
            raise WorkbenchError(
                500, "audit_unavailable", f"audit unavailable; run refused: {started}"
            )
        argv = [*units.systemctl_command(), "start", unit]
        try:
            result = (self._runner or units._default_runner)(argv)
        except (OSError, subprocess.SubprocessError) as exc:
            self._audit(
                {
                    "at": datetime.now(UTC).isoformat(),
                    "action": "automation.run_now",
                    "name": spec.name,
                    "unit": unit,
                    "status": "failed",
                    "detail": str(exc)[:3000],
                }
            )
            raise WorkbenchError(
                502, "run_failed", f"{type(exc).__name__}: {exc}"
            ) from exc
        output = self._redact_values(
            ((result.stdout or "") + (result.stderr or "")).strip()[-4000:], spec
        )
        success = result.returncode == 0
        self._audit(
            {
                "at": datetime.now(UTC).isoformat(),
                "action": "automation.run_now",
                "name": spec.name,
                "unit": unit,
                "status": "ok" if success else "failed",
                "returncode": result.returncode,
                "output": output,
            }
        )
        return {
            "ok": True,
            "name": spec.name,
            "unit": unit,
            "success": success,
            "returncode": result.returncode,
            "output": output,
        }

    # -- internals -------------------------------------------------------
    def _load(self) -> list[units.DaemonSpec]:
        try:
            return units.load(self.daemons_path)
        except units.UnitError as exc:
            raise WorkbenchError(400, "invalid_declaration", str(exc)) from exc

    def _raw(self) -> str:
        try:
            return self.daemons_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""
        except OSError as exc:
            raise WorkbenchError(
                400, "declaration_unreadable", f"cannot read {self.daemons_path}: {exc}"
            ) from exc

    def _candidate(
        self, body: dict[str, Any]
    ) -> tuple[list[units.DaemonSpec], units.DaemonSpec, units.DaemonSpec]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        unknown = sorted(set(body) - EDITABLE_FIELDS)
        if unknown:
            raise WorkbenchError(
                400,
                "field_not_editable",
                f"only description, enabled, cadence and model are editable; refused: {', '.join(unknown)}",
            )
        name = str(body.get("name") or "").strip()
        if not name:
            raise WorkbenchError(400, "missing_name", "name is required")
        if name in PROTECTED_NAMES:
            raise WorkbenchError(
                400,
                "protected_automation",
                f"{name} is the App or its site; restart it from a terminal",
            )
        specs = self._load()
        current = units.find(specs, name)
        if current is None:
            raise WorkbenchError(
                404, "unknown_automation", f"unknown automation {name!r}"
            )
        payload = current.as_dict()
        if "description" in body:
            if not isinstance(body["description"], str):
                raise WorkbenchError(
                    400, "invalid_description", "description must be a string"
                )
            payload["description"] = body["description"]
        if "enabled" in body:
            if not isinstance(body["enabled"], bool):
                raise WorkbenchError(
                    400, "invalid_enabled", "enabled must be a boolean"
                )
            payload["enabled"] = body["enabled"]
        if "cadence" in body:
            if not isinstance(body["cadence"], dict):
                raise WorkbenchError(
                    400, "invalid_cadence", "cadence must be an object"
                )
            payload["cadence"] = body["cadence"]
        if "model" in body:
            model_raw = body["model"]
            if not isinstance(model_raw, str):
                raise WorkbenchError(
                    400, "invalid_model", f"model must be a string; got {type(model_raw).__name__}"
                )
            model_val = model_raw.strip()
            # "" means default (routing decides)
            if model_val:
                # Validate against catalogue
                if self.cfg is not None:
                    from . import catalogue as catalogue_mod

                    cat = catalogue_mod.catalogue(self.cfg, probe=False)
                    valid_models: set[str] = set()
                    for provider in cat.get("providers", []):
                        for m in provider.get("models", []):
                            valid_models.add(str(m.get("model") or ""))
                            valid_models.add(str(m.get("id") or ""))
                    if model_val not in valid_models:
                        raise WorkbenchError(
                            400,
                            "invalid_model",
                            f"{model_val!r} is not a known model; must be one of the catalogue models",
                        )
            payload["model"] = model_val
        try:
            new_spec = units.parse_daemon(payload)
        except units.UnitError as exc:
            raise WorkbenchError(400, "invalid_cadence", str(exc)) from exc
        if new_spec.name != current.name:
            raise WorkbenchError(
                400, "invalid_name", "the automation name cannot be changed here"
            )
        return specs, current, new_spec

    def _check_calendar(self, spec: units.DaemonSpec) -> tuple[str | None, list[str]]:
        if spec.cadence.tier not in CALENDAR_TIERS:
            return None, []
        expression = units.calendar_expression(spec)
        argv = ["systemd-analyze", "calendar", "--iterations=1", expression]
        try:
            result = self._analyze_runner(argv)
        except FileNotFoundError as exc:
            raise WorkbenchError(
                503,
                "calendar_check_unavailable",
                "systemd-analyze is not installed; calendar changes are refused",
            ) from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorkbenchError(
                503,
                "calendar_check_failed",
                f"systemd-analyze could not run: {type(exc).__name__}: {exc}",
            ) from exc
        if result.returncode != 0:
            detail = (
                result.stderr or result.stdout or "invalid calendar expression"
            ).strip()
            raise WorkbenchError(400, "invalid_calendar", detail[:2000])
        output = result.stdout or ""
        for line in output.splitlines():
            if "Next elapse:" in line:
                return line.split("Next elapse:", 1)[1].strip() or None, []
        return None, [
            "systemd-analyze accepted the calendar but reported no next elapse"
        ]

    def _rows(self, specs: list[units.DaemonSpec]) -> list[dict[str, Any]]:
        runtime: dict[str, dict[str, Any]] = {}
        if specs:
            try:
                runtime = {
                    str(row.get("name")): row
                    for row in units.runtime(specs, runner=self._runner, cache_s=2.0)
                }
            except Exception as exc:  # noqa: BLE001 - the declaration is still readable
                runtime = {
                    spec.name: {"detail": f"systemctl unavailable: {exc}"}
                    for spec in specs
                }
        return [
            {
                **self._safe_spec(spec),
                "runtime": runtime.get(spec.name)
                or {"active": "unknown", "detail": "not reported"},
                "next_run": (runtime.get(spec.name) or {}).get("next_run"),
            }
            for spec in specs
        ]

    @staticmethod
    def _safe_spec(spec: units.DaemonSpec) -> dict[str, Any]:
        return {
            "name": spec.name,
            "unit": spec.unit,
            "description": spec.description,
            "enabled": spec.enabled,
            "cadence": spec.cadence.as_dict(),
            "model": spec.model,
            "approval": spec.approval,
            "gpu_policy": spec.gpu_policy,
            "timeout_s": spec.timeout_s,
            "env_keys": sorted(spec.env),
        }

    @staticmethod
    def _changes(current: units.DaemonSpec, new: units.DaemonSpec) -> dict[str, Any]:
        before = AutomationService._safe_spec(current)
        after = AutomationService._safe_spec(new)
        return {
            key: {"before": before.get(key), "after": after.get(key)}
            for key in ("description", "enabled", "cadence", "model")
            if before.get(key) != after.get(key)
        }

    @staticmethod
    def _redacted_document(specs: list[units.DaemonSpec]) -> str:
        redacted = [
            replace(spec, env={name: "<redacted>" for name in spec.env})
            for spec in specs
        ]
        return units.document_text(redacted)

    @staticmethod
    def _redact_unit(body: str) -> str:
        return re.sub(r"(?m)^(Environment=)(?!FARADAY_MODEL=)([^=\n]+)=.*$", r"\1\2=<redacted>", body)

    @staticmethod
    def _redact_values(text: str, spec: units.DaemonSpec) -> str:
        for value in spec.env.values():
            if value:
                text = text.replace(value, "<redacted>")
        return text

    @staticmethod
    def _declaration_diff(old: str, new: str) -> str:
        return (
            "\n".join(
                difflib.unified_diff(
                    old.splitlines(),
                    new.splitlines(),
                    fromfile="daemons.json",
                    tofile="daemons.json",
                    lineterm="",
                )
            )
            + "\n"
        )

    @classmethod
    def _unit_diffs(
        cls, old_specs: list[units.DaemonSpec], new_specs: list[units.DaemonSpec]
    ) -> str:
        try:
            before = units.expected_files(old_specs)
            after = units.expected_files(new_specs)
        except units.UnitError as exc:
            raise WorkbenchError(400, "render_failed", str(exc)) from exc
        chunks: list[str] = []
        for name in sorted(set(before) | set(after)):
            old_body = cls._redact_unit(before.get(name, ""))
            new_body = cls._redact_unit(after.get(name, ""))
            if old_body == new_body:
                continue
            chunks.append(
                "\n".join(
                    difflib.unified_diff(
                        old_body.splitlines(),
                        new_body.splitlines(),
                        fromfile=name,
                        tofile=name,
                        lineterm="",
                    )
                )
            )
        return "\n".join(chunk for chunk in chunks if chunk)

    def _audit(self, record: dict[str, Any]) -> str:
        path = self._audit_path or paths.control_audit_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, sort_keys=True) + "\n")
            os.chmod(path, 0o600)
        except OSError as exc:
            return str(exc)
        return ""

    def _audit_rejected(
        self, action: str, preview_id: str, detail: str, name: str = ""
    ) -> None:
        self._audit(
            {
                "at": datetime.now(UTC).isoformat(),
                "action": action,
                "name": name,
                "preview_id": preview_id[:80],
                "status": "rejected",
                "detail": detail,
            }
        )

    def _prune(self, now: float) -> None:
        for preview_id, pending in list(self._pending.items()):
            if now > pending.expires:
                self._pending.pop(preview_id, None)

    @staticmethod
    def _journal_time(raw: Any) -> str:
        try:
            stamp = int(str(raw)) / 1_000_000
        except (TypeError, ValueError):
            return ""
        try:
            return datetime.fromtimestamp(stamp, UTC).isoformat()
        except (OverflowError, OSError, ValueError):
            return ""

    @staticmethod
    def _journal_message(raw: Any) -> str:
        if isinstance(raw, list):
            try:
                return bytes(int(item) for item in raw).decode("utf-8", "replace")
            except (TypeError, ValueError):
                return ""
        if isinstance(raw, bytes):
            return raw.decode("utf-8", "replace")
        return str(raw or "")[:4000]

    @staticmethod
    def _default_analyze(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
            check=False,
        )

    @staticmethod
    def _default_runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
            check=False,
        )
