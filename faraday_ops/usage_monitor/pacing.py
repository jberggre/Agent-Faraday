"""Pace one paid helper so its 5-hour and weekly allowances are used up just before they reset.

The owner pays for a 5-hour window and a weekly window whatever Faraday does, and what is left at a
reset is lost. This rule says, from the last reading alone, whether a paid helper should get work ahead
of the free ones ("push"), keep its usual place ("keep"), or wait behind them ("hold"):

* Weekly pace. The even rate spends 100% exactly at the weekly reset, so by now the target is the
  share of the week that has gone. More than `tolerance` points behind it: push. More than `tolerance`
  ahead: hold, because spending faster would run out before the reset.
* 5-hour use-it-or-lose-it. When the 5-hour window resets within `push_within_h` and still has at
  least `min_left` percent, push, unless the week is ahead of pace.
* A window at 100% that has not reset yet: spent, never pushed.

It reads no clock and no file: the caller passes the windows and `now`. Nothing here asks a provider.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

SESSION_H = 5.0
WEEK_H = 168.0
_SESSION = re.compile(r"(?i)\b5\s*-?\s*h(?:our)?\b|session")
_WEEK = re.compile(r"(?i)week|7\s*-?\s*day")


@dataclass(frozen=True)
class Window:
    label: str
    used_percent: float | None
    resets_at: datetime | None


@dataclass(frozen=True)
class Decision:
    verdict: str  # push | keep | hold | spent
    reason: str
    week_target: float | None = None


def kind(label: str) -> str:
    """"session" for a 5-hour window, "week" for a weekly one, "" for anything else."""
    text = str(label or "")
    if _SESSION.search(text):
        return "session"
    if _WEEK.search(text):
        return "week"
    return ""


def _hours_left(window: Window, now: datetime) -> float | None:
    if window.resets_at is None:
        return None
    resets = window.resets_at if window.resets_at.tzinfo else window.resets_at.replace(tzinfo=UTC)
    return (resets - now).total_seconds() / 3600.0


def _tightest(windows: Iterable[Window], wanted: str, now: datetime) -> tuple[Window, float] | None:
    found = []
    for window in windows:
        left = _hours_left(window, now)
        if kind(window.label) != wanted or window.used_percent is None or left is None or left <= 0:
            continue  # unknown, or already reset: the old number says nothing now
        found.append((window, left))
    return max(found, key=lambda pair: pair[0].used_percent or 0.0) if found else None


def _when(hours: float) -> str:
    minutes = max(1, round(hours * 60))
    return f"{minutes} min" if minutes < 120 else f"{round(hours)} h"


def decide(
    windows: Iterable[Window],
    *,
    now: datetime,
    push_within_h: float = 1.5,
    min_left: float = 10.0,
    tolerance: float = 5.0,
) -> Decision:
    listed = list(windows)
    session = _tightest(listed, "session", now)
    week = _tightest(listed, "week", now)
    for found, name in ((session, "5-hour"), (week, "weekly")):
        if found and (found[0].used_percent or 0.0) >= 100.0:
            return Decision("spent", f"the {name} window is used up for {_when(found[1])}")

    target = None
    if week is not None:
        window, left = week
        target = max(0.0, min(100.0, 100.0 * (1.0 - left / WEEK_H)))
        used = window.used_percent or 0.0
        if used > target + tolerance:
            return Decision(
                "hold", f"{used:.0f}% of the week is used, ahead of the {target:.0f}% pace; saving it", target
            )
        if used < target - tolerance:
            return Decision(
                "push",
                f"{used:.0f}% of the week is used, behind the {target:.0f}% pace with {_when(left)} to the reset",
                target,
            )

    if session is not None:
        window, left = session
        room = 100.0 - (window.used_percent or 0.0)
        if left <= push_within_h and room >= min_left:
            return Decision("push", f"{room:.0f}% of the 5-hour window is left and it resets in {_when(left)}", target)

    return Decision("keep", "on pace" if week is not None else "nothing to pace yet", target)
