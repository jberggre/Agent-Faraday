"""Alert the owner when the inbound gateway stops polling.

The gateway cannot report its own death: if it is stopped, caught in a restart
loop, or refuses to start on a bad config, the poll loop is exactly the thing
that is not running. This module is a oneshot driven by a one-minute timer, so
it sits outside the poll path and cannot be silenced by the failure it reports.

The latch is `watchdog_latch.WatchdogLatch`, the same edge-triggered, file-locked
contract the site sweep uses: one message on the healthy -> failing edge,
one on recovery, and nothing while a fault stays the same. A different fault
class is a new edge.
"""
from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import gateway as gateway_mod
from .notify import TelegramNotifier
from .watchdog_latch import WatchdogLatch

UNIT = "faraday-telegram-control.service"
# A planned restart reports `activating` for a moment. That is not an outage;
# a crash loop is caught by the poll-age check instead, so a deploy does not
# page the owner. `failed` and `inactive` still alert immediately.
ALIVE_STATES = frozenset({"active", "activating"})
STALE_S = 150.0
LATCH_NAME = "gateway-watchdog-latch.json"
CHAT_ENV = "FARADAY_TELEGRAM_CHAT_ID"


def latch_path(cfg: dict[str, Any], path: str | os.PathLike[str] | None = None) -> Path:
    return Path(path) if path else config_mod.data_dir(cfg) / LATCH_NAME


def _alive(state: str) -> bool:
    return state.strip() in ALIVE_STATES


def unit_active(unit: str = UNIT) -> bool:
    """`systemctl --user is-active`. A machine without systemd is not "up"."""
    try:
        result = subprocess.run(
            ["systemctl", "--user", "is-active", unit],
            capture_output=True,
            check=False,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return _alive(result.stdout)


def evaluate(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    active: bool | None = None,
    state: dict[str, Any] | None = None,
    stale_s: float = STALE_S,
) -> dict[str, Any]:
    """Is the gateway polling? The unit state and the poll age both count."""
    moment = now or datetime.now(UTC)
    current = state if state is not None else gateway_mod.load_state(gateway_mod.state_path(cfg))
    last = _stamp(current.get("last_poll_at"))
    age = (moment - last).total_seconds() if last is not None else None
    running = unit_active() if active is None else bool(active)

    if not running:
        reason = f"{UNIT} is not active"
    elif last is None:
        reason = "no poll has ever been recorded"
    elif age is not None and age > stale_s:
        reason = f"last poll was {age:.0f}s ago (limit {stale_s:.0f}s)"
    else:
        return {
            "ok": True,
            "condition": "healthy",
            "reason": "",
            "detail": f"polling; last poll {age:.0f}s ago" if age is not None else "polling",
            "last_poll_at": current.get("last_poll_at"),
            "age_s": age,
        }

    condition = "inactive" if not running else ("never_polled" if last is None else "stale")
    return {
        "ok": False,
        "condition": condition,
        "reason": reason,
        "detail": reason,
        "last_poll_at": current.get("last_poll_at"),
        "age_s": age,
    }


def _stamp(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _notifier(cfg: dict[str, Any]) -> TelegramNotifier:
    env = gateway_mod.service_environ(cfg)
    token = env.get(gateway_mod.TELEGRAM_TOKEN_ENV, "")
    chat = env.get(CHAT_ENV, "")
    if not token or not chat:
        raise RuntimeError(
            f"{gateway_mod.TELEGRAM_TOKEN_ENV} and {CHAT_ENV} must both be set to alert"
        )
    return TelegramNotifier(token, chat)


def run(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    active: bool | None = None,
    notifier: Any = None,
    latch: str | os.PathLike[str] | None = None,
    stale_s: float = STALE_S,
) -> dict[str, Any]:
    """One watchdog pass. Edges are sent; a steady fault stays quiet."""
    moment = now or datetime.now(UTC)
    health = evaluate(cfg, now=moment, active=active, stale_s=stale_s)
    try:
        channel = notifier or _notifier(cfg)
    except Exception as exc:  # noqa: BLE001 - an unbuildable channel is reported, not raised
        return {
            "ok": False,
            "alerted": False,
            "recovered": False,
            "reason": f"alert not sent: {exc}",
            "detail": health["detail"],
        }

    # The prefix keeps the shared latch's wording specific to this service.
    detail = health["detail"] if health["ok"] else f"gateway: {health['reason']}"
    result = WatchdogLatch(latch_path(cfg, latch), channel).observe(
        health["ok"], detail, now=moment, condition=health["condition"]
    )
    return {
        "ok": result.delivered if result.changed else True,
        "alerted": result.changed and not result.healthy,
        "recovered": result.changed and result.healthy,
        "message_id": result.message_id if result.changed else None,
        "reason": health["reason"] or health["detail"],
        "detail": health["detail"],
        "state": result.path,
    }


def main(argv: list[str] | None = None) -> int:
    cfg = config_mod.load()
    result = run(cfg)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":  # pragma: no cover - the unit uses -m
    raise SystemExit(main())
