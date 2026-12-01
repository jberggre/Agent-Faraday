"""The auth watchdog: say a credential is missing before a run spends a slot.

Every free CLI in `offload.chain` has a one-time login that `--doctor` cannot
verify. The failure it produces is a plain `exited 1` after a timeout, which is
indistinguishable from a quota error and arrives too late to be useful.

This module probes what is actually checkable:

* is the binary installed;
* are the variables the provider needs present (from the environment or the
  machine-local secrets file);
* does the probe command answer;
* how old is a credential file we can see on disk.

It deliberately does **not** claim to know when a token expires. No free CLI here
publishes an expiry this process can read, and inventing one is how a watchdog
becomes noise. A state change (ready -> blocked, or blocked -> ready) is the
alert, latched in `~/.faraday/state/authwatch.json`, sent once through the
existing notifier.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import helper_state
from . import offload as offload_mod
from . import paths
from . import router as router_mod

STATE_NAME = "authwatch.json"
# Where each family keeps a session, if it keeps one this process may read.
CREDENTIAL_HINTS = {
    "github": ("~/.config/gh/hosts.yml", "~/.copilot"),
    "google": ("~/.gemini", "~/.config/gcloud/application_default_credentials.json"),
    "opencode": ("~/.local/share/opencode", "~/.config/opencode"),
    "openrouter": ("~/.config/qwen",),
}


def state_path(path: str | os.PathLike[str] | None = None) -> Path:
    return Path(path) if path else paths.state_file(STATE_NAME)


def load_state(path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    try:
        payload = json.loads(state_path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"latched": {}, "checked_at": None}
    return payload if isinstance(payload, dict) else {"latched": {}, "checked_at": None}


def save_state(payload: dict[str, Any], path: str | os.PathLike[str] | None = None) -> Path:
    target = state_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temporary, target)
    return target


def _credential(family: str, now: datetime) -> dict[str, Any] | None:
    for raw in CREDENTIAL_HINTS.get(family, ()):
        candidate = Path(raw).expanduser()
        if not candidate.exists():
            continue
        try:
            stamp = candidate.stat().st_mtime
        except OSError:
            continue
        return {
            "path": str(candidate),
            "age_hours": round((time.time() - stamp) / 3600.0, 1),
            "modified": datetime.fromtimestamp(stamp, UTC).isoformat(),
        }
    return None


def probe_all(cfg: dict[str, Any], *, now: datetime | None = None) -> list[dict[str, Any]]:
    moment = now or datetime.now(UTC)
    try:
        configured = offload_mod.providers(cfg)
    except offload_mod.OffloadError as exc:
        return [{"name": "*", "state": "unconfigured", "reason": str(exc)}]
    secrets = offload_mod.read_secrets(cfg)
    health = offload_mod.provider_health(cfg, now=moment)
    rows: list[dict[str, Any]] = []
    for name, provider in configured.items():
        missing = offload_mod.missing_env(provider, secrets)
        installed = shutil.which(provider.binary) is not None
        entry = health.get(name) or {}
        cooldown = int(entry.get("cooldown_s") or 0)
        if not installed and provider.optional:
            state, reason = "not-installed", f"{provider.binary} is not installed (optional provider)"
        elif not installed:
            state, reason = "missing-binary", f"{provider.binary} is not on PATH"
        elif missing:
            state, reason = "missing-env", ", ".join(missing) + " not set"
        elif cooldown > 0:
            state, reason = "cooldown", helper_state.rest_words(entry, moment)
        else:
            state, reason = "ready", ""
        rows.append(
            {
                "name": name,
                "family": provider.family,
                "state": state,
                "reason": reason,
                "installed": installed,
                "optional": provider.optional,
                "missing_env": missing,
                "credential": _credential(provider.family, moment),
                "capabilities": sorted(router_mod.capabilities(provider)),
            }
        )
    return rows


def run(
    cfg: dict[str, Any],
    *,
    notifier: Any = None,
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
    notify: bool = True,
) -> dict[str, Any]:
    """Probe every provider and alert once per state crossing."""
    moment = now or datetime.now(UTC)
    rows = probe_all(cfg, now=moment)
    previous = load_state(path)
    latched = previous.get("latched") or {}
    if not isinstance(latched, dict):
        latched = {}
    alerts: list[dict[str, str]] = []
    for row in rows:
        name = str(row["name"])
        old = str(latched.get(name) or "")
        new = str(row.get("state") or "unknown")
        optional_absent = bool(row.get("optional")) and new == "not-installed"
        if new != old and new != "ready" and not optional_absent:
            alerts.append({"name": name, "from": old or "unknown", "to": new, "reason": str(row.get("reason") or "")})
        elif new == "ready" and old and old not in ("ready", "not-installed"):
            alerts.append({"name": name, "from": old, "to": "ready", "reason": "recovered"})
        latched[name] = new
    payload = {
        "ok": not any(
            row.get("state") != "ready"
            and not (row.get("optional") and row.get("state") == "not-installed")
            for row in rows
        ),
        "checked_at": moment.isoformat(),
        "providers": rows,
        "alerts": alerts,
        "notified": False,
    }
    save_state({"latched": latched, "checked_at": moment.isoformat()}, path)
    if notify and alerts and notifier is not None:
        text = "Faraday auth watchdog\n" + "\n".join(
            f"- {item['name']}: {item['from']} -> {item['to']}"
            + (f" ({item['reason']})" if item["reason"] else "")
            for item in alerts
        )
        try:
            notifier.send(text)
            payload["notified"] = True
        except Exception as exc:  # noqa: BLE001 - a failed alert must not fail the probe
            payload["notify_error"] = f"{type(exc).__name__}: {exc}"
    return payload


def status(cfg: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    return {
        "ok": True,
        "providers": probe_all(cfg, now=now),
        "latched": load_state().get("latched") or {},
        "state": str(state_path()),
    }
