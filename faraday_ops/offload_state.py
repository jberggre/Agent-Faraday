"""The helper state file: cooldowns, rate limits, login lapses and recorded outcomes."""
from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import helper_state
from . import quota_pools
from .offload_config import OffloadError, _log_dir, policy_enabled, policy_settings

QUOTA_RE = re.compile(r"(429|quota|rate[ _-]?limit)", re.IGNORECASE)

RETRY_MS_RE = re.compile(r"retryDelayMs[\"']?\s*[:=]\s*(\d+)", re.IGNORECASE)

RETRY_IN_RE = re.compile(r"retry in\s+(\d+)", re.IGNORECASE)

AUTH_PATTERNS = (
    re.compile(r"authentication required", re.IGNORECASE),
    re.compile(r"please (visit|set).*(log ?in|auth)", re.IGNORECASE),
    re.compile(r"not (logged|signed) in", re.IGNORECASE),
    re.compile(r"login required", re.IGNORECASE),
    re.compile(r"unauthori[sz]ed", re.IGNORECASE),
    re.compile(r"invalid api key", re.IGNORECASE),
    re.compile(r"api key (is )?(missing|not set|invalid)", re.IGNORECASE),
    re.compile(r"set an auth method", re.IGNORECASE),
)

LOGIN_RETRY_S = 1800.0  # a "needs sign-in" flag lapses after this, so a provider the owner has since signed in to is tried again

AUTH_SCAN_MAX_CHARS = 2000  # a bare auth error is short; a long failed run's output can mention "Unauthorized" for other reasons

AUTH_SECRET_RE = re.compile(
    r"(?i)(api[\s_-]?key|access[\s_-]?token|password|secret)\s*[:=]\s*\S+"
)


def state_path(cfg: dict[str, Any], log_dir: str | os.PathLike[str] | None = None) -> Path:
    """Provider health lives beside the log directory, not inside it.

    Inside would put a non-transcript `.json` where `usage()` and `scoreboard()`
    glob, and a state file would be read back as a run.
    """
    return _log_dir(cfg, log_dir).parent / "provider-state.json"


def load_state(cfg: dict[str, Any], log_dir: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    try:
        payload = json.loads(state_path(cfg, log_dir).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def save_state(
    cfg: dict[str, Any],
    state: dict[str, Any],
    log_dir: str | os.PathLike[str] | None = None,
) -> None:
    """Best effort: health bookkeeping must never fail a run."""
    path = state_path(cfg, log_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state, indent=2), encoding="utf-8")
        temporary.replace(path)
    except OSError:
        return


def quota_retry_after_s(text: str) -> float | None:
    """How long the provider itself asked us to wait, read from its own error."""
    if re.search(r"(?i)\bmonthly (?:quota|limit)\b", text or ""):
        return 43_200.0  # it will not be back in minutes: look again in half a day
    body = text or ""
    milliseconds = RETRY_MS_RE.search(body)
    if milliseconds:
        return max(1.0, float(milliseconds.group(1)) / 1000.0)
    seconds = RETRY_IN_RE.search(body)
    if seconds:
        return max(1.0, float(seconds.group(1)))
    return None


def _auth_failure_line(result: dict[str, Any], sensitive: Sequence[str] = ()) -> str | None:
    """Return a short, redacted authentication diagnostic for a failed run."""
    if result.get("ok") or result.get("timed_out") or result.get("cancelled"):
        return None
    text = "\n".join(str(result.get(key) or "") for key in ("stdout", "stderr"))
    if len(text) > AUTH_SCAN_MAX_CHARS:
        return None
    for line in text.splitlines():
        if not any(pattern.search(line) for pattern in AUTH_PATTERNS):
            continue
        safe_line = line
        for value in sensitive:
            if value:
                safe_line = safe_line.replace(value, "[redacted]")
        safe_line = AUTH_SECRET_RE.sub(r"\1=[redacted]", safe_line)
        return safe_line[:100]
    return None


def looks_rate_limited(result: dict[str, Any]) -> bool:
    """A failed run whose own words say "quota" or "429"."""
    if result.get("ok"):
        return False
    text = "\n".join(
        str(result.get(key) or "") for key in ("reason", "stderr", "stdout")
    )
    return bool(QUOTA_RE.search(text))


def _cooldown_remaining(entry: dict[str, Any], now: datetime) -> float:
    stamp = entry.get("cooldown_until")
    if not stamp:
        return 0.0
    try:
        until = datetime.fromisoformat(str(stamp))
    except ValueError:
        return 0.0
    return max(0.0, (until - now).total_seconds())


def _siblings(cfg: dict[str, Any], name: str) -> list[str]:
    """The other helpers that spend the same account, from `offload.pools`."""
    try:
        pools = quota_pools.configured_pools(cfg).values()
    except (AttributeError, TypeError, ValueError):
        return []
    found = {other for spec in pools if name in spec["providers"] for other in spec["providers"]}
    return sorted(found - {name})


def _rest_siblings(
    cfg: dict[str, Any], node: dict[str, Any], name: str, moment: datetime, wait: float
) -> None:
    """An empty account is empty for every helper on it: none is tried until it may be back."""
    for sibling in _siblings(cfg, name):
        other = node.setdefault(sibling, {})
        if _cooldown_remaining(other, moment) < wait:
            until = moment + timedelta(seconds=wait)
            other["cooldown_until"] = until.isoformat()
        other["out_of_quota"] = True


def record_outcome(
    cfg: dict[str, Any],
    result: dict[str, Any],
    *,
    log_dir: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Remember what this provider just did, so the next fan-out spends better.

    A rate limit becomes a cooldown (the provider's own retry hint when it gave
    one), a success clears it, and latency is smoothed so a chain can be ordered
    by what happened rather than by what the config hoped.
    """
    if not policy_enabled(cfg):
        return {}
    if result.get("cancelled"):
        # Faraday stopped this run itself because a peer answered. That says
        # nothing about the provider, so it must not demote it.
        return {}
    try:
        settings = policy_settings(cfg)
    except OffloadError:
        return {}
    state = load_state(cfg, log_dir)
    providers_node = state.setdefault("providers", {})
    name = str(result.get("provider") or "unknown")
    entry = providers_node.setdefault(name, {})
    moment = now or datetime.now(UTC)
    entry["last_run"] = moment.isoformat()
    latency = int(result.get("duration_ms") or 0)
    if latency:
        previous = entry.get("latency_ms")
        entry["latency_ms"] = (
            round(0.6 * float(previous) + 0.4 * latency) if previous else latency
        )
    if result.get("ok"):
        entry["failures"] = 0
        entry["last_ok"] = moment.isoformat()
        entry.pop("cooldown_until", None)
        entry.pop("needs_login", None)
        entry.pop("out_of_quota", None)
        for sibling in _siblings(cfg, name):
            other = providers_node.get(sibling)
            if isinstance(other, dict) and other.get("out_of_quota"):
                other.pop("cooldown_until", None)  # the account they share answered, so it is not empty
                other.pop("out_of_quota", None)
        entry.pop("needs_login_at", None)
    else:
        entry["failures"] = int(entry.get("failures") or 0) + 1
        if str(result.get("reason") or "").startswith("needs sign-in: "):
            entry["needs_login"] = True
            entry["needs_login_at"] = moment.isoformat()
        said = helper_state.out_of_quota_line(result)
        empty = said is not None
        if empty or looks_rate_limited(result):
            text = "\n".join(
                str(result.get(key) or "") for key in ("stderr", "stdout")
            )
            hinted = quota_retry_after_s(text)
            # "Monthly quota" inside a reply is not the account speaking: only its last error line is.
            trusted = hinted is not None and hinted <= helper_state.HINT_MAX_S
            wait = hinted if trusted else settings["cooldown_s"]
            if said is not None:
                wait = helper_state.rest_s(said)
            entry["cooldown_until"] = (moment + timedelta(seconds=wait)).isoformat()
            entry["out_of_quota"] = empty
            entry["quota"] = int(entry.get("quota") or 0) + 1
            if empty:
                _rest_siblings(cfg, providers_node, name, moment, wait)
    save_state(cfg, state, log_dir)
    return entry


def _login_lapsed(entry: dict[str, Any], moment: datetime) -> bool:
    """True when a needs-sign-in flag is older than LOGIN_RETRY_S (or undated), so the provider gets another try."""
    try:
        flagged = datetime.fromisoformat(str(entry.get("needs_login_at") or ""))
    except ValueError:
        return True
    if flagged.tzinfo is None:
        flagged = flagged.replace(tzinfo=UTC)
    return (moment - flagged).total_seconds() >= LOGIN_RETRY_S


def provider_health(
    cfg: dict[str, Any],
    *,
    log_dir: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
) -> dict[str, dict[str, Any]]:
    """Each provider's current cooldown, consecutive failures and latency."""
    moment = now or datetime.now(UTC)
    state = load_state(cfg, log_dir).get("providers") or {}
    health: dict[str, dict[str, Any]] = {}
    if not isinstance(state, dict):
        return health
    for name, entry in state.items():
        if not isinstance(entry, dict):
            continue
        health[str(name)] = {
            "cooldown_s": int(_cooldown_remaining(entry, moment)),
            "failures": int(entry.get("failures") or 0),
            "latency_ms": entry.get("latency_ms"),
            "quota": int(entry.get("quota") or 0),
            "out_of_quota": bool(entry.get("out_of_quota")),
            "needs_login": bool(entry.get("needs_login")) and not _login_lapsed(entry, moment),
        }
    return health
