"""Schema-backed owner settings with preview, revision and revert.

Only the declared fields can be changed. A preview is single-use and expiring;
apply requires the exact phrase from the preview, refuses if the file changed in
the meantime, backs the old bytes up, validates the resulting YAML, and writes
atomically. Revert consumes a revision backup through the same confirmation and
atomic-write path. Raw YAML is exposed as a redacted read-only view, never as a
second editor.
"""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .. import config as config_mod
from .. import fsutil
from .. import paths
from .errors import WorkbenchError
from .store import WorkbenchStore

try:
    import yaml
except ImportError:  # pragma: no cover - pinned dependency
    yaml = None

CONFIRM_APPLY = "APPLY SETTINGS"
CONFIRM_REVERT = "REVERT SETTINGS"
SETTINGS_VERSION = "1.0"
SETTINGS_TTL_S = 90.0
MAX_REVISIONS = 50
SECRET_KEY = re.compile(
    r"(?:^|[._-])(?:secret|token|password|api[_-]?key|private[_-]?key|credential)(?:$|[._-])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SettingField:
    path: str
    label: str
    kind: str
    section: str
    description: str = ""
    minimum: float | None = None
    maximum: float | None = None
    options: tuple[str, ...] = ()
    step: float | None = None

    def as_dict(self) -> dict[str, Any]:
        payload = {
            "path": self.path,
            "label": self.label,
            "type": self.kind,
            "kind": self.kind,
            "section": self.section,
            "description": self.description,
        }
        if self.minimum is not None:
            payload["min"] = self.minimum
        if self.maximum is not None:
            payload["max"] = self.maximum
        if self.options:
            payload["options"] = list(self.options)
        if self.step is not None:
            payload["step"] = self.step
        return payload


SECTIONS = (
    ("models", "Models", "Local model host and per-agent roster tuning."),
    ("routing", "Routing", "Offload order, daily cap and parallel fan-out."),
    ("daemons", "Daemons", "Worker cadence, GPU ceiling and harness budgets."),
    ("hud", "HUD / Nebula", "Persona palette and measured HUD surfaces."),
    ("control", "Control", "Local control API limits."),
    ("workspaces", "Workspaces", "Roots a coding run may resolve inside."),
    (
        "retention",
        "Auto-Prune",
        "Optional workspace cleanup for untouched, inactive project folders.",
    ),
    (
        "usage",
        "Usage monitor",
        "Built-in provider usage checks (no tokens spent) and pacing for paid cloud helpers.",
    ),
    ("safety", "Safety & Purchases", "Hard guardrails, purchase limits (off by default), and outbound content protection."),
)

_FIELDS: list[SettingField] = [
    SettingField(
        "models.local_ollama_host",
        "Ollama host",
        "url",
        "models",
        "HTTP(S) endpoint for local chat.",
    ),
    SettingField(
        "models.local_llama_host",
        "llama.cpp / llama-swap host",
        "url",
        "models",
        "Optional OpenAI-compatible base URL for local llama-server / llama-swap.",
    ),
    SettingField(
        "models.roster.dispatcher.model",
        "Dispatcher model",
        "string",
        "models",
        "Fast front-desk model that classifies and routes incoming requests.",
    ),
    SettingField(
        "models.roster.dispatcher.temperature",
        "Dispatcher temperature",
        "number",
        "models",
        "Controls randomness for routing decisions (lower = more consistent).",
        minimum=0,
        maximum=2,
        step=0.1,
    ),
    SettingField(
        "models.roster.dispatcher.keep_alive",
        "Dispatcher keep-alive",
        "duration",
        "models",
        "How long Ollama keeps the dispatcher loaded in memory (e.g. 24h, 5m).",
    ),
    SettingField(
        "models.roster.dispatcher.context_tokens",
        "Dispatcher context",
        "integer",
        "models",
        "Maximum prompt/context window tokens for the dispatcher.",
        minimum=512,
        maximum=1_000_000,
    ),
    SettingField(
        "models.roster.architect.model",
        "Architect model",
        "string",
        "models",
        "Reasoning model that plans multi-step architecture and reviews work.",
    ),
    SettingField(
        "models.roster.architect.temperature",
        "Architect temperature",
        "number",
        "models",
        "Creativity vs determinism for planning and design (0.0–0.4 recommended).",
        minimum=0,
        maximum=2,
        step=0.1,
    ),
    SettingField(
        "models.roster.architect.keep_alive",
        "Architect keep-alive",
        "duration",
        "models",
        "How long Ollama keeps the architect model loaded in memory.",
    ),
    SettingField(
        "models.roster.architect.context_tokens",
        "Architect context",
        "integer",
        "models",
        "Maximum prompt/context window tokens for architectural planning.",
        minimum=512,
        maximum=1_000_000,
    ),
    SettingField(
        "models.roster.builder.model",
        "Builder model",
        "string",
        "models",
        "Primary coding model that writes, edits, and verifies project files.",
    ),
    SettingField(
        "models.roster.builder.temperature",
        "Builder temperature",
        "number",
        "models",
        "Sampling temperature for code generation.",
        minimum=0,
        maximum=2,
        step=0.1,
    ),
    SettingField(
        "models.roster.builder.keep_alive",
        "Builder keep-alive",
        "duration",
        "models",
        "How long Ollama keeps the builder model loaded in memory.",
    ),
    SettingField(
        "models.roster.builder.context_tokens",
        "Builder context",
        "integer",
        "models",
        "Maximum prompt/context window tokens for code building.",
        minimum=512,
        maximum=1_000_000,
    ),
    SettingField(
        "models.roster.embedder.model",
        "Embedder model",
        "string",
        "models",
        "Embedding model used for local search and memory indexing.",
    ),
    SettingField("offload.enabled", "Offload enabled", "boolean", "routing"),
    SettingField(
        "offload.max_runs_per_day",
        "Offload runs per day",
        "integer",
        "routing",
        minimum=0,
        maximum=1000,
    ),
    SettingField(
        "offload.parallel.max_parallel",
        "Parallel fan-out",
        "integer",
        "routing",
        minimum=1,
        maximum=8,
    ),
    SettingField(
        "offload.chain",
        "Provider order",
        "list",
        "routing",
        "Provider names in preference order.",
    ),
    SettingField(
        "worker.interval",
        "Worker interval",
        "interval",
        "daemons",
        "For example 15min or 30s.",
    ),
    SettingField(
        "worker.max_actions_per_tick",
        "Actions per tick",
        "integer",
        "daemons",
        minimum=1,
        maximum=20,
    ),
    SettingField(
        "worker.max_gpu_c", "GPU ceiling", "integer", "daemons", minimum=0, maximum=100
    ),
    SettingField(
        "accounts.watch_interval_hours",
        "Account check interval (hours)",
        "integer",
        "daemons",
        description="How often the daemon checks connected accounts (read-only, triaged locally).",
        minimum=1,
        maximum=24,
    ),
    SettingField(
        "accounts.quiet_thread_days",
        "Quiet thread alert (days)",
        "integer",
        "daemons",
        description="Flag threads where you sent the last message with no reply for this many days.",
        minimum=1,
        maximum=30,
    ),
    SettingField(
        "brief.morning_time",
        "Morning brief time",
        "string",
        "daemons",
        description="Daily HH:MM time to compile and deliver the unified Morning Brief.",
    ),
    SettingField(
        "harness.mode", "Harness mode", "enum", "daemons", options=("build", "plan")
    ),
    SettingField(
        "harness.perms",
        "Harness permissions",
        "enum",
        "daemons",
        options=("smart", "manual"),
    ),
    SettingField(
        "harness.max_steps",
        "Harness step budget",
        "integer",
        "daemons",
        minimum=1,
        maximum=100,
    ),
    SettingField(
        "harness.runtime_minutes",
        "Harness runtime budget",
        "integer",
        "daemons",
        minimum=1,
        maximum=240,
    ),
    SettingField(
        "personas.nebula.aesthetic.primary_color", "Nebula primary", "color", "hud"
    ),
    SettingField(
        "personas.nebula.aesthetic.secondary_color", "Nebula secondary", "color", "hud"
    ),
    SettingField(
        "personas.sparky.aesthetic.primary_color", "Sparky primary", "color", "hud"
    ),
    SettingField(
        "personas.sparky.aesthetic.secondary_color", "Sparky secondary", "color", "hud"
    ),
    SettingField(
        "hud_evolution.surfaces.workstation", "Workstation surface", "string", "hud"
    ),
    SettingField("hud_evolution.surfaces.kiosk", "Kiosk surface", "string", "hud"),
    SettingField("hud_evolution.surfaces.phone", "Phone surface", "string", "hud"),
    SettingField(
        "control.snapshot_interval_s",
        "Snapshot interval",
        "integer",
        "control",
        minimum=1,
        maximum=60,
    ),
    SettingField(
        "control.max_chat_sessions",
        "Chat sessions",
        "integer",
        "control",
        minimum=1,
        maximum=20,
    ),
    SettingField(
        "control.chat_approval_timeout_s",
        "Approval timeout",
        "integer",
        "control",
        minimum=10,
        maximum=3600,
    ),
    SettingField(
        "control.rate_limit_per_min",
        "Request limit",
        "integer",
        "control",
        minimum=1,
        maximum=10000,
    ),
    SettingField(
        "control.max_body_bytes",
        "Maximum body",
        "integer",
        "control",
        minimum=1024,
        maximum=10 * 1024 * 1024,
    ),
    SettingField(
        "offload.cwd_roots",
        "Coding roots",
        "list",
        "workspaces",
        "Folders Faraday is allowed to read and edit (one full path per line).",
    ),
    SettingField(
        "retention.auto_prune.enabled",
        "Enable Auto-Prune",
        "boolean",
        "retention",
        "Off by default. Periodically removes untouched project folders after expiration. Never prunes active or running websites/apps.",
    ),
    SettingField(
        "retention.auto_prune.expire_days",
        "Expiration (days untouched)",
        "integer",
        "retention",
        "Project folders untouched for this many days become eligible for Auto-Prune.",
        minimum=1,
        maximum=3650,
    ),
    SettingField(
        "retention.auto_prune.schedule",
        "Cleanup schedule",
        "enum",
        "retention",
        "How often Faraday checks for expired, inactive project folders.",
        options=("daily", "weekly", "monthly"),
    ),
    SettingField(
        "safety.purchases.enabled",
        "Allow purchases",
        "boolean",
        "safety",
        description=(
            "Off by default. Turning this on does nothing until a one-time card provider integration exists; "
            "every purchase still requires explicit approval and never uses don't-ask-again."
        ),
    ),
    SettingField(
        "safety.purchases.per_purchase_cap_usd",
        "Per-purchase cap ($)",
        "number",
        "safety",
        description=(
            "Maximum USD allowed for a single purchase (0 disables purchases)."
        ),
        minimum=0,
        maximum=100000,
        step=1,
    ),
    SettingField(
        "safety.purchases.monthly_cap_usd",
        "Monthly purchase cap ($)",
        "number",
        "safety",
        description=(
            "Maximum USD allowed across all purchases in a calendar month (0 disables purchases)."
        ),
        minimum=0,
        maximum=1000000,
        step=1,
    ),
    SettingField(
        "safety.outbound_guard.enabled",
        "Outgoing content guard",
        "boolean",
        "safety",
        description="Blocks payment card numbers (Luhn), SSNs, and ID numbers on outbound messages.",
    ),
    SettingField(
        "notifications.quiet_hours",
        "Quiet hours",
        "string",
        "safety",
        description="HH:MM-HH:MM window when proactive pings are held until morning (leave blank for none).",
    ),
    SettingField(
        "notifications.proactive_pings.enabled",
        "Proactive pings",
        "boolean",
        "safety",
        description="Default on once any notification channel is configured.",
    ),
    SettingField(
        "browser_fallback.enabled",
        "Allow browser fallback",
        "boolean",
        "safety",
        description="Off by default. When on, a sandboxed headless Chromium fetches the URL and detects login / captcha / payment walls before any interaction.",
    ),
    SettingField(
        "plan.worker_mode",
        "Plan worker mode",
        "enum",
        "safety",
        options=("ask", "autopilot"),
        description="Whether to ask the owner before each worker run (ask) or run autonomously with a cap (autopilot).",
    ),
    SettingField(
        "plan.autopilot_hourly_cap",
        "Autopilot hourly cap",
        "integer",
        "safety",
        description="Maximum number of worker runs allowed per hour when in autopilot mode.",
        minimum=1,
        maximum=100,
    ),
    SettingField(
        "plan.use_worktrees",
        "Use worktrees for plan tasks",
        "boolean",
        "safety",
        description="When true, each plan task runs in an isolated git worktree that is merged back after success.",
    ),
    SettingField(
        "remote.enabled",
        "Remote control enabled",
        "boolean",
        "control",
        description="Off by default. When on, the phone gateway listens on a Tailscale address for paired devices.",
    ),
    SettingField(
        "remote.port",
        "Remote control port",
        "integer",
        "control",
        description="Port the phone gateway binds to (must be 1024-65535).",
        minimum=1024,
        maximum=65535,
    ),
    SettingField(
        "remote.send_limit_per_min",
        "Send limit per minute",
        "integer",
        "control",
        description="Maximum /send requests per minute per device.",
        minimum=1,
        maximum=600,
    ),
    SettingField(
        "remote.approve_limit_per_min",
        "Approve limit per minute",
        "integer",
        "control",
        description="Maximum /approve and /deny requests per minute per device.",
        minimum=1,
        maximum=120,
    ),
    SettingField(
        "usage_monitor.enabled",
        "Usage monitor",
        "boolean",
        "usage",
        "Start the built-in usage monitor with Faraday. A check reads a provider's usage page; it spends no tokens.",
    ),
    SettingField(
        "usage_monitor.ping_on_startup",
        "Check once on startup",
        "boolean",
        "usage",
        "Read every connected provider's usage once when Faraday starts.",
    ),
    SettingField(
        "usage_monitor.check_when_stalled_or_low",
        "Check when a helper stalls or runs low",
        "boolean",
        "usage",
        "While a helper is running, check again if one looks stalled or close to its limit.",
    ),
    SettingField(
        "usage_monitor.min_minutes_between_checks",
        "Minutes between those checks",
        "integer",
        "usage",
        "The stalled-or-low check runs at most this often.",
        minimum=1,
        maximum=1440,
    ),
    SettingField(
        "usage_monitor.stall_after_min",
        "Stalled after (minutes)",
        "integer",
        "usage",
        "A helper run this long counts as stalled.",
        minimum=1,
        maximum=1440,
    ),
    SettingField(
        "usage_monitor.low_at_percent",
        "Running low at (% used)",
        "integer",
        "usage",
        "A provider with this much of a window used counts as running low.",
        minimum=1,
        maximum=100,
    ),
    SettingField(
        "usage_monitor.auto_ping",
        "Timer checks",
        "boolean",
        "usage",
        "Also check on a fixed timer, whatever is running. Off by default.",
    ),
    SettingField(
        "usage_monitor.auto_ping_every_min",
        "Timer every (minutes)",
        "integer",
        "usage",
        "How often timer checks run when they are on.",
        minimum=1,
        maximum=1440,
    ),
    SettingField(
        "usage_monitor.use_all_paid_usage",
        "Use all paid usage",
        "boolean",
        "usage",
        "Pick paid cloud helpers more often when their 5-hour or weekly allowance would otherwise go unused "
        "before it resets, and less often when they are ahead of the weekly pace.",
    ),
]
FIELDS = {item.path: item for item in _FIELDS}
DURATION_RE = re.compile(r"^(?:\d+[smhd]|-1|0)$")
INTERVAL_RE = re.compile(r"^\d+\s*(?:s|sec|min|m|h)$")
COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


@dataclass(frozen=True)
class PendingSettings:
    preview_id: str
    old_digest: str
    new_raw: str
    diff: str
    changes: list[dict[str, Any]]
    created: float
    expires: float


class SettingsService:
    def __init__(
        self,
        config_path: str | os.PathLike[str] | None = None,
        *,
        store: WorkbenchStore | None = None,
        revisions_dir: str | os.PathLike[str] | None = None,
        ttl_s: float = SETTINGS_TTL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config_path = (
            Path(config_path).expanduser() if config_path else config_mod.DEFAULT_CONFIG
        )
        self.store = store or WorkbenchStore()
        try:
            self.store.migrate()
        except Exception as exc:
            raise WorkbenchError(500, "settings_store_unavailable", str(exc)) from exc
        self.revisions_dir = (
            Path(revisions_dir).expanduser()
            if revisions_dir
            else paths.state_file("settings-revisions")
        )
        self.ttl_s = max(10.0, float(ttl_s))
        self._clock = clock
        self._pending: dict[str, PendingSettings] = {}
        self._lock = threading.Lock()

    # -- schema / read ---------------------------------------------------
    def schema(self) -> dict[str, Any]:
        sections = []
        for section_id, title, description in SECTIONS:
            sections.append(
                {
                    "id": section_id,
                    "title": title,
                    "description": description,
                    "fields": [
                        item.as_dict() for item in _FIELDS if item.section == section_id
                    ],
                }
            )
        return {
            "ok": True,
            "version": SETTINGS_VERSION,
            "confirm": CONFIRM_APPLY,
            "revert_confirm": CONFIRM_REVERT,
            "sections": sections,
        }

    def read(self) -> dict[str, Any]:
        raw, cfg = self._load()
        values = {path: self._get(cfg, path) for path in FIELDS}
        sections = []
        for section_id, title, description in SECTIONS:
            fields = []
            for item in _FIELDS:
                if item.section != section_id:
                    continue
                row = item.as_dict()
                row["value"] = values[item.path]
                fields.append(row)
            sections.append(
                {
                    "id": section_id,
                    "title": title,
                    "description": description,
                    "fields": fields,
                }
            )
        return {
            "ok": True,
            "at": datetime.now(UTC).isoformat(),
            "version": SETTINGS_VERSION,
            "source": str(self.config_path),
            "valid": True,
            "values": values,
            "sections": sections,
            "secrets": self._secret_paths(cfg),
            "raw": self._redact(raw, self._secret_values(cfg)),
        }

    def validate(self, patch: dict[str, Any]) -> dict[str, Any]:
        _raw, cfg = self._load()
        if isinstance(patch, dict) and isinstance(patch.get("patch"), dict):
            patch = patch["patch"]
        flat = self._flatten_patch(patch)
        if not flat:
            raise WorkbenchError(
                400, "no_settings", "provide at least one declared setting"
            )
        changes = []
        for path, value in flat.items():
            item = FIELDS.get(path)
            if item is None:
                raise WorkbenchError(
                    400, "unknown_setting", f"setting {path!r} is not editable"
                )
            normalized = self._validate_value(item, value, cfg)
            changes.append(
                {"path": path, "old": self._get(cfg, path), "new": normalized}
            )
        return {"ok": True, "patch": flat, "changes": changes}

    # -- preview / apply / revert ---------------------------------------
    def preview(self, body: dict[str, Any]) -> dict[str, Any]:
        patch = self._patch_body(body)
        validated = self.validate(patch)
        old_raw, cfg = self._load()
        new_raw = old_raw
        for path, value in validated["patch"].items():
            new_raw = self._set_path_text(new_raw, path, value)
        new_cfg = self._parse(new_raw)
        self._check_declared_values(new_cfg)
        if new_raw == old_raw:
            raise WorkbenchError(
                400, "no_changes", "the settings already match this preview"
            )
        diff = self._diff(old_raw, new_raw, cfg, new_cfg)
        preview_id = secrets.token_urlsafe(12)
        now = self._clock()
        pending = PendingSettings(
            preview_id=preview_id,
            old_digest=hashlib.sha256(old_raw.encode("utf-8")).hexdigest(),
            new_raw=new_raw,
            diff=diff,
            changes=validated["changes"],
            created=now,
            expires=now + self.ttl_s,
        )
        with self._lock:
            self._prune(now)
            self._pending[preview_id] = pending
        return {
            "ok": True,
            "preview_id": preview_id,
            "confirm": CONFIRM_APPLY,
            "expires_at": (
                datetime.now(UTC) + timedelta(seconds=self.ttl_s)
            ).isoformat(),
            "changes": validated["changes"],
            "diff": diff,
            "warnings": self._warnings(validated["changes"]),
        }

    def apply(self, body: dict[str, Any] | str, confirm: str = "") -> dict[str, Any]:
        if isinstance(body, dict):
            preview_id = str(body.get("preview_id") or "").strip()
            confirm = str(body.get("confirm") or confirm).strip()
        else:
            preview_id, confirm = str(body).strip(), str(confirm).strip()
        now = self._clock()
        with self._lock:
            pending = self._pending.pop(preview_id, None)
        if pending is None:
            raise WorkbenchError(
                404, "preview_not_found", "preview not found or already used"
            )
        if now > pending.expires:
            raise WorkbenchError(
                410, "preview_expired", "preview expired; make a new one"
            )
        if not hmac.compare_digest(confirm, CONFIRM_APPLY):
            raise WorkbenchError(
                403, "confirmation_mismatch", f"type {CONFIRM_APPLY} exactly to apply"
            )
        old_raw, _cfg = self._load()
        if hashlib.sha256(old_raw.encode("utf-8")).hexdigest() != pending.old_digest:
            raise WorkbenchError(
                409,
                "settings_changed",
                "config.yaml changed after this preview; make a new one",
            )
        return self._commit(
            pending.new_raw, pending.diff, pending.changes, section="config"
        )

    def revisions(self) -> dict[str, Any]:
        try:
            rows = (
                self.store.connection()
                .execute(
                    "SELECT id, section, path, diff, created_at, applied FROM settings_revisions ORDER BY created_at DESC LIMIT ?",
                    (MAX_REVISIONS,),
                )
                .fetchall()
            )
        except Exception as exc:
            raise WorkbenchError(
                500, "revisions_unavailable", f"{type(exc).__name__}: {exc}"
            ) from exc
        return {
            "ok": True,
            "at": datetime.now(UTC).isoformat(),
            "confirm": CONFIRM_REVERT,
            "revisions": [
                {
                    "id": str(row["id"]),
                    "section": str(row["section"]),
                    "path": Path(str(row["path"])).name,
                    "diff": str(row["diff"]),
                    "created_at": str(row["created_at"]),
                    "applied": bool(row["applied"]),
                }
                for row in rows
            ],
        }

    def revert(self, body: dict[str, Any] | str, confirm: str = "") -> dict[str, Any]:
        if isinstance(body, dict):
            revision_id = str(
                body.get("revision") or body.get("revision_id") or ""
            ).strip()
            confirm = str(body.get("confirm") or confirm).strip()
        else:
            revision_id, confirm = str(body).strip(), str(confirm).strip()
        if not revision_id:
            raise WorkbenchError(400, "invalid_revision", "revision is required")
        if not hmac.compare_digest(confirm, CONFIRM_REVERT):
            raise WorkbenchError(
                403, "confirmation_mismatch", f"type {CONFIRM_REVERT} exactly to revert"
            )
        row = (
            self.store.connection()
            .execute("SELECT * FROM settings_revisions WHERE id = ?", (revision_id,))
            .fetchone()
        )
        if row is None:
            raise WorkbenchError(
                404, "revision_not_found", f"unknown revision {revision_id!r}"
            )
        backup = self.revisions_dir / Path(str(row["path"])).name
        if (
            not backup.is_file()
            or backup.parent.resolve() != self.revisions_dir.resolve()
        ):
            raise WorkbenchError(
                404, "revision_backup_missing", "the revision backup is unavailable"
            )
        try:
            restored_raw = backup.read_text(encoding="utf-8")
            self._check_declared_values(self._parse(restored_raw))
        except (OSError, WorkbenchError) as exc:
            raise WorkbenchError(
                400, "invalid_revision", f"the revision cannot be restored: {exc}"
            ) from exc
        old_raw, old_cfg = self._load()
        diff = self._diff(old_raw, restored_raw, old_cfg, self._parse(restored_raw))
        return self._commit(restored_raw, diff, [], section=f"revert:{revision_id}")

    # -- internals -------------------------------------------------------
    def _patch_body(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise WorkbenchError(400, "invalid_body", "send a JSON object")
        patch = body.get("patch")
        return patch if isinstance(patch, dict) else body

    def _load(self) -> tuple[str, dict[str, Any]]:
        try:
            raw = self.config_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise WorkbenchError(
                500, "settings_read_failed", f"cannot read {self.config_path}: {exc}"
            ) from exc
        return raw, self._parse(raw)

    def _parse(self, raw: str) -> dict[str, Any]:
        if yaml is None:
            raise WorkbenchError(
                500, "yaml_missing", "PyYAML is required to read settings"
            )
        try:
            cfg = yaml.safe_load(raw)
        except ValueError as exc:
            raise WorkbenchError(
                400, "invalid_config", f"config.yaml is not valid YAML: {exc}"
            ) from exc
        if not isinstance(cfg, dict):
            raise WorkbenchError(
                400, "invalid_config", "config.yaml must contain a mapping"
            )
        return cfg

    @staticmethod
    def _get(cfg: dict[str, Any], path: str) -> Any:
        node: Any = cfg
        for part in path.split("."):
            if not isinstance(node, dict) or part not in node:
                return None
            node = node[part]
        return node

    @staticmethod
    def _set(cfg: dict[str, Any], path: str, value: Any) -> None:
        node = cfg
        parts = path.split(".")
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                child = {}
                node[part] = child
            node = child
        node[parts[-1]] = value

    def _flatten_patch(self, value: Any, prefix: str = "") -> dict[str, Any]:
        if not isinstance(value, dict):
            raise WorkbenchError(
                400, "invalid_patch", "settings patch must be an object"
            )
        flat: dict[str, Any] = {}
        for key, item in value.items():
            text = str(key).strip()
            if not text:
                raise WorkbenchError(
                    400, "invalid_patch", "setting names cannot be empty"
                )
            path = f"{prefix}.{text}" if prefix else text
            if isinstance(item, dict):
                if path in FIELDS:
                    raise WorkbenchError(
                        400,
                        "invalid_patch",
                        f"setting {path!r} must be a scalar or list",
                    )
                flat.update(self._flatten_patch(item, path))
            else:
                flat[path] = item
        return flat

    def _validate_value(
        self, item: SettingField, value: Any, cfg: dict[str, Any]
    ) -> Any:
        if item.kind == "boolean":
            if not isinstance(value, bool):
                raise WorkbenchError(
                    400, "invalid_setting", f"{item.path} must be true or false"
                )
            return value
        if item.kind == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                raise WorkbenchError(
                    400, "invalid_setting", f"{item.path} must be an integer"
                )
            if item.minimum is not None and value < item.minimum:
                raise WorkbenchError(
                    400,
                    "invalid_setting",
                    f"{item.path} must be at least {int(item.minimum)}",
                )
            if item.maximum is not None and value > item.maximum:
                raise WorkbenchError(
                    400,
                    "invalid_setting",
                    f"{item.path} must be at most {int(item.maximum)}",
                )
            return value
        if item.kind == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise WorkbenchError(
                    400, "invalid_setting", f"{item.path} must be a number"
                )
            number = float(value)
            if item.minimum is not None and number < item.minimum:
                raise WorkbenchError(
                    400,
                    "invalid_setting",
                    f"{item.path} must be at least {item.minimum}",
                )
            if item.maximum is not None and number > item.maximum:
                raise WorkbenchError(
                    400,
                    "invalid_setting",
                    f"{item.path} must be at most {item.maximum}",
                )
            return number
        if item.kind == "list":
            if not isinstance(value, list) or not all(
                isinstance(part, str) and part.strip() for part in value
            ):
                raise WorkbenchError(
                    400,
                    "invalid_setting",
                    f"{item.path} must be a list of non-empty strings",
                )
            values = [part.strip() for part in value]
            if any(len(part) > 4096 for part in values):
                raise WorkbenchError(
                    400, "invalid_setting", f"{item.path} contains an overlong entry"
                )
            if len(set(values)) != len(values):
                raise WorkbenchError(
                    400, "invalid_setting", f"{item.path} contains duplicates"
                )
            if item.path == "offload.chain":
                providers = config_mod.get(cfg, "offload", "providers", default=[])
                names = (
                    {str(row.get("name")) for row in providers if isinstance(row, dict)}
                    if isinstance(providers, list)
                    else set()
                )
                unknown = [name for name in values if names and name not in names]
                if unknown:
                    raise WorkbenchError(
                        400,
                        "invalid_setting",
                        f"unknown provider(s): {', '.join(unknown)}",
                    )
            return values
        if not isinstance(value, str):
            raise WorkbenchError(
                400, "invalid_setting", f"{item.path} must be a string"
            )
        text = value.strip()
        if not text:
            raise WorkbenchError(400, "invalid_setting", f"{item.path} cannot be empty")
        if len(text) > 500:
            raise WorkbenchError(400, "invalid_setting", f"{item.path} is too long")
        if item.kind == "enum" and text not in item.options:
            raise WorkbenchError(
                400,
                "invalid_setting",
                f"{item.path} must be one of {', '.join(item.options)}",
            )
        if item.kind == "url":
            parsed = urlsplit(text)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise WorkbenchError(
                    400, "invalid_setting", f"{item.path} must be an http(s) URL"
                )
        if item.kind == "duration" and not DURATION_RE.fullmatch(text):
            raise WorkbenchError(
                400, "invalid_setting", f"{item.path} must look like 5m, 24h or 0"
            )
        if item.kind == "interval":
            match = re.fullmatch(r"(\d+)\s*(?:s|sec|min|m|h)", text)
            if not match or int(match.group(1)) <= 0:
                raise WorkbenchError(
                    400, "invalid_setting", f"{item.path} must look like 15min or 30s"
                )
        if item.kind == "color" and not COLOR_RE.fullmatch(text):
            raise WorkbenchError(
                400, "invalid_setting", f"{item.path} must be a #RRGGBB colour"
            )
        return text

    def _check_declared_values(self, cfg: dict[str, Any]) -> None:
        for path, item in FIELDS.items():
            value = self._get(cfg, path)
            if value is not None:
                self._validate_value(item, value, cfg)

    def _set_path_text(self, raw: str, path: str, value: Any) -> str:
        parts = path.split(".")
        root = self._compose(raw)
        node = self._find_node(root, parts)
        rendered = self._render(value)
        if node is not None:
            start, end = node.start_mark.index, node.end_mark.index
            return raw[:start] + rendered + raw[end:]
        return self._append_path(raw, parts, value)

    def _compose(self, raw: str):
        if yaml is None:
            raise WorkbenchError(
                500, "yaml_missing", "PyYAML is required to edit settings"
            )
        try:
            root = yaml.compose(raw)
        except ValueError as exc:
            raise WorkbenchError(
                400, "invalid_config", f"config.yaml is not valid YAML: {exc}"
            ) from exc
        if root is None:
            raise WorkbenchError(
                400, "invalid_config", "config.yaml must contain a mapping"
            )
        return root

    @staticmethod
    def _find_node(node: Any, parts: list[str]) -> Any:
        current = node
        for part in parts:
            if not hasattr(current, "value") or not isinstance(current.value, list):
                return None
            found = None
            for key_node, value_node in current.value:
                if getattr(key_node, "value", None) == part:
                    found = value_node
                    break
            if found is None:
                return None
            current = found
        return current

    @staticmethod
    def _render(value: Any) -> str:
        text = yaml.safe_dump(
            value,
            default_flow_style=True,
            sort_keys=False,
            allow_unicode=True,
            width=1000,
        ).strip()
        return re.sub(r"\n\.\.\.\s*$", "", text)

    def _append_path(self, raw: str, parts: list[str], value: Any) -> str:
        root = self._compose(raw)
        top = parts[0]
        found = 0
        for depth in range(1, len(parts) + 1):
            if self._find_node(root, parts[:depth]) is None:
                break
            found = depth
        if found == 0:
            nested = self._render_nested(parts[1:], value)
            block = (
                f"{top}:\n{nested}"
                if len(parts) > 1
                else f"{top}: {self._render(value)}"
            )
            return raw.rstrip() + "\n\n" + block + "\n"
        # Append under the deepest existing mapping, never at a parent whose
        # suffix would duplicate an existing section.
        current = self._find_node(root, parts[:found])
        remaining = parts[found:]
        if remaining and not isinstance(getattr(current, "value", None), list):
            raise WorkbenchError(
                400,
                "invalid_config",
                f"config section {'.'.join(parts[:found])!r} is not a mapping",
            )
        insertion = current.end_mark.index
        nested = self._render_nested(remaining, value, indent=2 * found)
        prefix = (
            "\n" if insertion > 0 and raw[insertion - 1 : insertion] != "\n" else ""
        )
        return raw[:insertion] + prefix + nested + raw[insertion:]

    @staticmethod
    def _render_nested(parts: list[str], value: Any, indent: int = 2) -> str:
        lines: list[str] = []
        for index, part in enumerate(parts):
            pad = " " * (indent + index * 2)
            if index == len(parts) - 1:
                lines.append(f"{pad}{part}: {SettingsService._render(value)}")
            else:
                lines.append(f"{pad}{part}:")
        return "\n".join(lines) + "\n"

    def _diff(
        self,
        old_raw: str,
        new_raw: str,
        old_cfg: dict[str, Any],
        new_cfg: dict[str, Any],
    ) -> str:
        secret_values = set(self._secret_values(old_cfg)) | set(
            self._secret_values(new_cfg)
        )
        old = self._redact(old_raw, secret_values)
        new = self._redact(new_raw, secret_values)
        return "\n".join(
            difflib.unified_diff(
                old.splitlines(),
                new.splitlines(),
                fromfile=str(self.config_path),
                tofile=f"{self.config_path} (preview)",
                lineterm="",
            )
        )

    def _warnings(self, changes: list[dict[str, Any]]) -> list[str]:
        warnings = []
        for change in changes:
            if change["path"] == "offload.cwd_roots":
                warnings.append(
                    "A new coding root widens where a run may read and write."
                )
            if change["path"] == "harness.perms" and change["new"] == "manual":
                warnings.append(
                    "Manual permissions makes every write wait for the owner."
                )
        return warnings

    def _commit(
        self, new_raw: str, diff: str, changes: list[dict[str, Any]], *, section: str
    ) -> dict[str, Any]:
        old_raw, _cfg = self._load()
        self._check_declared_values(self._parse(new_raw))
        revision_id = f"rev-{secrets.token_hex(8)}"
        self.revisions_dir.mkdir(parents=True, exist_ok=True)
        backup = self.revisions_dir / f"{revision_id}.yaml"
        try:
            backup.write_text(old_raw, encoding="utf-8")
            os.chmod(backup, 0o600)
            with self.store.transaction() as connection:
                connection.execute(
                    "INSERT INTO settings_revisions (id, section, path, diff, created_at, applied) VALUES (?, ?, ?, ?, ?, 0)",
                    (
                        revision_id,
                        section,
                        backup.name,
                        diff,
                        datetime.now(UTC).isoformat(),
                    ),
                )
            self._atomic_write(self.config_path, new_raw)
            with self.store.transaction() as connection:
                connection.execute(
                    "UPDATE settings_revisions SET applied = 1 WHERE id = ?",
                    (revision_id,),
                )
        except Exception as exc:
            with contextlib.suppress(Exception):
                self._atomic_write(self.config_path, old_raw)
            with contextlib.suppress(Exception), self.store.transaction() as connection:
                connection.execute(
                    "DELETE FROM settings_revisions WHERE id = ?", (revision_id,)
                )
            with contextlib.suppress(OSError):
                backup.unlink()
            if isinstance(exc, WorkbenchError):
                raise
            raise WorkbenchError(
                500, "settings_write_failed", f"{type(exc).__name__}: {exc}"
            ) from exc
        payload = self.read()
        payload.update({"revision": revision_id, "changes": changes, "diff": diff})
        return payload

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        fsutil.atomic_write_text(path, text)

    def _secret_values(self, value: Any, key: str = "") -> set[str]:
        found: set[str] = set()
        if isinstance(value, dict):
            for child_key, child in value.items():
                found |= self._secret_values(child, str(child_key))
        elif isinstance(value, list):
            for child in value:
                found |= self._secret_values(child, key)
        elif key and SECRET_KEY.search(key) and not key.lower().endswith("_file"):
            text = str(value).strip()
            if len(text) >= 3:
                found.add(text)
        return found

    def _secret_paths(self, value: Any, prefix: str = "") -> list[str]:
        paths: list[str] = []
        if isinstance(value, dict):
            for key, child in value.items():
                path = f"{prefix}.{key}" if prefix else str(key)
                if SECRET_KEY.search(str(key)):
                    paths.append(path)
                paths.extend(self._secret_paths(child, path))
        return sorted(set(paths))

    @staticmethod
    def _redact(text: str, values: set[str]) -> str:
        clean = str(text)
        for value in sorted(values, key=len, reverse=True):
            if value:
                clean = clean.replace(value, "<redacted>")
        return clean

    def _prune(self, now: float) -> None:
        for preview_id, pending in list(self._pending.items()):
            if now > pending.expires:
                self._pending.pop(preview_id, None)
