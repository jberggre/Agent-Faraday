"""Faraday's built-in usage monitor: CodeMode's provider readers, started with Faraday.

A check ("ping") asks a provider's own usage page how much of each allowance is used. It sends no model
request and spends no tokens, but providers rate-limit those pages, so the monitor checks sparingly:

* once when Faraday starts (``ping_on_startup``);
* while Faraday is running helpers, only for the providers those helpers use, and only when one seems
  to stall (a run going longer than ``stall_after_min``, or resting after a rate limit or failures) or
  to run low (its last reading at ``low_at_percent`` or more), at most once per
  ``min_minutes_between_checks`` (60 by default);
* on a timer only if the owner turns ``auto_ping`` on (off by default, as it was in the widget);
* when the owner presses Check now.

With ``use_all_paid_usage`` on, `pace` turns the last readings into a push/keep/hold verdict for each
paid helper (see `pacing`), and the router moves pushed helpers forward.

Every setting lives in the ``usage_monitor`` section of config.yaml, the file the Settings page writes.
"""
from __future__ import annotations

import contextlib
import json
import os
import tempfile
import threading
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from .. import config as config_mod
from .. import paths
from . import pacing
from .codemode import providers as codemode_providers
from .codemode.model import ProviderUsage

FILE = "usage_monitor.json"
TICK_S = 60.0
PACE_MAX_AGE = timedelta(hours=2)  # older than this, a reading may hide spending since: never push on it
RECENT_RUN = timedelta(hours=1)
PAID_IDS = frozenset({"claude", "codex", "cursor", "copilot", "antigravity"})
LABELS = {
    "claude": "Claude", "codex": "Codex", "cursor": "Cursor", "copilot": "GitHub Copilot",
    "antigravity": "Antigravity", "freebuff": "Freebuff",
}
# Helper-name prefix -> (CodeMode reading, bucket label). First match wins, so the longer names come first.
MATCH = (
    ("antigravity-sonnet", "antigravity", "Claude/GPT"),
    ("antigravity-opus", "antigravity", "Claude/GPT"),
    ("antigravity-gpt", "antigravity", "Claude/GPT"),
    ("antigravity", "antigravity", "Gemini"),
    ("agy", "antigravity", "Gemini"),
    ("claude", "claude", ""),
    ("codex", "codex", ""),
    ("copilot", "copilot", ""),
    ("cursor", "cursor", ""),
    ("freebuff", "freebuff", ""),
)
DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "ping_on_startup": True,
    "auto_ping": False,
    "auto_ping_every_min": 15,
    "check_when_stalled_or_low": True,
    "min_minutes_between_checks": 60,
    "stall_after_min": 20,
    "low_at_percent": 80,
    "use_all_paid_usage": False,
}
_LIMITS = {
    "auto_ping_every_min": (1, 1440),
    "min_minutes_between_checks": (1, 1440),
    "stall_after_min": (1, 1440),
    "low_at_percent": (1, 100),
}
_LOCK = threading.Lock()

Fetch = Callable[[dict[str, Any]], ProviderUsage]


def settings(cfg: dict[str, Any]) -> dict[str, Any]:
    raw = config_mod.get(cfg, "usage_monitor", default={}) or {}
    raw = raw if isinstance(raw, dict) else {}
    found = dict(DEFAULTS)
    for key, default in DEFAULTS.items():
        value = raw.get(key)
        if isinstance(default, bool):
            if isinstance(value, bool):
                found[key] = value
        elif isinstance(value, int) and not isinstance(value, bool):
            low, high = _LIMITS[key]
            if low <= value <= high:
                found[key] = value
    return found


def match(cfg: dict[str, Any], name: str) -> tuple[str, str] | None:
    """Which CodeMode reading (and which of its buckets) a helper spends, or None."""
    raw = config_mod.get(cfg, "usage_monitor", "match", default={}) or {}
    chosen = raw.get(name) if isinstance(raw, dict) else None
    if isinstance(chosen, str) and chosen.strip():
        reading, _, bucket = chosen.strip().partition(":")
        return (reading, bucket) if reading in LABELS else None
    for prefix, reading, bucket in MATCH:
        if name == prefix or name.startswith(prefix + "-"):
            return reading, bucket
    return None


def _helpers(cfg: dict[str, Any]) -> dict[str, Any]:
    from .. import offload

    try:
        found = offload.providers(cfg)
    except offload.OffloadError:
        return {}
    return {name: spec for name, spec in found.items() if not spec.blocked_reason}


def sources(cfg: dict[str, Any]) -> dict[str, list[str]]:
    """CodeMode reading -> the connected helpers that spend it. Only these are ever checked."""
    found: dict[str, list[str]] = {}
    for name in _helpers(cfg):
        matched = match(cfg, name)
        if matched:
            found.setdefault(matched[0], []).append(name)
    return found


def _moment(value: Any) -> datetime | None:
    try:
        found = datetime.fromisoformat(value) if isinstance(value, str) and value else None
    except ValueError:
        return None
    return found.replace(tzinfo=UTC) if found is not None and found.tzinfo is None else found


def load_state() -> dict[str, Any]:
    try:
        data = json.loads(paths.state_file(FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(state: dict[str, Any]) -> None:
    target = paths.state_file(FILE)
    fd, tmp = tempfile.mkstemp(prefix=".usage_monitor.", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2, sort_keys=True)
        os.replace(tmp, target)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _tightest(entry: dict[str, Any]) -> float:
    used = [w.get("percent") for w in entry.get("windows") or [] if isinstance(w.get("percent"), int | float)]
    return max(used) if used else 0.0


def due(
    cfg: dict[str, Any],
    state: dict[str, Any],
    *,
    now: datetime,
    startup: bool,
    active: Iterable[dict[str, Any]],
    last_runs: dict[str, datetime],
    health: dict[str, dict[str, Any]],
) -> tuple[list[str], str]:
    """Which readings to check now, and why. Asks nothing and writes nothing."""
    found = settings(cfg)
    if not found["enabled"]:
        return [], ""
    readings = sources(cfg)
    every = sorted(readings)
    if startup:
        return (every, "startup") if found["ping_on_startup"] else ([], "")
    last = _moment(state.get("last_check"))
    gone_min = (now - last).total_seconds() / 60.0 if last else float("inf")
    if found["auto_ping"] and gone_min >= found["auto_ping_every_min"]:
        return every, "timer"
    runs = list(active)
    if not found["check_when_stalled_or_low"] or not runs or gone_min < found["min_minutes_between_checks"]:
        return [], ""

    owner = {name: reading for reading, names in readings.items() for name in names}
    started: dict[str, float] = {}
    for run in runs:
        name = str(run.get("provider") or "")
        started[name] = min(started.get(name, float("inf")), float(run.get("started") or now.timestamp()))
    in_use = set(started) | {name for name, at in last_runs.items() if now - at <= RECENT_RUN}
    stalled: set[str] = set()
    low: set[str] = set()
    paced: set[str] = set()
    kept = state.get("readings") or {}
    for name in sorted(in_use):
        reading = owner.get(name)
        if reading is None:
            continue  # nothing CodeMode can read for this helper
        entry = health.get(name) or {}
        long_run = name in started and now.timestamp() - started[name] >= 60.0 * found["stall_after_min"]
        if long_run or int(entry.get("cooldown_s") or 0) > 0 or entry.get("out_of_quota") or int(entry.get("failures") or 0) >= 2:
            stalled.add(reading)
        last_reading = kept.get(reading) or {}
        if _tightest(last_reading) >= found["low_at_percent"]:
            low.add(reading)
        taken = _moment(last_reading.get("captured_at"))
        if found["use_all_paid_usage"] and reading in PAID_IDS and (taken is None or now - taken > PACE_MAX_AGE):
            paced.add(reading)
    picked = sorted(stalled | low | paced)
    why = " and ".join(word for word, group in (("stalling", stalled), ("running low", low), ("pacing", paced)) if group)
    return picked, why


def _window_dict(window: Any) -> dict[str, Any]:
    return {
        "label": window.label, "percent": window.used_percent(), "used": window.used, "limit": window.limit,
        "unit": window.unit, "resets_at": window.resets_at.isoformat() if window.resets_at else "",
        "unlimited": bool(window.unlimited), "note": window.note,
    }


def check(
    cfg: dict[str, Any],
    ids: Iterable[str],
    *,
    reason: str,
    fetch: Fetch = codemode_providers.fetch_provider,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Ask each named provider once and keep what it said. A failure keeps the last good numbers."""
    moment = now or datetime.now(UTC)
    with _LOCK:
        state = load_state()
        readings = dict(state.get("readings") or {})
        for reading in ids:
            if reading not in LABELS:
                continue
            # Only the type, id and label: a token or command never comes from settings into a reader.
            usage = fetch({"type": reading, "id": reading, "label": LABELS[reading]})
            old = readings.get(reading) or {}
            if usage.error and old.get("windows"):
                entry = {**old, "error": usage.error, "hint": usage.hint}
            else:
                entry = {
                    "label": usage.label or LABELS[reading], "plan": usage.plan, "error": usage.error,
                    "hint": usage.hint, "captured_at": moment.isoformat(),
                    "windows": [_window_dict(w) for w in usage.windows],
                }
            readings[reading] = entry
        state = {**state, "readings": readings, "last_check": moment.isoformat(), "last_reason": reason}
        _save_state(state)
    return state


def rows(state: dict[str, Any]) -> list[dict[str, Any]]:
    """The readings in the shape `usage_widget` serves to the usage page and the router."""
    found = []
    for reading, entry in sorted((state.get("readings") or {}).items()):
        windows = [w for w in entry.get("windows") or [] if isinstance(w, dict)]
        rated = [w for w in windows if isinstance(w.get("percent"), int | float)]
        tight = max(rated, key=lambda w: w["percent"]) if rated else {}
        found.append({
            "id": reading, "name": str(entry.get("label") or LABELS.get(reading, reading)),
            "used_percent": tight.get("percent"), "window": str(tight.get("label") or ""),
            "resets_at": str(tight.get("resets_at") or ""),
            "unlimited": any(w.get("unlimited") is True for w in windows),
            "old": bool(entry.get("error")) and bool(windows), "problem": str(entry.get("error") or ""),
            "fresh": not entry.get("error"), "made_at": str(entry.get("captured_at") or ""),
        })
    return found


def _paid(cfg: dict[str, Any], spec: Any, reading: str) -> bool:
    from .. import quota_pools

    tier = quota_pools.provider_tier(spec)
    return tier in (quota_pools.TIER_SUBSCRIPTION, quota_pools.TIER_PAID_API) or reading in PAID_IDS


def pace(
    cfg: dict[str, Any], names: Iterable[str], *, now: datetime, state: dict[str, Any] | None = None
) -> dict[str, pacing.Decision]:
    """Push, keep or hold for each paid helper among `names`. Empty unless use_all_paid_usage is on."""
    found = settings(cfg)
    if not (found["enabled"] and found["use_all_paid_usage"]):
        return {}
    helpers = _helpers(cfg)
    kept = (state if state is not None else load_state()).get("readings") or {}
    decided: dict[str, pacing.Decision] = {}
    for name in names:
        matched = match(cfg, name)
        if name not in helpers or matched is None or not _paid(cfg, helpers[name], matched[0]):
            continue
        reading, bucket = matched
        entry = kept.get(reading) or {}
        raw = [w for w in entry.get("windows") or [] if isinstance(w, dict)]
        if bucket:
            mine = [w for w in raw if bucket.lower() in str(w.get("label") or "").lower()]
            raw = mine or raw  # an unknown bucket name: judge by every window, which is the cautious side
        windows = [pacing.Window(str(w.get("label") or ""), w.get("percent"), _moment(w.get("resets_at"))) for w in raw]
        decision = pacing.decide(windows, now=now)
        taken = _moment(entry.get("captured_at"))
        if decision.verdict == "push" and (taken is None or now - taken > PACE_MAX_AGE):
            decision = pacing.Decision("keep", "the last reading is too old to spend more on", decision.week_target)
        decided[name] = decision
    return decided


def _active() -> list[dict[str, Any]]:
    from .. import active_agents

    return active_agents.active()


def _last_runs(cfg: dict[str, Any]) -> dict[str, datetime]:
    from .. import offload_state

    found: dict[str, datetime] = {}
    for name, entry in (offload_state.load_state(cfg).get("providers") or {}).items():
        at = _moment(entry.get("last_run")) if isinstance(entry, dict) else None
        if at is not None:
            found[str(name)] = at
    return found


def _health(cfg: dict[str, Any]) -> dict[str, dict[str, Any]]:
    from .. import offload_state

    return offload_state.provider_health(cfg)


class Monitor:
    """The background loop. One per Faraday control service; `tick` is the whole decision."""

    def __init__(
        self,
        cfg: dict[str, Any],
        *,
        fetch: Fetch = codemode_providers.fetch_provider,
        active: Callable[[], list[dict[str, Any]]] = _active,
        last_runs: Callable[[], dict[str, datetime]] | None = None,
        health: Callable[[], dict[str, dict[str, Any]]] | None = None,
        interval: float = TICK_S,
    ) -> None:
        self.cfg = cfg
        self.fetch = fetch
        self.active = active
        self.last_runs = last_runs or (lambda: _last_runs(cfg))
        self.health = health or (lambda: _health(cfg))
        self.interval = max(1.0, float(interval))
        self.started = False
        self.errors: list[str] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def tick(self, now: datetime | None = None) -> list[str]:
        moment = now or datetime.now(UTC)
        try:
            ids, why = due(
                self.cfg, load_state(), now=moment, startup=not self.started,
                active=self.active(), last_runs=self.last_runs(), health=self.health(),
            )
            self.started = True
            if ids:
                check(self.cfg, ids, reason=why, fetch=self.fetch, now=moment)
            return ids
        except Exception as exc:  # noqa: BLE001 - a broken reader must never stop Faraday
            self.started = True
            self.errors = [*self.errors[-9:], f"{type(exc).__name__}: {exc}"]
            return []

    def start(self) -> None:
        if not settings(self.cfg)["enabled"] or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="faraday-usage-monitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _loop(self) -> None:
        while True:
            self.tick()
            if self._stop.wait(self.interval):
                return


def status(cfg: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    """What the App shows above the usage table: how the monitor checks and what it last did."""
    moment = now or datetime.now(UTC)
    found = settings(cfg)
    state = load_state()
    helpers = _helpers(cfg)
    paced = pace(cfg, list(helpers), now=moment, state=state)
    return {
        "enabled": found["enabled"],
        "settings": found,
        "last_check": str(state.get("last_check") or ""),
        "last_reason": str(state.get("last_reason") or ""),
        "checked": sorted(sources(cfg)),
        "pace": {name: {"verdict": d.verdict, "reason": d.reason} for name, d in sorted(paced.items())},
        "at": moment.isoformat(timespec="seconds"),
    }
