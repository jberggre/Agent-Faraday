"""Account watcher — read-only triage, quiet threads, calendar conflicts, due commitments.

D7: Every N hours the daemon calls ``watch_accounts_tick`` which reads connected
accounts (read-only), flags quiet threads and calendar conflicts, runs local-only
triage on the payload, and delivers any overdue commitments that haven't been sent
yet.  All model inference is forced to a loopback Ollama host; cloud models are
refused outright.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import commitments as commitments_mod
from . import config as config_mod
from .proactive_pings import send_proactive_ping

# --------------------------------------------------------------------------- indicators
_CLOUD_INDICATORS = frozenset({"claude", "gemini", "gpt", "openai", "anthropic", "opencode"})


# ------------------------------------------------------------------- helpers
def _parse_ts(value: str) -> datetime:
    """Parse an ISO-8601 timestamp, tolerating ``Z`` suffix."""
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _data_dir(cfg: dict[str, Any]) -> Path:
    paths_cfg = cfg.get("paths") or {}
    raw = paths_cfg.get("data_dir") or cfg.get("data_dir")
    if raw:
        return Path(raw)
    return config_mod.data_dir(cfg)


def _atomic_write(path: Path, content: str) -> None:
    """Write *content* atomically via a temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    closed = False
    try:
        os.write(fd, content.encode("utf-8"))
        os.fsync(fd)
        os.close(fd)
        closed = True
        os.replace(tmp, str(path))
    except BaseException:
        if not closed:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


# ------------------------------------------------------------------- public API

def find_calendar_conflicts(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return pairs of overlapping calendar events.

    Two events conflict iff ``a_start < b_end and b_start < a_end`` (strict
    overlap; touching endpoints are NOT a conflict).
    """
    conflicts: list[dict[str, Any]] = []
    for i, a in enumerate(events):
        for b in events[i + 1 :]:
            a_start = _parse_ts(a["start"])
            a_end = _parse_ts(a["end"])
            b_start = _parse_ts(b["start"])
            b_end = _parse_ts(b["end"])
            if a_start < b_end and b_start < a_end:
                overlap_start = max(a_start, b_start)
                overlap_end = min(a_end, b_end)
                conflicts.append(
                    {
                        "first": a,
                        "second": b,
                        "overlap_start": overlap_start.isoformat(),
                        "overlap_end": overlap_end.isoformat(),
                    }
                )
    return conflicts


def find_quiet_threads(
    threads: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    quiet_days: int = 3,
) -> list[dict[str, Any]]:
    """Flag threads where the owner sent the last message and no reply arrived."""
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    threshold = timedelta(days=quiet_days)
    quiet: list[dict[str, Any]] = []
    for t in threads:
        if bool(t.get("last_sender_is_owner")) is True:
            last_at = t.get("last_message_at")
            if last_at is None:
                continue
            parsed = _parse_ts(last_at)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            if (moment - parsed) >= threshold:
                quiet.append(t)
    return quiet


def triage_with_local_model(
    payload: dict[str, Any],
    *,
    cfg: dict[str, Any] | None = None,
    local_call=None,
) -> list[dict[str, Any]]:
    """Triage account data with a *local* Ollama model only.

    Raises ``ValueError`` when the host is not loopback or the model name
    contains a cloud-provider indicator.
    """
    cfg = cfg or {}
    models_cfg = (cfg.get("models") or {})
    host = str(models_cfg.get("local_ollama_host") or "http://127.0.0.1:11434")

    # HARD PRIVACY GUARD
    if not host.startswith(("http://127.0.0.1", "http://localhost")):
        raise ValueError("Account triage must use a local loopback Ollama host.")

    roster = models_cfg.get("roster") or {}
    dispatcher = roster.get("dispatcher") or {}
    model = str(dispatcher.get("model") or "gemma4:12b")

    # Refuse cloud models
    model_lower = model.lower()
    for indicator in _CLOUD_INDICATORS:
        if indicator in model_lower:
            raise ValueError("Mail and calendar triage must use a local model only.")

    prompt = json.dumps(payload)

    # Use provided local_call or fall back to stdlib urllib
    if local_call is not None:
        raw = local_call(model, prompt)
    else:
        import urllib.request

        from . import gpu as gpu_mod

        gpu_mod.prepare_provider_vram(cfg, "ollama")
        req = urllib.request.Request(
            f"{host}/api/generate",
            data=json.dumps({
                "model": model,
                "prompt": prompt,
                "stream": False,
                "think": False,
                "format": "json",
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read().decode("utf-8")

    try:
        result = json.loads(raw)
        if isinstance(result, dict):
            return result.get("needs_attention", [])
        return []
    except (json.JSONDecodeError, ValueError):
        return []


def watch_accounts_tick(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    reader=None,
    local_call=None,
    notifier=None,
    push_callback=None,
    commitments_db: Path | None = None,
) -> dict[str, Any]:
    """Run one account-watch cycle.

    Returns a result dict with keys ``ran``, ``at``, ``quiet_threads``,
    ``calendar_conflicts``, ``needs_attention`` and ``due_commitments_delivered``.
    """
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)

    accounts_cfg = cfg.get("accounts") or {}
    interval_h = max(1, int(accounts_cfg.get("watch_interval_hours") or 3))
    quiet_days = max(1, int(accounts_cfg.get("quiet_thread_days") or 3))

    data_dir = _data_dir(cfg)
    state_path = data_dir / "account_watch_state.json"
    latest_path = data_dir / "account_watch_latest.json"

    # Load persisted state
    try:
        prev = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        prev = {}

    last_run_at = prev.get("last_run_at")
    if last_run_at:
        last_dt = _parse_ts(last_run_at)
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=UTC)
        if (moment - last_dt) < timedelta(hours=interval_h):
            return {"ran": False, "reason": "interval_not_elapsed"}

    # Default reader returns empty data when no accounts are connected
    if reader is None:
        def _default_reader(*, read_only: bool = True) -> dict:
            return {"messages": [], "threads": [], "events": []}
        reader = _default_reader  # type: ignore[assignment]

    data = reader(read_only=True)

    threads = data.get("threads") or []
    events = data.get("events") or []
    messages = data.get("messages") or []

    quiet_threads = find_quiet_threads(threads, now=moment, quiet_days=quiet_days)
    calendar_conflicts = find_calendar_conflicts(events)

    needs_attention = (
        triage_with_local_model(
            {"messages": messages, "threads": threads, "events": events},
            cfg=cfg,
            local_call=local_call,
        )
        if (messages or threads or events)
        else []
    )

    # Due commitments
    if commitments_db is None:
        db_path = commitments_mod.default_db_path(cfg)
    else:
        db_path = commitments_db

    delivered_ids = set(prev.get("delivered_commitment_ids") or [])
    due_items = commitments_mod.due_commitments(db_path, now=moment)
    due_commitments_delivered: list[dict[str, Any]] = []

    for item in due_items:
        cid = item.get("id", "")
        if cid and cid not in delivered_ids:
            detail = item.get("detail", "")
            send_proactive_ping(
                "needs_decision",
                title=f"Due commitment: {item.get('text', item.get('title', ''))}",
                detail=detail,
                cfg=cfg,
                now=moment,
                notifier=notifier,
                push_callback=push_callback,
            )
            delivered_ids.add(cid)
            due_commitments_delivered.append(item)

    # Persist state
    snapshot = {
        "last_run_at": moment.isoformat(),
        "delivered_commitment_ids": list(delivered_ids),
    }
    _atomic_write(state_path, json.dumps(snapshot, indent=2))

    latest = {
        "at": moment.isoformat(),
        "quiet_threads": quiet_threads,
        "calendar_conflicts": calendar_conflicts,
        "needs_attention": needs_attention,
        "due_commitments_delivered": due_commitments_delivered,
    }
    _atomic_write(latest_path, json.dumps(latest, indent=2))

    return {
        "ran": True,
        "at": moment.isoformat(),
        "quiet_threads": quiet_threads,
        "calendar_conflicts": calendar_conflicts,
        "needs_attention": needs_attention,
        "due_commitments_delivered": due_commitments_delivered,
    }
