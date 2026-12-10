"""Shared helpers for the workbench service, moved out of service.py."""

from __future__ import annotations

from datetime import UTC, datetime

def _now() -> str:
    return datetime.now(UTC).isoformat()
