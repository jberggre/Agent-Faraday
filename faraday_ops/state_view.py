"""One read-only view of the machine, assembled from the modules that own it.

The dashboard and the REPL must show the same numbers as `daemon status`,
`budget` and `offload --doctor`. They do that by calling those modules rather
than by keeping their own copy of the state, which is the recorded decision rule: the
journal is the truth, `daemon_state.json` is a projection, and a third store
would be a third answer.

Nothing here writes, starts a model or changes a lease. A failed sensor is
reported as unmeasured with a reason, never as zero.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from . import budget as budget_mod
from . import daemon as daemon_mod
from . import desktop as desktop_mod
from . import helper_state
from . import offload as offload_mod
from . import sprint as sprint_mod

VRAM_QUERY = "memory.total,memory.used,temperature.gpu,utilization.gpu"
DEFAULT_ROUTE = ""


def _run(
    argv: list[str], timeout: float = 5.0
) -> subprocess.CompletedProcess[str] | None:
    binary = shutil.which(argv[0])
    if not binary:
        return None
    try:
        return subprocess.run(
            [binary, *argv[1:]],
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _number(text: str) -> float | None:
    try:
        return float(text.strip())
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class HostReading:
    util_pct: float | None
    temp_c: float | None
    vram_used_mb: float | None
    vram_total_mb: float | None
    measured: bool
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "util_pct": self.util_pct,
            "temp_c": self.temp_c,
            "vram_used_mb": self.vram_used_mb,
            "vram_total_mb": self.vram_total_mb,
            "measured": self.measured,
            "detail": self.detail,
        }


def host_reading() -> HostReading:
    """VRAM and temperature, or an explicit reason they are unknown."""
    total: float | None = None
    used: float | None = None
    temp: float | None = None
    util: float | None = None
    result = _run(
        ["nvidia-smi", f"--query-gpu={VRAM_QUERY}", "--format=csv,noheader,nounits"]
    )
    if result is not None and result.returncode == 0 and result.stdout.strip():
        parts = [
            part.strip() for part in result.stdout.strip().splitlines()[0].split(",")
        ]
        if len(parts) >= 4:
            total, used = _number(parts[0]), _number(parts[1])
            temp, util = _number(parts[2]), _number(parts[3])
    if total is None and util is None and temp is None:
        sample = budget_mod.sample_gpu()
        return HostReading(
            util_pct=sample.util_pct,
            temp_c=sample.temp_c,
            vram_used_mb=sample.memory_mb,
            vram_total_mb=None,
            measured=sample.measured,
            detail=sample.detail or "nvidia-smi did not report VRAM",
        )
    return HostReading(util, temp, used, total, True, "")


@dataclass(frozen=True)
class DaemonRow:
    name: str
    unit: str
    enabled: bool
    cadence: str
    schedule: str
    approval: str
    gpu_policy: str
    state: str
    pid: int | None = None
    uptime_s: float | None = None
    next_run: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "unit": self.unit,
            "enabled": self.enabled,
            "cadence": self.cadence,
            "schedule": self.schedule,
            "approval": self.approval,
            "gpu_policy": self.gpu_policy,
            "state": self.state,
            "pid": self.pid,
            "uptime_s": self.uptime_s,
            "next_run": self.next_run,
        }


@dataclass(frozen=True)
class ProviderRow:
    name: str
    family: str
    mode: str
    read_only: bool
    counts_against_cap: bool
    installed: bool
    enabled: bool
    optional: bool = False
    reason: str = ""
    capabilities: tuple[str, ...] = ()
    missing_env: tuple[str, ...] = ()
    cooldown_s: int = 0
    failures: int = 0
    latency_ms: int | None = None
    state: str = "ready"

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "family": self.family,
            "mode": self.mode,
            "read_only": self.read_only,
            "counts_against_cap": self.counts_against_cap,
            "installed": self.installed,
            "enabled": self.enabled,
            "optional": self.optional,
            "reason": self.reason,
            "capabilities": list(self.capabilities),
            "missing_env": list(self.missing_env),
            "cooldown_s": self.cooldown_s,
            "failures": self.failures,
            "latency_ms": self.latency_ms,
            "state": self.state,
        }


@dataclass(frozen=True)
class Snapshot:
    persona: str
    mode: str
    perms: str
    gui: str
    route: str
    host: HostReading
    lease: dict[str, Any] | None
    daemon: dict[str, Any]
    daemons: tuple[DaemonRow, ...] = ()
    providers: tuple[ProviderRow, ...] = ()
    units: dict[str, Any] = field(default_factory=dict)
    journal: tuple[dict[str, Any], ...] = ()
    generated_at: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "persona": self.persona,
            "mode": self.mode,
            "perms": self.perms,
            "gui": self.gui,
            "route": self.route,
            "host": self.host.as_dict(),
            "lease": self.lease,
            "daemon": self.daemon,
            "daemons": [row.as_dict() for row in self.daemons],
            "providers": [row.as_dict() for row in self.providers],
            "units": self.units,
            "journal": list(self.journal),
            "generated_at": self.generated_at,
        }

    def to_json(self) -> str:
        return json.dumps(self.as_dict(), default=str)


def _daemon_state(cfg: dict[str, Any]) -> dict[str, Any]:
    state = dict(daemon_mod.load_state(cfg))
    try:
        holder = daemon_mod.lock_holder(cfg)
    except Exception:  # noqa: BLE001 - a status view never fails on a missing lock
        holder = None
    state["lock_holder"] = holder
    state["paused"] = bool(daemon_mod.paused_until(cfg, state))
    state["stop_file"] = str(daemon_mod.stop_file(cfg))
    state["stopped"] = daemon_mod.stop_file(cfg).exists()
    return state


def _lease(cfg: dict[str, Any]) -> dict[str, Any] | None:
    path = sprint_mod.lease_path(cfg)
    payload = sprint_mod.read_lease(path)
    if payload is None:
        return None
    out = dict(payload)
    out["path"] = str(path)
    try:
        expires = datetime.fromisoformat(str(payload.get("expires") or ""))
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        out["expired"] = expires <= datetime.now(UTC)
    except ValueError:
        out["expired"] = None
    return out


def _daemons(
    cfg: dict[str, Any], daemon_state: dict[str, Any]
) -> tuple[DaemonRow, ...]:
    from . import units as units_mod

    try:
        specs = units_mod.load()
    except Exception:  # noqa: BLE001 - a broken declaration is reported by drift/doctor
        specs = []
    holder = daemon_state.get("lock_holder") or {}
    lock_pid = holder.get("pid") if isinstance(holder, dict) else None
    try:
        live = {row["name"]: row for row in units_mod.runtime(specs)}
    except Exception:  # noqa: BLE001 - the page still shows declarations
        live = {}
    rows: list[DaemonRow] = []
    for spec in specs:
        row = live.get(spec.name) or {}
        active = str(row.get("active") or "unknown")
        if active in units_mod.LIVE_STATES:
            state = "running"
        elif active == "failed":
            state = "failed"
        elif active in ("inactive", "deactivating"):
            state = "stopped"
        else:
            state = "unknown"
        pid = row.get("pid")
        if not pid and spec.name == "daemon" and lock_pid:
            state = "running"
            pid = int(lock_pid)
        rows.append(
            DaemonRow(
                name=spec.name,
                unit=spec.unit,
                enabled=spec.enabled,
                cadence=spec.cadence.tier,
                schedule=(
                    spec.cadence.on_calendar
                    if spec.cadence.tier == "cron"
                    else spec.cadence.at
                    if spec.cadence.tier in ("daily_light", "weekly_heavy", "on_demand")
                    else spec.cadence.interval
                ),
                approval=spec.approval,
                gpu_policy=spec.gpu_policy,
                state=state,
                pid=int(pid) if pid else None,
                next_run=row.get("next_run") or daemon_state.get("next_tick_at"),
            )
        )
    if not rows:
        rows.append(
            DaemonRow(
                name="daemon",
                unit="faraday-daemon",
                enabled=False,
                cadence="continuous",
                schedule="60s",
                approval="smart",
                gpu_policy="cpu_only",
                state="running" if lock_pid else "stopped",
                pid=int(lock_pid) if lock_pid else None,
                next_run=daemon_state.get("next_tick_at"),
            )
        )
    return tuple(rows)


def _providers(
    cfg: dict[str, Any], now: datetime | None = None
) -> tuple[ProviderRow, ...]:
    from . import router as router_mod

    try:
        configured = offload_mod.providers(cfg)
    except Exception:  # noqa: BLE001
        return ()
    try:
        secrets = offload_mod.read_secrets(cfg)
    except Exception:  # noqa: BLE001
        secrets = {}
    health = offload_mod.provider_health(cfg, now=now)
    routing = router_mod.load_routing()
    disabled = set(routing.get("disabled") or [])
    rows: list[ProviderRow] = []
    for name, provider in configured.items():
        missing = tuple(offload_mod.missing_env(provider, secrets))
        entry = health.get(name) or {}
        installed = shutil.which(provider.binary) is not None
        cooldown = int(entry.get("cooldown_s") or 0)
        state = "ready"
        reason = ""
        if not installed and provider.optional:
            state = "not-installed"
            reason = "Optional provider; install it only if you want to use it."
        elif not installed:
            state = "missing-binary"
        elif missing:
            state = "missing-env"
        elif cooldown > 0:
            state = "cooldown"
            reason = helper_state.rest_words(entry, now)
        elif name in disabled:
            state = "disabled"
        rows.append(
            ProviderRow(
                name=name,
                family=provider.family,
                mode=provider.mode,
                read_only=provider.read_only,
                counts_against_cap=provider.counts_against_cap,
                installed=installed,
                enabled=name not in disabled,
                optional=provider.optional,
                reason=reason,
                capabilities=tuple(sorted(router_mod.capabilities(provider))),
                missing_env=missing,
                cooldown_s=cooldown,
                failures=int(entry.get("failures") or 0),
                latency_ms=entry.get("latency_ms"),
                state=state,
            )
        )
    return tuple(rows)


def _journal(cfg: dict[str, Any], limit: int = 20) -> tuple[dict[str, Any], ...]:
    from . import work_queue as work_queue_mod

    path = work_queue_mod.journal_path(cfg)
    if not path.is_file():
        return ()
    try:
        raw = path.read_text(encoding="utf-8").splitlines()[-max(1, limit) :]
    except OSError:
        return ()
    out: list[dict[str, Any]] = []
    for line in raw:
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            out.append({"unparsed": line})
            continue
        if isinstance(parsed, dict):
            if parsed.get("ok") is False:
                outcome = str(parsed.get("outcome") or "").strip().lower()
                parsed["dashboard_state"] = (
                    "waiting"
                    if parsed.get("refused") is True or outcome in ("blocked", "refused")
                    else "failed"
                )
            elif parsed.get("ok") is True:
                parsed["dashboard_state"] = "ok"
            out.append(parsed)
    return tuple(out)


def snapshot(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    persona: str = "FARADAY // TECH",
    mode: str = "BUILD",
    perms: str = "SMART",
    route: str | None = None,
) -> Snapshot:
    from . import units as units_mod

    moment = now or datetime.now(UTC)
    daemon_state = _daemon_state(cfg)
    try:
        specs = units_mod.load()
    except Exception:  # noqa: BLE001
        specs = []
    try:
        drift = units_mod.drift(specs)
    except Exception:  # noqa: BLE001
        drift = {"ok": False, "detail": "drift check unavailable"}
    gui = "LOCKED"
    try:
        if desktop_mod.active_grant(cfg):
            gui = "ARMED"
    except Exception:  # noqa: BLE001
        gui = "UNKNOWN"
    chosen = route if route is not None else _first_route(cfg)
    return Snapshot(
        persona=persona,
        mode=mode,
        perms=perms,
        gui=gui,
        route=chosen,
        host=host_reading(),
        lease=_lease(cfg),
        daemon=daemon_state,
        daemons=_daemons(cfg, daemon_state),
        providers=_providers(cfg, now=moment),
        units=drift,
        journal=_journal(cfg),
        generated_at=moment.isoformat(),
    )


def _first_route(cfg: dict[str, Any]) -> str:
    from . import router as router_mod

    try:
        plan = router_mod.plan(cfg)
    except Exception:  # noqa: BLE001
        return DEFAULT_ROUTE
    order = plan.get("order") or []
    return str(order[0]) if order else DEFAULT_ROUTE


def status_line(snap: Snapshot) -> str:
    """The one line the REPL and the dashboard header both show."""
    host = snap.host
    vram = (
        f"{host.vram_used_mb / 1024:.1f}/{host.vram_total_mb / 1024:.1f} GB"
        if host.vram_used_mb is not None and host.vram_total_mb
        else "VRAM ?"
    )
    temp = f"{host.temp_c:.0f}°C" if host.temp_c is not None else "?°C"
    running = sum(1 for row in snap.daemons if row.state == "running")
    return (
        f"{snap.persona} [{snap.mode}] [{snap.perms}] [GUI: {snap.gui}] "
        f"{snap.route or 'no-route'} | VRAM {vram} | {temp} | daemons {running}"
    )


def write_socket(payload: dict[str, Any]) -> dict[str, Any]:
    """Push a snapshot to a listening dashboard, if one is running."""
    from .dashboard import ipc

    return ipc.Publisher().publish(payload)


