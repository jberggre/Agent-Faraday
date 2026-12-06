"""Proactive pings — finished / needs_decision / blocked notifications.

Quiet-hours hold, D2 outbound guard enforcement, deferred-ping queue,
and a PWA push-hook callback.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from . import config as config_mod

PING_LABELS = {
    "finished": "Finished",
    "needs_decision": "Needs your decision",
    "blocked": "Blocked",
}


# ------------------------------------------------------------------ push hooks

_push_hooks_lock = threading.Lock()
_PUSH_HOOKS: list[Callable[[dict[str, Any]], Any]] = []


def register_push_hook(cb: Callable[[dict[str, Any]], Any]) -> None:
    """Register a callback that receives every proactive ping payload."""
    with _push_hooks_lock:
        if cb not in _PUSH_HOOKS:
            _PUSH_HOOKS.append(cb)


def unregister_push_hook(cb: Callable[[dict[str, Any]], Any]) -> None:
    """Unregister a previously registered push-hook callback."""
    with _push_hooks_lock:
        try:
            _PUSH_HOOKS.remove(cb)
        except ValueError:
            pass


def _active_push_hooks() -> list[Callable[[dict[str, Any]], Any]]:
    """Return a snapshot of the active push-hook list."""
    with _push_hooks_lock:
        return list(_PUSH_HOOKS)


# ------------------------------------------------------------------ quiet hours

def in_quiet_hours(now: datetime, quiet_hours: str) -> bool:
    """Return True when *now* falls inside the ``HH:MM-HH:MM`` window.

    Returns ``False`` for blank or unparseable windows (quiet-hours off).
    Handles overnight ranges where start > end.
    """
    if not quiet_hours or not quiet_hours.strip():
        return False

    quiet_hours = quiet_hours.strip()
    parts = quiet_hours.split("-")
    if len(parts) != 2:
        return False

    try:
        start_h, start_m = (int(p) for p in parts[0].split(":"))
        end_h, end_m = (int(p) for p in parts[1].split(":"))
    except (ValueError, TypeError):
        return False

    if not (0 <= start_h <= 23 and 0 <= start_m <= 59):
        return False
    if not (0 <= end_h <= 23 and 0 <= end_m <= 59):
        return False

    start_minutes = start_h * 60 + start_m
    end_minutes = end_h * 60 + end_m
    now_minutes = now.hour * 60 + now.minute

    if start_minutes == end_minutes:
        # Identical boundaries → treat as "always quiet" (edge case).
        return True

    if start_minutes > end_minutes:
        # Overnight range: e.g. 22:00-07:00
        return now_minutes >= start_minutes or now_minutes < end_minutes
    else:
        # Daytime range: e.g. 12:00-13:00
        return start_minutes <= now_minutes < end_minutes


# ------------------------------------------------------------------ deferred queue

def _deferred_path(cfg: dict[str, Any]) -> Path:
    """Return the path to the deferred-pings JSON file."""
    paths = (cfg.get("paths") or {})
    raw = paths.get("data_dir") or cfg.get("data_dir")
    if raw:
        return Path(raw) / "deferred_pings.json"
    return config_mod.data_dir(cfg) / "deferred_pings.json"


def _load_deferred(path: Path) -> list[dict[str, Any]]:
    """Load the deferred-pings queue."""
    if not path.exists():
        return []
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text)
        if isinstance(data, list):
            return data
        return []
    except (json.JSONDecodeError, OSError):
        return []


def _save_deferred(path: Path, items: list[dict[str, Any]]) -> None:
    """Atomically write the deferred-pings queue."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    closed = False
    try:
        os.write(fd, json.dumps(items, indent=2).encode("utf-8"))
        os.fsync(fd)
        os.close(fd)
        closed = True
        os.replace(tmp_path, str(path))
    except BaseException:
        if not closed:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)
        raise


# ------------------------------------------------------------------ send_proactive_ping

def send_proactive_ping(
    kind: str,
    *,
    title: str,
    detail: str = "",
    cfg: dict[str, Any] | None = None,
    now: datetime | None = None,
    notifier=None,
    push_callback=None,
) -> dict[str, Any]:
    """Send a proactive ping or defer it during quiet hours.

    Returns a result dict with keys ``sent``, ``deferred``, and ``reason``.
    """
    if kind not in PING_LABELS:
        raise ValueError(f"unknown ping kind {kind!r}; expected one of {list(PING_LABELS)}")

    cfg = cfg or {}
    moment = now or datetime.now(UTC)

    # Check enabled flag
    notif_cfg = cfg.get("notifications") or {}
    proactive_cfg = (notif_cfg.get("proactive_pings") or {})
    enabled = bool(proactive_cfg.get("enabled", True))
    if not enabled:
        return {"sent": False, "deferred": False, "reason": "disabled"}

    # Format message
    label = PING_LABELS[kind]
    text = f"Faraday — {label}: {title}"
    if detail:
        text += f"\n{detail}"

    # D2 outbound guard BEFORE anything else
    from faraday_ops.safety.outbound_guard import OutboundBlockedError, enforce_outbound_guard

    try:
        enforce_outbound_guard(text, channel="proactive_ping", cfg=cfg)
    except OutboundBlockedError:
        raise

    # Resolve channel
    if notifier is None and push_callback is None:
        try:
            from faraday_ops.notify import TelegramNotifier

            notifier = TelegramNotifier.from_env()
        except Exception:  # noqa: BLE001 - missing env → no notifier
            notifier = None

    hooks = _active_push_hooks()
    if notifier is None and push_callback is None and not hooks:
        return {"sent": False, "deferred": False, "reason": "no_channel"}

    # Quiet-hours check
    quiet_hours_str = str(notif_cfg.get("quiet_hours") or "")
    if in_quiet_hours(moment, quiet_hours_str):
        deferred_path = _deferred_path(cfg)
        queue = _load_deferred(deferred_path)
        entry = {
            "kind": kind,
            "title": title,
            "detail": detail,
            "text": text,
            "queued_at": moment.isoformat(),
        }
        queue.append(entry)
        _save_deferred(deferred_path, queue)
        return {"sent": False, "deferred": True, "reason": "quiet_hours"}

    # Deliver
    if notifier is not None:
        notifier.send(text)
    if push_callback is not None:
        push_callback({
            "kind": kind,
            "title": title,
            "detail": detail,
            "text": text,
            "at": moment.isoformat(),
        })
    for hook in hooks:
        with contextlib.suppress(Exception):
            hook({
                "kind": kind,
                "title": title,
                "detail": detail,
                "text": text,
                "at": moment.isoformat(),
            })

    return {"sent": True, "deferred": False, "reason": "sent"}


# ------------------------------------------------------------------ flush_deferred_pings

def flush_deferred_pings(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    notifier=None,
    push_callback=None,
) -> int:
    """Flush deferred pings if no longer in quiet hours. Returns count delivered."""
    moment = now or datetime.now(UTC)
    notif_cfg = (cfg.get("notifications") or {})
    quiet_hours_str = str(notif_cfg.get("quiet_hours") or "")

    # If currently in quiet hours, do nothing
    if in_quiet_hours(moment, quiet_hours_str):
        return 0

    hooks = _active_push_hooks()

    deferred_path = _deferred_path(cfg)
    queue = _load_deferred(deferred_path)
    if not queue:
        return 0

    delivered_count = 0
    remaining: list[dict[str, Any]] = []

    for entry in queue:
        text = entry.get("text", "")
        # Re-enforce D2 guard before delivering
        from faraday_ops.safety.outbound_guard import OutboundBlockedError, enforce_outbound_guard

        try:
            enforce_outbound_guard(text, channel="proactive_ping", cfg=cfg)
        except OutboundBlockedError:
            remaining.append(entry)
            continue

        if notifier is not None:
            notifier.send(text)
        if push_callback is not None:
            push_callback({
                "kind": entry["kind"],
                "title": entry["title"],
                "detail": entry.get("detail", ""),
                "text": text,
                "at": entry.get("queued_at", moment.isoformat()),
            })
        for hook in hooks:
            with contextlib.suppress(Exception):
                hook({
                    "kind": entry["kind"],
                    "title": entry["title"],
                    "detail": entry.get("detail", ""),
                    "text": text,
                    "at": entry.get("queued_at", moment.isoformat()),
                })
        delivered_count += 1

    # Clear delivered pings atomically
    if remaining != queue:
        _save_deferred(deferred_path, remaining)

    return delivered_count
