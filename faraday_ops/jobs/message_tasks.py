"""Tasks started from a message (Telegram /phone), with steering and D6 pings.

Persisted atomically in ``<data_dir>/message_tasks.json``.
"""
from __future__ import annotations

import json
import os
import secrets
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import config as config_mod


def _data_dir(cfg: dict[str, Any]) -> Path:
    """Resolve the data directory from *cfg*."""
    paths = (cfg.get("paths") or {})
    raw = paths.get("data_dir") or cfg.get("data_dir")
    if raw:
        return Path(raw)
    return config_mod.data_dir(cfg)


def _tasks_path(cfg: dict[str, Any]) -> Path:
    return _data_dir(cfg) / "message_tasks.json"


def _load_tasks(path: Path) -> list[dict[str, Any]]:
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


def _save_tasks(path: Path, items: list[dict[str, Any]]) -> None:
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
            with __import__("contextlib").suppress(OSError):
                os.close(fd)
        with __import__("contextlib").suppress(OSError):
            os.unlink(tmp_path)
        raise


# ------------------------------------------------------------------ public API


def start_task_from_message(
    cfg: dict[str, Any],
    goal: str,
    *,
    channel: str,
    sender_id: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Create a new message-driven task and persist it atomically."""
    if not goal or not goal.strip():
        raise ValueError("goal must be non-empty")

    moment = now or datetime.now(UTC)
    task_id = f"mt-{secrets.token_hex(6)}"
    task: dict[str, Any] = {
        "id": task_id,
        "goal": goal.strip(),
        "channel": channel,
        "sender_id": str(sender_id),
        "status": "running",
        "created_at": moment.isoformat(),
        "updated_at": moment.isoformat(),
        "steering_notes": [],
        "summary": "",
    }

    path = _tasks_path(cfg)
    items = _load_tasks(path)
    items.append(task)
    _save_tasks(path, items)
    return task


def steer_task_from_message(
    cfg: dict[str, Any],
    instruction: str,
    *,
    task_id: str = "",
    channel: str = "",
    sender_id: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Append a steering note to an existing running task."""
    moment = now or datetime.now(UTC)
    path = _tasks_path(cfg)
    items = _load_tasks(path)

    # Find the target task
    if task_id:
        task = next((t for t in items if t["id"] == task_id), None)
    else:
        # Find latest running task for (channel, sender_id)
        candidates = [
            t for t in items
            if t.get("status") == "running"
            and t.get("channel") == channel
            and t.get("sender_id") == str(sender_id)
        ]
        if candidates:
            task = max(candidates, key=lambda t: t.get("updated_at", ""))
        else:
            task = None

    if task is None:
        raise KeyError(f"No running task found for channel={channel!r}, sender_id={sender_id!r}")

    # Enforce ownership
    if str(sender_id) != task["sender_id"]:
        raise PermissionError("Only the task sender may steer this task.")

    # Append steering note
    note: dict[str, Any] = {
        "text": instruction.strip(),
        "at": moment.isoformat(),
        "channel": channel,
    }
    task["steering_notes"].append(note)
    task["updated_at"] = moment.isoformat()

    _save_tasks(path, items)
    return task


def complete_message_task(
    cfg: dict[str, Any],
    task_id: str,
    *,
    summary: str,
    now: datetime | None = None,
    notifier=None,
    push_callback=None,
) -> dict[str, Any]:
    """Mark a task as finished and send a D6 proactive ping."""
    moment = now or datetime.now(UTC)
    path = _tasks_path(cfg)
    items = _load_tasks(path)

    task = next((t for t in items if t["id"] == task_id), None)
    if task is None:
        raise KeyError(f"No task with id {task_id!r}")

    task["status"] = "finished"
    task["summary"] = summary
    task["updated_at"] = moment.isoformat()

    _save_tasks(path, items)

    # Send proactive ping
    from ..proactive_pings import send_proactive_ping

    send_proactive_ping(
        "finished",
        title=task["goal"],
        detail=summary,
        cfg=cfg,
        now=moment,
        notifier=notifier,
        push_callback=push_callback,
    )
    return task


def block_message_task(
    cfg: dict[str, Any],
    task_id: str,
    *,
    reason: str,
    now: datetime | None = None,
    notifier=None,
    push_callback=None,
) -> dict[str, Any]:
    """Mark a task as blocked and send a D6 proactive ping."""
    moment = now or datetime.now(UTC)
    path = _tasks_path(cfg)
    items = _load_tasks(path)

    task = next((t for t in items if t["id"] == task_id), None)
    if task is None:
        raise KeyError(f"No task with id {task_id!r}")

    task["status"] = "blocked"
    task["summary"] = reason
    task["updated_at"] = moment.isoformat()

    _save_tasks(path, items)

    # Send proactive ping
    from ..proactive_pings import send_proactive_ping

    send_proactive_ping(
        "blocked",
        title=task["goal"],
        detail=reason,
        cfg=cfg,
        now=moment,
        notifier=notifier,
        push_callback=push_callback,
    )
    return task


def list_message_tasks(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Return all persisted message tasks."""
    path = _tasks_path(cfg)
    return _load_tasks(path)
