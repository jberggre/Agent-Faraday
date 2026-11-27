"""The durable "needs the owner" queue.

A blocked offload is a decision, not a failure, and a decision that exists only in
a returned string is a decision nobody makes. Items are JSON lines under the data
dir, so the queue survives a locked database and can be read with `tail`; each
record is deduplicated while open, and Telegram delivery is a separate step so
recording never depends on the network.
"""
from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:  # POSIX; the hub is Ubuntu
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX dev shells
    fcntl = None  # type: ignore[assignment]

from . import config as config_mod
from .notify import Notifier, NotifyError, TelegramNotifier

OPEN = "open"
CLOSED = "closed"


def queue_path(cfg: dict[str, Any]) -> Path:
    return config_mod.data_dir(cfg) / "needs_owner.jsonl"


def _load(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    items: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            items.append(payload)
    return items


def _write(path: Path, items: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write("".join(json.dumps(item, sort_keys=True) + "\n" for item in items))
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


@contextlib.contextmanager
def _locked(path: Path) -> Iterator[None]:
    """Every read-modify-write of the queue holds this; sends never do."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(path.name + ".lock").open("a+", encoding="utf-8") as handle:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def record(
    cfg: dict[str, Any],
    *,
    title: str,
    detail: str = "",
    kind: str = "blocker",
    source: str = "",
) -> dict[str, Any]:
    """Queue one decision. An open item with the same kind and title is reused."""
    path = queue_path(cfg)
    with _locked(path):
        return _record_locked(path, title=title, detail=detail, kind=kind, source=source)


def _record_locked(path: Path, *, title: str, detail: str, kind: str, source: str) -> dict[str, Any]:
    items = _load(path)
    for item in items:
        if item.get("status") == OPEN and item.get("kind") == kind and item.get("title") == title:
            return {"ok": True, "item": item, "duplicate": True}
    now = datetime.now(UTC).isoformat()
    item = {
        "id": f"no-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%f')}",
        "created_at": now,
        "kind": kind,
        "title": title[:200],
        "detail": detail[:2000],
        "source": source[:200],
        "status": OPEN,
        "notified": False,
    }
    items.append(item)
    _write(path, items)
    return {"ok": True, "item": item, "duplicate": False}


def mark_notified(cfg: dict[str, Any], item_id: str) -> dict[str, Any]:
    """Record that a specific item's message was delivered by another path."""
    path = queue_path(cfg)
    with _locked(path):
        items = _load(path)
        for item in items:
            if item.get("id") == item_id:
                item["notified"] = True
                item["notified_at"] = datetime.now(UTC).isoformat()
                _write(path, items)
                return {"ok": True, "item": item}
    return {"ok": False, "reason": f"no queue item {item_id!r}"}


def open_items(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for item in _load(queue_path(cfg)) if item.get("status") == OPEN]


def resolve(cfg: dict[str, Any], item_id: str) -> dict[str, Any]:
    path = queue_path(cfg)
    with _locked(path):
        items = _load(path)
        for item in items:
            if item.get("id") == item_id:
                item["status"] = CLOSED
                item["closed_at"] = datetime.now(UTC).isoformat()
                _write(path, items)
                return {"ok": True, "item": item}
    return {"ok": False, "reason": f"no queue item {item_id!r}"}


def notify_pending(cfg: dict[str, Any], *, notifier: Notifier | None = None) -> dict[str, Any]:
    """Send every open, un-notified item once. Marks each one as it is delivered.

    The sends are network calls, so the queue is not held across them: each
    delivered item is marked by re-reading the queue under the lock, which keeps
    anything recorded or resolved meanwhile.
    """
    path = queue_path(cfg)
    items = _load(path)
    pending = [item for item in items if item.get("status") == OPEN and not item.get("notified")]
    if not pending:
        return {"ok": True, "sent": 0, "reason": "nothing pending"}
    try:
        sender = notifier or TelegramNotifier.from_env()
    except NotifyError as exc:
        return {"ok": False, "sent": 0, "reason": str(exc)}
    # A recorder prints the message and delivers nothing. Marking items notified
    # in that case would drop them silently: they never reach the owner and are
    # never offered again once credentials exist.
    delivers = bool(getattr(sender, "delivers", True))
    sent = 0
    for item in pending:
        text = f"Needs you: {item['title']}"
        if item.get("detail"):
            text += f"\n{item['detail']}"
        try:
            sender.send(text)
        except NotifyError as exc:
            return {"ok": False, "sent": sent, "reason": str(exc)}
        if not delivers:
            continue
        mark_notified(cfg, str(item.get("id")))
        sent += 1
    if not delivers:
        return {
            "ok": False,
            "sent": 0,
            "pending": len(pending),
            "reason": "no delivery channel configured; messages were printed, not sent",
        }
    return {"ok": True, "sent": sent}
