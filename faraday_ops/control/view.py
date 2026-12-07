"""The read-only composite document the browser renders.

One snapshot, one request. Slow sections (queue, money, sessions) are cached
briefly and stamped; a failed probe is `available: false` with a detail, never a
zero that looks measured.
"""

from __future__ import annotations

import os
import threading
import time
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import agents as agents_mod
from .. import budget as budget_mod
from .. import config as config_mod
from .. import goals as goals_mod
from .. import health as health_mod
from .. import needs_owner as needs_owner_mod
from .. import paths, state_view
from .. import sensors as sensors_mod
from .. import session as session_mod
from .. import sprint as sprint_mod
from .. import units as units_mod
from .. import work_queue as work_queue_mod
from .. import plugin_api
from . import hostinfo, netinfo

CACHE_TTL_S = 3.0
_STARTED = time.monotonic()
_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {"at": 0.0, "payload": None}
_SLOW_LOCK = threading.Lock()
_SLOW: dict[str, tuple[float, Any, datetime]] = {}


def _stamp(
    payload: dict[str, Any], at: datetime, *, stale: bool = False
) -> dict[str, Any]:
    return {"at": at.isoformat(), "stale": bool(stale), **payload}


def _slow(key: str, ttl: float, fn: Any) -> tuple[Any, datetime, bool]:
    now = time.monotonic()
    with _SLOW_LOCK:
        cached = _SLOW.get(key)
        if cached and now - cached[0] <= ttl:
            return cached[1], cached[2], True
    at = datetime.now(UTC)
    try:
        value = fn()
    except Exception as exc:  # noqa: BLE001 - one section must not kill the page
        value = {
            "ok": False,
            "available": False,
            "detail": f"{type(exc).__name__}: {exc}",
        }
    with _SLOW_LOCK:
        _SLOW[key] = (now, value, at)
    return value, at, False


def snapshot(
    cfg: dict[str, Any], *, now: datetime | None = None, force: bool = False
) -> dict[str, Any]:
    if not force:
        with _CACHE_LOCK:
            if (
                _CACHE["payload"] is not None
                and time.monotonic() - _CACHE["at"] <= CACHE_TTL_S
            ):
                return _CACHE["payload"]
    payload = _build(cfg, now=now)
    with _CACHE_LOCK:
        _CACHE["at"] = time.monotonic()
        _CACHE["payload"] = payload
    return payload


def _build(cfg: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    at = now or datetime.now(UTC)
    try:
        specs = units_mod.load()
    except Exception:  # noqa: BLE001
        specs = []
    runtime_error = ""
    try:
        runtime = units_mod.runtime(specs)
    except Exception as exc:  # noqa: BLE001
        runtime = []
        runtime_error = f"{type(exc).__name__}: {exc}"
    try:
        drift = units_mod.drift(specs)
    except Exception as exc:  # noqa: BLE001
        drift = {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}
    site_cfg = config_mod.site_config_or_none(cfg)
    disk_paths = [str(site_cfg.cwd or ""), "/"] if site_cfg is not None else ["/"]
    host = hostinfo.read(disk_paths=disk_paths)
    sqlite_path = config_mod.get(cfg, "storage", "sqlite_path", default=None)
    sensors = sensors_mod.snapshot(
        db_path=sqlite_path,
        disk_path=site_cfg.cwd if site_cfg is not None else None,
    )
    # The public probe opens a TLS connection and `ss`/`ip`/`ps` each fork a
    # process. Network reachability does not change every three seconds, so a
    # short cache keeps the page live without paying that cost on every build.
    network, network_at, network_stale = _slow(
        "network", 10.0, lambda: netinfo.snapshot(cfg)
    )
    if not isinstance(network, dict) or not isinstance(network.get("tunnel"), dict):
        detail = (
            network.get("detail") if isinstance(network, dict) else ""
        ) or "network probe returned no tunnel section"
        network = {
            "available": False,
            "detail": detail,
            "tunnel": {"active": False, "state": "unknown", "detail": detail},
        }
    site = _site(cfg, specs, runtime, network)
    base = state_view.snapshot(
        cfg,
        now=at,
        persona="FARADAY // CONTROL",
        mode="BUILD",
        perms="SMART",
    )
    base_dict = base.as_dict()
    jobs, jobs_at, jobs_stale = _slow("jobs", 15.0, lambda: _jobs(cfg))
    money_section: dict[str, Any] = {}
    revenue_mod = next(iter(plugin_api.active().revenue_providers.values()), None)
    if revenue_mod is not None:
        money, money_at, money_stale = _slow("money", 30.0, lambda: _money(cfg))
        money_section = {
            "money": _stamp(
                money if isinstance(money, dict) else {}, money_at, stale=money_stale
            )
        }
    sessions, sessions_at, sessions_stale = _slow(
        "sessions", 10.0, lambda: session_mod.list_sessions(8)
    )
    daemon_section = dict(base_dict.get("daemon") or {})
    holder = daemon_section.get("lock_holder") or {}
    if daemon_section.get("stopped"):
        daemon_section["state"] = "stopped"
    elif daemon_section.get("paused"):
        daemon_section["state"] = "paused"
    elif holder.get("alive"):
        daemon_section["state"] = "running"
    else:
        daemon_section["state"] = "unknown"
    daemon_section["pid"] = holder.get("pid")
    host_section = {
        **base_dict.get("host", {}),
        "gpu_name": config_mod.get(cfg, "system", "hardware", "gpu", default=None),
        "cpu": host["cpu"],
        "memory": host["memory"],
        "disk": host["disk"],
        "load": host["load"],
        "uptime_s": host["uptime_s"],
        "sensors": sensors,
    }
    status = _status(
        site=site,
        network=network,
        host=host_section,
        daemon=daemon_section,
        providers=base_dict.get("providers") or [],
        jobs=jobs if isinstance(jobs, dict) else {},
        runtime=runtime,
    )
    control_socket = cfg.get("_control_socket") or str(paths.control_socket_path())
    token_path = cfg.get("_control_token") or str(paths.control_token_path())
    control = {
        "version": "0.1",
        "pid": os.getpid(),
        "socket": str(control_socket),
        "uptime_s": round(time.monotonic() - _STARTED, 1),
        "token_ok": Path(token_path).is_file(),
    }
    provider_rows = base_dict.get("providers") or []
    providers_section: dict[str, Any] = {
        "rows": provider_rows,
        "route": base_dict.get("route"),
    }
    if not provider_rows:
        providers_section.update(
            {
                "available": False,
                "detail": "provider discovery returned no rows",
            }
        )
    units_section: dict[str, Any] = {
        "runtime": runtime,
        "drift": drift,
        "declared": [_automation_summary(spec) for spec in specs],
    }
    if runtime_error:
        units_section.update({"available": False, "detail": runtime_error})
    sessions_section: dict[str, Any]
    if isinstance(sessions, list):
        sessions_section = {"rows": sessions}
    elif isinstance(sessions, dict):
        sessions_section = sessions
    else:
        sessions_section = {
            "rows": [],
            "available": False,
            "detail": "session listing returned an unexpected value",
        }
    return {
        "control": _stamp(control, at),
        "status": _stamp(status, at),
        "host": _stamp(host_section, at),
        "daemon": _stamp(daemon_section, at),
        "units": _stamp(units_section, at),
        "processes": _stamp(
            network.get("processes")
            or {"available": False, "detail": "process probe returned no rows"},
            at,
        ),
        "site": _stamp(site, at),
        "network": _stamp(network, network_at, stale=network_stale),
        "providers": _stamp(providers_section, at),
        "models": _stamp(_models(cfg, network, host_section), at),
        "agents": _stamp(_agents(), at),
        "jobs": _stamp(
            jobs if isinstance(jobs, dict) else {}, jobs_at, stale=jobs_stale
        ),
        **money_section,
        "sessions": _stamp(sessions_section, sessions_at, stale=sessions_stale),
        "journal": _stamp({"rows": base_dict.get("journal") or []}, at),
    }


def _site(
    cfg: dict[str, Any],
    specs: list[units_mod.DaemonSpec],
    runtime: list[dict[str, Any]],
    network: dict[str, Any],
) -> dict[str, Any]:
    site_cfg = config_mod.site_config_or_none(cfg)
    if site_cfg is None:
        return {
            "configured": False,
            "detail": "no site configured",
            "url": "",
            "public_url": "",
            "unit": {"name": "", "active": "unconfigured", "running": False, "sub": "", "pid": None, "since": None, "file_state": ""},
            "process": {"pid": None, "name": None, "bind": None, "port": None, "listening": False},
            "http": {"ok": False, "detail": "no site configured"},
            "public_tls": None,
            "public_http": None,
            "declared": None,
            "alignment": [],
        }
    parsed = urllib.parse.urlsplit(site_cfg.url)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    live = next((row for row in runtime if row.get("name") == "site"), None)
    declared = next((spec for spec in specs if spec.name == "site"), None)
    http = netinfo.http_probe(site_cfg.url, timeout=3.0)
    listeners = (network.get("listeners") or {}).get("rows") or []
    listener = next((row for row in listeners if row.get("port") == port), None)
    public_url = str(config_mod.public_site(cfg, "public_url", default="") or "")
    public_tls = _public_tls(public_url)
    _site_extensions = plugin_api.active().site_extensions
    panels: dict[str, Any] = {}
    for ext in _site_extensions.values():
        if ext.panels is not None:
            result = ext.panels(site_cfg.cwd) if callable(ext.panels) else ext.panels
            if isinstance(result, dict):
                panels.update(result)
    declared_summary = _declared_summary(declared)
    alignment: list[str] = []
    if declared is not None:
        expected_cwd = str(Path(site_cfg.cwd).expanduser()) if site_cfg.cwd else ""
        if declared.cwd != expected_cwd:
            alignment.append(
                f"declared cwd {declared.cwd!r} != config cwd {expected_cwd!r}"
            )
        if declared.template_dir:
            alignment.append(
                f"template_dir {declared.template_dir!r} overrides the generated unit"
            )
        declared_public = declared.env.get("PUBLIC_URL") or ""
        if public_url and declared_public != public_url:
            alignment.append(
                f"declared PUBLIC_URL {declared_public!r} != {public_url!r}"
            )
    active = str((live or {}).get("active") or "unknown")
    site: dict[str, Any] = {
        "url": site_cfg.url,
        "public_url": public_url,
        "unit": {
            "name": (live or {}).get("managed_unit")
            or site_cfg.unit
            or "faraday-site.service",
            "active": active,
            "running": active in units_mod.LIVE_STATES,
            "sub": (live or {}).get("sub") or "",
            "pid": (live or {}).get("pid"),
            "since": (live or {}).get("since"),
            "file_state": (live or {}).get("file_state") or "",
        },
        "process": {
            "pid": (listener or {}).get("pid") or (live or {}).get("pid"),
            "name": (listener or {}).get("process"),
            "bind": (listener or {}).get("bind"),
            "port": port,
            "listening": listener is not None,
        },
        "http": http,
        "public_tls": public_tls,
        "public_http": (network.get("tunnel") or {}).get("public_http"),
        "declared": declared_summary,
        "alignment": alignment,
    }
    site.update(panels)
    return site


def _declared_summary(spec: units_mod.DaemonSpec | None) -> dict[str, Any] | None:
    if spec is None:
        return None
    raw = spec.as_dict()
    # The browser needs the declaration shape, never its secret values.
    # Environment keys are useful for alignment; their values are not.
    raw.pop("env", None)
    raw["env_keys"] = sorted(spec.env)
    return raw


def _automation_summary(spec: units_mod.DaemonSpec) -> dict[str, Any]:
    """The schedule half of a declaration, without commands or environment values."""
    cadence = spec.cadence
    return {
        "name": spec.name,
        "unit": spec.unit,
        "description": spec.description,
        "enabled": spec.enabled,
        "cadence": cadence.tier,
        "schedule": (
            cadence.on_calendar
            if cadence.tier == "cron"
            else cadence.at
            if cadence.tier in ("daily_light", "weekly_heavy", "on_demand")
            else cadence.interval
        ),
        "approval": spec.approval,
        "gpu_policy": spec.gpu_policy,
    }


def _public_tls(public_url: str) -> dict[str, Any]:
    parsed = urllib.parse.urlsplit(public_url)
    host = parsed.hostname
    if not host or parsed.scheme != "https":
        return {"ok": None, "detail": "no https public URL configured"}

    def probe() -> dict[str, Any]:
        try:
            finding = health_mod.check_tls(host)
            return {**finding.as_dict(), "ok": finding.ok}
        except Exception as exc:  # noqa: BLE001
            return {"ok": None, "detail": f"{type(exc).__name__}: {exc}"}

    return _slow(f"tls:{host}", 60.0, probe)[0]


def _models(
    cfg: dict[str, Any], network: dict[str, Any], host: dict[str, Any]
) -> dict[str, Any]:
    roster = config_mod.get(cfg, "models", "roster", default={}) or {}
    rows: list[dict[str, Any]] = []
    if isinstance(roster, dict):
        for name, spec in roster.items():
            if not isinstance(spec, dict):
                continue
            rows.append(
                {
                    "name": name,
                    "model": spec.get("model"),
                    "context_tokens": spec.get("context_tokens"),
                    "keep_alive": spec.get("keep_alive"),
                    "role": spec.get("role"),
                }
            )
    ollama = network.get("ollama") or {}
    return {
        "roster": rows,
        "host": ollama.get("host"),
        "available": ollama.get("available", False),
        "detail": ollama.get("detail") or "",
        "running": ollama.get("running") or [],
        "installed": ollama.get("installed") or [],
        "vram_used_mb": host.get("vram_used_mb"),
        "vram_total_mb": host.get("vram_total_mb"),
    }


def _agents() -> dict[str, Any]:
    try:
        return agents_mod.load_roster().as_dict()
    except Exception as exc:  # noqa: BLE001
        return {
            "version": None,
            "agents": [],
            "owner_only_tools": [],
            "detail": f"{type(exc).__name__}: {exc}",
        }


def _jobs(cfg: dict[str, Any]) -> dict[str, Any]:
    queue = work_queue_mod.queue(cfg)
    goals = goals_mod.status(cfg)
    items = needs_owner_mod.open_items(cfg)
    state = budget_mod.load_state(cfg)
    day = budget_mod.local_day(cfg)
    spent = budget_mod.spent_minutes(state, day)
    cap = budget_mod.daily_cap(cfg)
    presence = sprint_mod.presence(cfg)
    queue_jobs = queue.get("jobs") if isinstance(queue, dict) else []
    return {
        "queue": {
            "counts": queue.get("counts") if isinstance(queue, dict) else {},
            "top": queue.get("top") if isinstance(queue, dict) else None,
            "jobs": (queue_jobs or [])[:12],
            "ineligible": (queue.get("ineligible") or [])[:12]
            if isinstance(queue, dict)
            else [],
        },
        "goals": {
            "mode": goals.get("mode"),
            "scorable": goals.get("scorable"),
            "warnings": goals.get("warnings") or [],
            "rows": (goals.get("goals") or [])[:20],
        },
        "needs_owner": {
            "count": len(items),
            "items": [
                {
                    "id": item.get("id"),
                    "title": item.get("title")
                    or item.get("summary")
                    or item.get("reason"),
                    "kind": item.get("kind"),
                    "created_at": item.get("created_at"),
                }
                for item in items[:10]
                if isinstance(item, dict)
            ],
        },
        "budget": {
            "day": day,
            "spent_minutes": spent,
            "cap_minutes": cap,
            "remaining_minutes": round(max(0.0, cap - spent), 2),
            "state": state,
        },
        "presence": presence,
    }


def _money(cfg: dict[str, Any]) -> dict[str, Any]:
    revenue_mod = next(iter(plugin_api.active().revenue_providers.values()), None)
    if revenue_mod is None:
        return {"available": False, "detail": "revenue unavailable"}
    report = revenue_mod.report(cfg)
    return {
        "ok": report.get("ok"),
        "period": report.get("period"),
        "books": report.get("books"),
        "shop": report.get("shop"),
        "gate": report.get("gate"),
        "owner_queue": report.get("owner_queue"),
        "errors": report.get("errors") or [],
    }


def _status(
    *,
    site: dict[str, Any],
    network: dict[str, Any],
    host: dict[str, Any],
    daemon: dict[str, Any],
    providers: list[dict[str, Any]],
    jobs: dict[str, Any],
    runtime: list[dict[str, Any]],
) -> dict[str, Any]:
    reasons: list[dict[str, str]] = []
    overall = "live"

    def add(level: str, code: str, detail: str) -> None:
        nonlocal overall
        reasons.append({"level": level, "code": code, "detail": detail})
        if level == "critical":
            overall = "down"
        elif level == "warn" and overall == "live":
            overall = "degraded"

    unit = site.get("unit") or {}
    if not unit.get("running"):
        add("critical", "site-unit", f"site unit is {unit.get('active') or 'unknown'}")
    http = site.get("http") or {}
    if not http.get("ok"):
        add(
            "critical",
            "site-http",
            f"{site.get('url')}: {http.get('error') or 'no answer'}",
        )
    process = site.get("process") or {}
    if not process.get("listening"):
        add(
            "warn",
            "site-listener",
            f"nothing is listening on port {process.get('port')}",
        )
    for note in site.get("alignment") or []:
        add("warn", "site-alignment", note)
    tunnel = network.get("tunnel") or {}
    if not tunnel.get("active"):
        add(
            "critical",
            "tunnel",
            f"tunnel unit {tunnel.get('unit')} is {tunnel.get('state')}",
        )
    public_http = tunnel.get("public_http") or {}
    if public_http and not public_http.get("ok"):
        add(
            "warn",
            "public-http",
            f"{tunnel.get('public_url')}: {public_http.get('error')}",
        )
    temp = host.get("temp_c")
    if isinstance(temp, (int, float)):
        if temp >= 86:
            add("critical", "gpu-temp", f"GPU is {temp:.0f}°C; the abort line is near")
        elif temp >= 80:
            add("warn", "gpu-temp", f"GPU is {temp:.0f}°C")
    memory = host.get("memory") or {}
    used = memory.get("used_pct")
    if isinstance(used, (int, float)) and used >= 90:
        add("warn", "memory", f"RAM is {used:.0f}% used")
    for disk in host.get("disk") or []:
        pct = disk.get("used_pct")
        if isinstance(pct, (int, float)) and pct >= 90:
            add("warn", "disk", f"{disk.get('path')} is {pct:.0f}% full")
    if (daemon.get("state") or "") not in ("running", "paused"):
        add("warn", "daemon", f"daemon state is {daemon.get('state') or 'unknown'}")
    owner = jobs.get("needs_owner") or {}
    if int(owner.get("count") or 0) > 0:
        add("warn", "needs-owner", f"{owner.get('count')} item(s) need the owner")
    required_providers = [
        row
        for row in providers
        if isinstance(row, dict)
        and not (row.get("optional") and row.get("state") == "not-installed")
    ]
    live_providers = [
        row
        for row in required_providers
        if isinstance(row, dict)
        and str(row.get("state") or "").lower() in ("ok", "live", "ready")
    ]
    if required_providers and not live_providers:
        add("warn", "providers", "no provider is reporting healthy")
    for row in runtime:
        if row.get("name") == "watchdog" and row.get("service_result") == "failed":
            add("warn", "watchdog", "the watchdog's last run failed")
    return {"overall": overall, "reasons": reasons}
