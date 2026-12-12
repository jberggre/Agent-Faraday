"""One parser for stored timestamps.

Every module that reads a timestamp out of state used to carry its own private
copy of this function, each phrased slightly differently. They all did the same
three things: read an ISO time, give None for anything unreadable, and treat a
time without a zone as UTC. This is the one copy.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


def parse_stamp(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
