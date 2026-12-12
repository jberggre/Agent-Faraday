"""How much of each AI allowance is used, for the usage page and the router.

Faraday's built-in usage monitor (`faraday_ops.usage_monitor`) answers first. The separate CodeMode
desktop widget's loopback page is still read when the owner turns `usage_widget` on and the built-in
monitor has nothing yet or is turned off. Either way the numbers stay on this computer.
"""
from __future__ import annotations

import http.client
import json
import math
import threading
import time
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any

from . import config as config_mod

DEFAULT_URL = "http://127.0.0.1:8787/usage.json"
MAX_BYTES = 1_000_000
KEEP_S = 60.0
FRESH_S = 1800.0
_LOCK = threading.Lock()
_kept: dict[str, tuple[float, dict[str, Any]]] = {}


def reset() -> None:
    with _LOCK:
        _kept.clear()


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def _fetch(url: str) -> bytes:
    # No proxy either: these are the owner's own numbers, and they stay on this computer.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Stay)
    with opener.open(url, timeout=2) as reply:
        return reply.read(MAX_BYTES + 1)


def _here(url: Any) -> bool:
    try:
        parts = urllib.parse.urlsplit(url if isinstance(url, str) else "")
        return (
            parts.scheme == "http" and parts.hostname in {"127.0.0.1", "localhost", "::1"}
            and parts.username is None and parts.password is None and parts.port != 0
        )
    except ValueError:
        return False


def _text(value: Any, limit: int) -> str:
    text = value if isinstance(value, str) else ""
    return "".join(char for char in text if char.isprintable())[:limit]


def _moment(value: Any) -> datetime | None:
    try:
        found = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return found.replace(tzinfo=UTC) if found is not None and found.tzinfo is None else found


def _percent(window: dict[str, Any]) -> float | None:
    value = window.get("percent")
    if value is None:
        # Request-count windows carry used and limit and leave percent empty.
        used, limit = window.get("used"), window.get("limit")
        numbers = (used, limit)
        if all(isinstance(n, int | float) and not isinstance(n, bool) and math.isfinite(n) for n in numbers) and limit > 0:
            value = 100.0 * used / limit
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return float(value) if 0 <= value <= 1000 else None


def _row(provider: Any, made: datetime | None) -> dict[str, Any] | None:
    if not isinstance(provider, dict) or not isinstance(provider.get("provider_id"), str):
        return None
    windows = provider.get("windows")
    windows = [w for w in windows if isinstance(w, dict)] if isinstance(windows, list) else []
    used = [(value, w) for w in windows if (value := _percent(w)) is not None]
    most, window = max(used, key=lambda pair: pair[0]) if used else (None, {})
    taken = _moment(provider.get("captured_at"))
    return {
        "id": _text(provider["provider_id"], 40), "name": _text(provider.get("label"), 60), "used_percent": most,
        "window": _text(window.get("label"), 60), "resets_at": _text(window.get("resets_at"), 40),
        "unlimited": any(w.get("unlimited") is True for w in windows),
        "old": provider.get("from_cache") is not False and bool(provider.get("from_cache")),
        "problem": _text(provider.get("error"), 200),
        "fresh": made is not None and taken is not None and abs((taken - made).total_seconds()) < FRESH_S,
        "made_at": made.isoformat() if made else "",
    }


def _read(url: str) -> dict[str, Any]:
    def no(reason: str) -> dict[str, Any]:
        return {"ok": False, "reason": reason, "rows": []}

    try:
        raw = _fetch(url)
    except (OSError, http.client.HTTPException):
        return no("the widget is not answering")
    if len(raw) > MAX_BYTES:
        return no("the widget's answer is too long")
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return no("the widget's answer could not be read")
    if not isinstance(data, dict) or data.get("app") != "CodeMode" or not isinstance(data.get("providers"), list):
        return no("that is not the CodeMode widget")
    made = _moment(data.get("generated_at"))
    rows = [row for provider in data["providers"] if (row := _row(provider, made)) is not None]
    return {"ok": True, "reason": "", "rows": rows[:20]}


def read(cfg: dict[str, Any]) -> dict[str, Any]:
    """What each provider has used, or why that is not known: the built-in monitor first, then the widget."""
    from .usage_monitor import monitor

    widget_on = config_mod.get(cfg, "usage_widget", "enabled", default=False) is True
    if monitor.settings(cfg)["enabled"]:
        found = monitor.rows(monitor.load_state())
        if found:
            return {"ok": True, "reason": "", "rows": found[:20], "source": "built-in"}
        if not widget_on:
            return {"ok": False, "reason": "not checked yet", "rows": [], "source": "built-in"}
    if not widget_on:
        return {"ok": False, "reason": "off", "rows": []}
    url = config_mod.get(cfg, "usage_widget", "url", default=DEFAULT_URL)
    if not _here(url):
        return {"ok": False, "reason": "the address must be on this computer", "rows": []}
    with _LOCK:
        kept = _kept.get(url)
        if kept is None or time.monotonic() - kept[0] > KEEP_S:
            kept = _kept[url] = (time.monotonic(), _read(url))
    return kept[1]


def spent(cfg: dict[str, Any], *, now: datetime | None = None) -> dict[str, str]:
    """Providers with nothing left, going by a fresh reading, and why."""
    said = {}
    for row in read(cfg)["rows"]:
        if row["old"] or row["problem"] or not row["fresh"] or (row["used_percent"] or 0) < 100:
            continue
        resets, made = _moment(row["resets_at"]), _moment(row["made_at"])
        moment = now or datetime.now(UTC)
        if made is None or abs((moment - made).total_seconds()) >= FRESH_S or (resets is not None and resets <= moment):
            continue  # the widget stopped updating, or the limit is back
        until = f" until {resets.date().isoformat()}" if resets is not None else ""
        said[row["id"]] = f"{row['name']}: {row['window']} is used up{until}"
    return said
