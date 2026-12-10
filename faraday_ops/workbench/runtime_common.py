"""Shared helpers for the workbench runtime modules, moved out of runtime.py.

This is a move, not a rewrite: every definition keeps its name and its exact body.
"""

from __future__ import annotations

import json
from typing import Any

_ALERT_REASONS = ("budget", "gpu", "thermal", "policy_refused")


def _bounded_json(value: Any, limit: int = 8000) -> Any:
    raw = json.dumps(value, default=str)
    if len(raw) <= limit:
        return value
    return {"truncated": True, "bytes": len(raw), "preview": raw[:limit]}


def _final_mood(event: str, reason: str) -> str:
    """The eye's mood for a run's last event."""
    if event == "run.done":
        return "pleased"
    if event == "run.cancelled":
        return "idle"
    return "alert" if str(reason).startswith(_ALERT_REASONS) else "concerned"
