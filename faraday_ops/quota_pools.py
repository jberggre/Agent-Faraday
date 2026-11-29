"""Quota-pool tracking, CLI telemetry parsing, and tier/reset-aware routing scores.

Why this exists alongside ``spend.SpendLedger`` and ``budget``:
``spend`` enforces hard dollar caps on pay-per-token APIs and ``budget`` caps daily
local GPU minutes. Subscription and free-tier CLIs work on *resetting bands* (5-hour,
weekly, monthly) where unused capacity evaporates at reset while local GPU minutes and
high-value frontier quotas still need conservation during routine builds.
"""
from __future__ import annotations

import json
import os
import threading
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import memoryfiles

TIER_FREE_CLOUD = "free_cloud"
TIER_SUBSCRIPTION = "subscription"
TIER_PAID_API = "paid_api"
TIER_LOCAL_GPU = "local_gpu"
KNOWN_TIERS = (TIER_FREE_CLOUD, TIER_SUBSCRIPTION, TIER_PAID_API, TIER_LOCAL_GPU)
IMPORTANCE_LEVELS = ("low", "normal", "high", "critical")
CADENCE_HOURS = {
    "5h": 5.0,
    "daily": 24.0,
    "weekly": 168.0,
    "monthly": 720.0,
}
DEFAULT_BURN_WINDOW_HOURS = {
    "5h": 1.0,
    "daily": 4.0,
    "weekly": 12.0,
    "monthly": 48.0,
}

POOLS_FILENAME = "quota_pools.json"
_LOCK = threading.Lock()


def pools_path(
    cfg: dict[str, Any],
    path: str | os.PathLike[str] | None = None,
    *,
    log_dir: str | os.PathLike[str] | None = None,
) -> Path:
    """Path to the persistent quota-pool telemetry state."""
    if path:
        return Path(path)
    if log_dir is not None:
        return Path(log_dir).expanduser().parent / POOLS_FILENAME
    return config_mod.data_dir(cfg) / POOLS_FILENAME


def _parse_iso(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def provider_tier(provider: Any) -> str:
    """Classify a provider into free_cloud, subscription, paid_api, or local_gpu."""
    declared = str(getattr(provider, "tier", "") or "").strip().lower()
    if declared in KNOWN_TIERS:
        return declared
    family = str(getattr(provider, "family", "") or "").strip().lower()
    name = str(getattr(provider, "name", "") or "").strip().lower()
    if family == "local" or bool(getattr(provider, "local_gpu", False)):
        return TIER_LOCAL_GPU
    if (
        name.startswith(("copilot", "antigravity", "claude"))
        or family in ("github", "anthropic")
    ):
        return TIER_SUBSCRIPTION
    return TIER_FREE_CLOUD


def configured_pools(cfg: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Parse ``offload.pools`` into normalized pool specifications keyed by id."""
    offload_cfg = config_mod.get(cfg, "offload", default={}) or {}
    raw = offload_cfg.get("pools") if isinstance(offload_cfg, dict) else None
    out: dict[str, dict[str, Any]] = {}
    items: list[tuple[str, dict[str, Any]]] = []
    if isinstance(raw, dict):
        items = [(str(k), v) for k, v in raw.items() if isinstance(v, dict)]
    elif isinstance(raw, list):
        items = [(str(item.get("id") or item.get("name") or ""), item) for item in raw if isinstance(item, dict)]
    for pool_id, spec in items:
        pid = pool_id.strip()
        if not pid:
            continue
        cadence = str(spec.get("cadence") or "weekly").strip().lower()
        if cadence not in CADENCE_HOURS:
            cadence = "weekly"
        providers = [str(p).strip() for p in (spec.get("providers") or []) if str(p).strip()]
        try:
            limit = float(spec["limit"]) if spec.get("limit") is not None else None
        except (TypeError, ValueError):
            limit = None
        try:
            burn_h = float(spec.get("burn_window_hours") or DEFAULT_BURN_WINDOW_HOURS[cadence])
        except (TypeError, ValueError):
            burn_h = DEFAULT_BURN_WINDOW_HOURS[cadence]
        try:
            burn_pct = float(spec.get("burn_min_remaining_pct", 25.0))
        except (TypeError, ValueError):
            burn_pct = 25.0
        out[pid] = {
            "id": pid,
            "label": str(spec.get("label") or pid),
            "providers": tuple(providers),
            "cadence": cadence,
            "unit": str(spec.get("unit") or "requests"),
            "limit": limit,
            "burn_window_hours": max(0.0, burn_h),
            "burn_min_remaining_pct": max(0.0, min(100.0, burn_pct)),
            "resets_at": str(spec.get("resets_at") or ""),
            "sweep_task": str(spec.get("sweep_task") or "review"),
            "sweep_prompt": str(spec.get("sweep_prompt") or ""),
        }
    return out


def _advance_reset(resets_at: datetime, cadence: str, now: datetime) -> datetime:
    hours = CADENCE_HOURS.get(cadence, 168.0)
    if cadence == "monthly":
        step = timedelta(days=30)
    else:
        step = timedelta(hours=hours)
    nxt = resets_at
    while nxt <= now:
        nxt += step
    return nxt


def load_state(
    cfg: dict[str, Any],
    *,
    path: str | os.PathLike[str] | None = None,
    log_dir: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    target = pools_path(cfg, path, log_dir=log_dir)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    pools = raw.get("pools") if isinstance(raw, dict) and isinstance(raw.get("pools"), dict) else {}
    return {"schema_version": 1, "pools": dict(pools)}


def save_state(
    cfg: dict[str, Any],
    state: dict[str, Any],
    *,
    path: str | os.PathLike[str] | None = None,
    log_dir: str | os.PathLike[str] | None = None,
) -> Path:
    target = pools_path(cfg, path, log_dir=log_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    memoryfiles.write_private(target, json.dumps(state, indent=2, sort_keys=True) + "\n")
    return target


def extract_opencode_json(stdout: str) -> tuple[str, dict[str, Any] | None]:
    """Extract clean assistant text and aggregated usage from ``opencode run --format json``.

    Falls back cleanly to ``(stdout, None)`` when ``stdout`` is plain text or an error trace.
    """
    text_parts: list[str] = []
    usage: dict[str, Any] = {
        "source": "reported",
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "reasoning_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "total_tokens": 0,
        "cost_usd": 0.0,
    }
    saw_json_event = False
    for raw_line in (stdout or "").splitlines():
        line = raw_line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or "type" not in event:
            continue
        saw_json_event = True
        part = event.get("part") if isinstance(event.get("part"), dict) else {}
        etype = str(event.get("type") or "")
        if etype == "text" and isinstance(part.get("text"), str):
            text_parts.append(part["text"])
        elif etype == "step_finish":
            tokens = part.get("tokens") if isinstance(part.get("tokens"), dict) else {}
            cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
            usage["prompt_tokens"] += int(tokens.get("input") or 0)
            usage["completion_tokens"] += int(tokens.get("output") or 0)
            usage["reasoning_tokens"] += int(tokens.get("reasoning") or 0)
            usage["cache_read_tokens"] += int(cache.get("read") or 0)
            usage["cache_write_tokens"] += int(cache.get("write") or 0)
            total = int(tokens.get("total") or 0)
            if total:
                usage["total_tokens"] += total
            else:
                usage["total_tokens"] += int(tokens.get("input") or 0) + int(tokens.get("output") or 0)
            try:
                usage["cost_usd"] = round(usage["cost_usd"] + float(part.get("cost") or 0.0), 6)
            except (TypeError, ValueError):
                pass
    if not saw_json_event:
        return stdout, None
    cleaned = "".join(text_parts).strip()
    return (cleaned or stdout), usage


def extract_copilot_usage(payload: dict[str, Any] | str | Path) -> dict[str, Any] | None:
    """Parse ``copilot --usage-output-file`` JSON into normalized usage counters."""
    data: Any = payload
    if isinstance(payload, (str, Path)):
        try:
            data = json.loads(Path(payload).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
    if not isinstance(data, dict):
        return None
    details = data.get("tokenDetails") if isinstance(data.get("tokenDetails"), dict) else {}

    def _cnt(key: str) -> int:
        node = details.get(key)
        return int(node.get("tokenCount") or 0) if isinstance(node, dict) else 0

    prompt = _cnt("input")
    output = _cnt("output")
    cache_read = _cnt("cache_read")
    cache_write = _cnt("cache_write")
    return {
        "source": "reported",
        "model": str(data.get("currentModel") or ""),
        "prompt_tokens": prompt,
        "completion_tokens": output,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "total_tokens": prompt + output,
        "premium_requests": float(data.get("totalPremiumRequestCost") or 0.0),
        "nano_aiu": int(data.get("totalNanoAiu") or 0),
    }


def _matching_pools(cfg: dict[str, Any], provider_name: str) -> list[dict[str, Any]]:
    return [
        spec for spec in configured_pools(cfg).values() if provider_name in spec["providers"]
    ]


def record_cli_usage(
    cfg: dict[str, Any],
    provider_name: str,
    *,
    usage: dict[str, Any] | None = None,
    ok: bool = True,
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
    log_dir: str | os.PathLike[str] | None = None,
) -> None:
    """Fold one CLI completion (and optional reported usage) into matching quota pools."""
    matches = _matching_pools(cfg, provider_name)
    if not matches and not usage:
        return
    moment = now or datetime.now(UTC)
    with _LOCK:
        state = load_state(cfg, path=path, log_dir=log_dir)
        pools = state.setdefault("pools", {})
        targets = matches or [{"id": provider_name, "cadence": "monthly", "unit": "requests", "limit": None, "resets_at": ""}]
        for spec in targets:
            pid = spec["id"]
            entry = dict(pools.get(pid) or {})
            reset_dt = _parse_iso(entry.get("resets_at") or spec.get("resets_at"))
            if reset_dt is not None and moment >= reset_dt:
                entry["used"] = 0.0
                entry["calls"] = 0
                entry["total_prompt_tokens"] = 0
                entry["total_completion_tokens"] = 0
                entry["total_nano_aiu"] = 0
                entry["resets_at"] = _advance_reset(reset_dt, spec.get("cadence", "weekly"), moment).isoformat()
            elif reset_dt is not None:
                entry["resets_at"] = reset_dt.isoformat()
            unit = str(spec.get("unit") or entry.get("unit") or "requests")
            delta_used = 0.0
            if usage:
                if unit == "requests":
                    delta_used = float(usage.get("premium_requests") if usage.get("premium_requests") is not None else 1.0)
                elif unit == "tokens":
                    delta_used = float(usage.get("total_tokens") or 0)
                elif unit == "usd":
                    delta_used = float(usage.get("cost_usd") or 0.0)
                else:
                    delta_used = 1.0
                entry["total_prompt_tokens"] = int(entry.get("total_prompt_tokens") or 0) + int(usage.get("prompt_tokens") or 0)
                entry["total_completion_tokens"] = int(entry.get("total_completion_tokens") or 0) + int(usage.get("completion_tokens") or 0)
                entry["total_nano_aiu"] = int(entry.get("total_nano_aiu") or 0) + int(usage.get("nano_aiu") or 0)
                if usage.get("model"):
                    entry["last_model"] = str(usage["model"])
                entry["measured"] = True
            elif ok:
                delta_used = 1.0 if unit == "requests" else 0.0
            entry["used"] = round(float(entry.get("used") or 0.0) + delta_used, 6)
            if spec.get("limit") is not None:
                entry["limit"] = spec["limit"]
                if spec["limit"] > 0:
                    entry["remaining_pct"] = round(max(0.0, 100.0 * (1.0 - entry["used"] / spec["limit"])), 2)
            entry["unit"] = unit
            entry["calls"] = int(entry.get("calls") or 0) + 1
            entry["last_provider"] = provider_name
            entry["last_updated"] = moment.isoformat()
            pools[pid] = entry
        save_state(cfg, state, path=path, log_dir=log_dir)


def update_pool_snapshot(
    cfg: dict[str, Any],
    pool_id: str,
    *,
    remaining_pct: float | None = None,
    used: float | None = None,
    limit: float | None = None,
    resets_at: str | None = None,
    measured: bool = True,
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Explicitly record live quota telemetry for a pool (e.g. from /usage or operator status)."""
    moment = now or datetime.now(UTC)
    with _LOCK:
        state = load_state(cfg, path=path)
        pools = state.setdefault("pools", {})
        entry = dict(pools.get(pool_id) or {})
        if used is not None:
            entry["used"] = float(used)
        if limit is not None:
            entry["limit"] = float(limit)
        if remaining_pct is not None:
            entry["remaining_pct"] = round(max(0.0, min(100.0, float(remaining_pct))), 2)
        elif entry.get("limit") and entry.get("used") is not None and float(entry["limit"]) > 0:
            entry["remaining_pct"] = round(max(0.0, 100.0 * (1.0 - float(entry["used"]) / float(entry["limit"]))), 2)
        if resets_at is not None:
            entry["resets_at"] = str(resets_at)
        entry["measured"] = bool(measured)
        entry["last_updated"] = moment.isoformat()
        pools[pool_id] = entry
        save_state(cfg, state, path=path)
        return dict(entry)


def pool_status(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
) -> list[dict[str, Any]]:
    """Return configured pools merged with measured state and pre-reset burn flags."""
    moment = now or datetime.now(UTC)
    specs = configured_pools(cfg)
    recorded = load_state(cfg, path=path).get("pools") or {}
    rows: list[dict[str, Any]] = []
    for pid, spec in specs.items():
        entry = dict(recorded.get(pid) or {})
        measured = bool(entry.get("measured", False))
        remaining = entry.get("remaining_pct")
        if remaining is None and measured and spec["limit"] and spec["limit"] > 0:
            used_val = float(entry.get("used") or 0.0)
            remaining = round(max(0.0, 100.0 * (1.0 - used_val / spec["limit"])), 2)
        reset_dt = _parse_iso(entry.get("resets_at") or spec.get("resets_at"))
        hours_left = ((reset_dt - moment).total_seconds() / 3600.0) if reset_dt is not None else None
        burn = bool(
            measured
            and remaining is not None
            and float(remaining) >= spec["burn_min_remaining_pct"]
            and hours_left is not None
            and 0.0 <= hours_left <= spec["burn_window_hours"]
        )
        rows.append(
            {
                **spec,
                "used": float(entry.get("used") or 0.0),
                "remaining_pct": remaining,
                "resets_at": reset_dt.isoformat() if reset_dt is not None else spec.get("resets_at", ""),
                "hours_to_reset": round(hours_left, 2) if hours_left is not None else None,
                "measured": measured,
                "burn_active": burn,
                "calls": int(entry.get("calls") or 0),
                "last_model": str(entry.get("last_model") or ""),
                "last_updated": str(entry.get("last_updated") or ""),
                "total_prompt_tokens": int(entry.get("total_prompt_tokens") or 0),
                "total_completion_tokens": int(entry.get("total_completion_tokens") or 0),
                "total_nano_aiu": int(entry.get("total_nano_aiu") or 0),
            }
        )
    return rows


def pre_reset_sweep_candidates(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
) -> list[dict[str, Any]]:
    """Pools currently inside their pre-reset burn window with measured remaining quota."""
    return [row for row in pool_status(cfg, now=now, path=path) if row.get("burn_active")]


def priority_key(
    cfg: dict[str, Any],
    provider: Any,
    *,
    task: str | None = None,
    importance: str | None = None,
    need: Sequence[str] = (),
    pools: Sequence[dict[str, Any]] | None = None,
    now: datetime | None = None,
) -> tuple[int, int, int, int]:
    """Compute `(burn_rank, mode_rank, tier_rank, task_rank)` for ordering eligible providers.

    Lower tuple sorts earlier. Preserves legacy `strengths`/`weak_at` ordering when
    neither `importance` nor an active burn pool applies.
    """
    strengths = getattr(provider, "strengths", ()) or ()
    weak_at = getattr(provider, "weak_at", ()) or ()
    if task is None:
        task_rank = 1
    elif task in strengths:
        task_rank = 0
    elif task in weak_at:
        task_rank = 2
    else:
        task_rank = 1

    tier = provider_tier(provider)
    wanted = {str(item).strip().lower() for item in need}
    want_local = "local" in wanted
    want_interactive = "interactive" in wanted
    mode = str(getattr(provider, "mode", "batch") or "batch").strip().lower()
    mode_rank = 0 if (mode == "batch" or want_interactive) else 1
    name = str(getattr(provider, "name", "") or "")
    active_pools = pools if pools is not None else pool_status(cfg, now=now)
    is_burning = any(row.get("burn_active") and name in (row.get("providers") or ()) for row in active_pools)
    burn_rank = 0 if is_burning else 1

    imp = str(importance or "").strip().lower()
    if imp not in IMPORTANCE_LEVELS:
        # Preserve legacy chain / routing.order tie-breaking when callers omit importance.
        return (burn_rank, 0, 0, task_rank)

    if want_local and tier == TIER_LOCAL_GPU:
        return (burn_rank, mode_rank, 0, task_rank)

    high = imp in ("high", "critical")
    if high:
        # High-importance tasks spend frontier/subscription pools before free tiers, and local last.
        order_map = {
            TIER_SUBSCRIPTION: 0,
            TIER_PAID_API: 1,
            TIER_FREE_CLOUD: 2,
            TIER_LOCAL_GPU: 4,
        }
        return (burn_rank, mode_rank, order_map.get(tier, 3), task_rank)

    # Low/normal importance: conserve high-burn frontier subscriptions (antigravity/claude) and
    # local GPU; spend free cloud tiers first and coding subscriptions (copilot) cleanly right beside them.
    is_coding_sub = tier == TIER_SUBSCRIPTION and name.startswith("copilot")
    if tier == TIER_FREE_CLOUD:
        tier_rank = 0
    elif is_coding_sub:
        tier_rank = 1
    elif tier == TIER_SUBSCRIPTION:
        tier_rank = 2
    elif tier == TIER_PAID_API:
        tier_rank = 3
    else:
        tier_rank = 4
    # Within free/normal tiers, let matching strengths win cleanly before tier-1 vs tier-0 ties.
    return (burn_rank, mode_rank, tier_rank, task_rank)
