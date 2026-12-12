"""Dashboard -> Usage: what is left with every connected provider, and when it resets.

One rule decides how a number is kept fresh: what the check costs.

* A free source is read again whenever the page asks: the local GPU counters, the measured pools, and the
  last readings of the built-in usage monitor (`faraday_ops.usage_monitor`, which decides by itself, and
  sparingly, when to ask the providers; Check now asks them once). The separate CodeMode widget's
  loopback page is read only when the built-in monitor is off or has nothing yet.
* A paid check asks the provider a real question and so spends a little of the owner's tokens or quota.
  It never runs by itself. The page shows the value from the last click with the time it was taken, and a
  Refresh button. `snapshot` has no way to call a paid check: it only reads what `refresh` kept.
"""
from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from .. import budget as budget_mod
from .. import offload, paths, quota_pools
from .. import usage_widget as usage_widget_mod
from ..usage_monitor import monitor as monitor_mod

FILE = "usage_checks.json"
WIDGET_HOW_TO = (
    "Start the CodeMode widget on this computer and turn on its Local usage endpoint (port 8787). "
    "Faraday only reads it; it does not start it."
)

PaidCheck = Callable[[dict[str, Any], str], dict[str, Any]]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _kept() -> dict[str, dict[str, Any]]:
    try:
        data = json.loads((paths.home() / "state" / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def _keep(data: dict[str, dict[str, Any]]) -> None:
    target = paths.state_file(FILE)
    fd, tmp = tempfile.mkstemp(prefix=".usage_checks.", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
        os.replace(tmp, target)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _default_check(cfg: dict[str, Any], name: str) -> dict[str, Any]:
    from . import helper_signin

    return helper_signin.check(cfg, name)


def _paid_helpers(cfg: dict[str, Any]) -> list[Any]:
    try:
        specs = offload.providers(cfg)
    except offload.OffloadError:
        return []
    return [p for p in specs.values() if not p.blocked_reason and p.family != "local" and not p.local_gpu]


def _gpu_row(cfg: dict[str, Any]) -> dict[str, Any] | None:
    try:
        day = budget_mod.local_day(cfg)
        cap = float(budget_mod.daily_cap(cfg))
        spent = float(budget_mod.spent_minutes(budget_mod.load_state(cfg), day))
    except Exception:  # noqa: BLE001 - a broken budget file must not hide the other rows
        return None
    left = max(0.0, cap - spent)
    tomorrow = (datetime.now().astimezone() + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return {
        "id": "gpu", "label": "Computer time (GPU)", "source": "local counters", "check_cost": "free", "auto": True,
        "can_refresh": False, "state": "ready", "used_percent": round(100.0 * spent / cap, 1) if cap > 0 else None,
        "remaining_percent": round(100.0 * left / cap, 1) if cap > 0 else None,
        "remaining_text": f"{round(left)} min left today", "window": "per day", "resets_at": tomorrow.isoformat(timespec="minutes"),
        "checked_at": _now(), "detail": "",
    }


def _widget_rows(cfg: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    answer = usage_widget_mod.read(cfg)
    built_in = answer.get("source") == "built-in"
    status = {"ok": bool(answer.get("ok")), "reason": str(answer.get("reason") or ""), "how_to": "",
              "source": "built-in" if built_in else "widget"}
    if not status["ok"] and status["reason"] != "off" and not built_in:
        status["how_to"] = WIDGET_HOW_TO
    rows: list[dict[str, Any]] = []
    for item in answer.get("rows") or []:
        used = item.get("used_percent")
        rows.append({
            "id": f"codemode:{item['id']}", "label": item.get("name") or item["id"],
            "source": "Usage monitor" if built_in else "CodeMode widget",
            "check_cost": "free", "auto": True, "can_refresh": False,
            "state": "problem" if item.get("problem") else ("older" if item.get("old") else "ready"),
            "used_percent": used, "remaining_percent": round(100.0 - used, 1) if isinstance(used, int | float) else None,
            "remaining_text": "no limit" if item.get("unlimited") else "",
            "window": item.get("window") or "", "resets_at": item.get("resets_at") or "",
            "checked_at": item.get("made_at") or "", "detail": item.get("problem") or ("older reading" if item.get("old") else ""),
        })
    return rows, status


def _pool_rows(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        pools = quota_pools.pool_status(cfg)
    except Exception:  # noqa: BLE001
        return []
    rows = []
    for pool in pools:
        remaining = pool.get("remaining_pct")
        rows.append({
            "id": f"pool:{pool.get('id')}", "label": str(pool.get("label") or pool.get("id")), "source": "Faraday's own count",
            "check_cost": "free", "auto": True, "can_refresh": False,
            "state": "ready" if pool.get("measured") else "unknown",
            "used_percent": round(100.0 - remaining, 1) if isinstance(remaining, int | float) else None,
            "remaining_percent": remaining if isinstance(remaining, int | float) else None, "remaining_text": "",
            "window": str(pool.get("cadence") or ""), "resets_at": str(pool.get("resets_at") or ""),
            "checked_at": str(pool.get("last_updated") or ""),
            "detail": "" if pool.get("measured") else "Not measured yet; it fills in as Faraday uses this pool.",
        })
    return rows


def _helper_row(provider: Any, kept: dict[str, Any]) -> dict[str, Any]:
    entry = kept.get(provider.name) or {}
    state = str(entry.get("state") or "unknown") if entry else "unknown"
    return {
        "id": provider.name, "label": provider.name, "source": "asks the provider one tiny question",
        "check_cost": "paid", "auto": False, "can_refresh": True, "state": state,
        "used_percent": None, "remaining_percent": None, "remaining_text": "", "window": "",
        "resets_at": str(entry.get("resets_at") or ""), "checked_at": str(entry.get("checked_at") or ""),
        "detail": str(entry.get("detail") or ("Not checked yet. Refresh asks it one tiny question, which uses a little of its allowance." if not entry else "")),
    }


def snapshot(cfg: dict[str, Any], *, check: PaidCheck = _default_check) -> dict[str, Any]:
    """Every row. Reads free sources now and paid ones from what was kept; `check` is never called here."""
    del check  # accepted so callers and tests can prove it stays unused
    kept = _kept()
    rows: list[dict[str, Any]] = []
    gpu = _gpu_row(cfg)
    if gpu:
        rows.append(gpu)
    widget_rows, widget = _widget_rows(cfg)
    rows.extend(widget_rows)
    rows.extend(_pool_rows(cfg))
    rows.extend(_helper_row(p, kept) for p in _paid_helpers(cfg))
    return {"ok": True, "at": _now(), "rows": rows, "codemode": widget, "monitor": monitor_mod.status(cfg)}


def check_now(cfg: dict[str, Any], *, fetch: monitor_mod.Fetch | None = None) -> dict[str, Any]:
    """The owner pressed Check now: ask every connected provider's usage page once, then show the page.

    A usage page answers how much is used; it is not a model request, so this spends no tokens.
    """
    if not monitor_mod.settings(cfg)["enabled"]:
        return {"ok": False, "reason": "The usage monitor is off. Turn it on in Settings, Usage monitor."}
    readers = sorted(monitor_mod.sources(cfg))
    monitor_mod.check(cfg, readers, reason="asked", **({"fetch": fetch} if fetch else {}))
    usage_widget_mod.reset()
    return snapshot(cfg)


def refresh(cfg: dict[str, Any], provider: str, *, check: PaidCheck = _default_check) -> dict[str, Any]:
    """Run the paid check for exactly one provider the owner clicked, keep the answer, and return its row."""
    named = str(provider or "")
    target = next((p for p in _paid_helpers(cfg) if p.name == named), None)
    if target is None:
        return {"ok": False, "reason": "That provider has no check that costs anything, or it is not connected."}
    entry: dict[str, Any]
    try:
        answer = check(cfg, target.name)
        ok = bool(answer.get("ok"))
        entry = {
            "state": str(answer.get("state") or ("ready" if ok else "unknown")),
            "detail": str(answer.get("reason") or ""), "checked_at": _now(),
        }
    except Exception as exc:  # noqa: BLE001 - the failure is the answer
        ok = False
        entry = {"state": "unknown", "detail": f"The check failed: {exc}", "checked_at": _now()}
    kept = _kept()
    kept[target.name] = entry
    _keep(kept)
    return {"ok": ok, "row": _helper_row(target, kept), "reason": "" if ok else entry["detail"]}
