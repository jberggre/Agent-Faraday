"""Normalised usage data shared by the adapters and the widget.

Nothing here imports Qt: the adapters, config and tests stay usable from a
plain terminal (``python -m app.main --check``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class UsageWindow:
    """One quota window, e.g. "Today", "Week", "Premium requests"."""

    label: str
    percent: float | None = None
    used: float | None = None
    limit: float | None = None
    unit: str = ""
    resets_at: datetime | None = None
    unlimited: bool = False
    note: str = ""

    def used_percent(self) -> float | None:
        if self.unlimited:
            return None
        if self.percent is not None:
            return self.percent
        if self.used is not None and self.limit:
            return self.used * 100.0 / self.limit
        return None

    def remaining(self) -> float | None:
        if self.used is not None and self.limit is not None:
            return max(0.0, self.limit - self.used)
        percent = self.used_percent()
        if percent is not None and self.limit is not None:
            return max(0.0, self.limit * (100.0 - percent) / 100.0)
        return None

    def remaining_percent(self) -> float | None:
        percent = self.used_percent()
        if percent is None:
            return None
        return max(0.0, 100.0 - percent)


@dataclass
class ProviderUsage:
    """Everything one provider reports for one refresh."""

    provider_id: str
    label: str
    plan: str = ""
    windows: list[UsageWindow] = field(default_factory=list)
    error: str = ""
    hint: str = ""
    captured_at: datetime | None = None
    from_cache: bool = False


def fmt_amount(value: float | None, unit: str = "") -> str:
    if value is None:
        return "—"
    if unit == "$":
        return f"${value:,.2f}"
    if float(value).is_integer():
        text = f"{int(value):,}"
    elif abs(value) < 10:
        text = f"{value:.1f}"
    else:
        text = f"{value:,.0f}"
    if unit.endswith("s") and not unit.endswith("ss") and abs(value) == 1:
        unit = unit[:-1]
    return f"{text} {unit}".strip()


def window_value(window: UsageWindow, remaining: bool = False) -> str:
    """The right-aligned figure on a quota row."""
    if window.unlimited:
        return "Unlimited"
    if remaining:
        left = window.remaining()
        if left is not None and window.limit is not None:
            left_text = fmt_amount(left, "$" if window.unit == "$" else "")
            return f"{left_text} / {fmt_amount(window.limit, window.unit)} left"
        percent = window.remaining_percent()
        if percent is not None:
            return f"{percent:.0f}% left"
        return "—"
    if window.used is not None and window.limit is not None:
        return f"{fmt_amount(window.used, window.unit)} / {fmt_amount(window.limit, window.unit)}"
    percent = window.used_percent()
    if percent is not None:
        return f"{percent:.0f}%"
    return "—"


def window_detail(
    window: UsageWindow,
    now: datetime | None = None,
    remaining: bool = False,
) -> str:
    """The small line under the bar: percentage, note and reset countdown."""
    parts: list[str] = []
    percent = window.used_percent()
    if window.used is not None and window.limit is not None and percent is not None:
        if remaining:
            parts.append(f"{max(0.0, 100.0 - percent):.0f}% left")
        else:
            parts.append(f"{percent:.0f}% used")
    if window.note:
        parts.append(window.note)
    reset = format_reset(window.resets_at, now)
    if reset:
        parts.append(reset)
    return "  ·  ".join(parts)


def format_reset(resets_at: datetime | None, now: datetime | None = None) -> str:
    if resets_at is None:
        return ""
    current = now or datetime.now(timezone.utc)
    if resets_at.tzinfo is None:
        resets_at = resets_at.replace(tzinfo=timezone.utc)
    seconds = int((resets_at - current).total_seconds())
    if seconds <= 0:
        return "resetting now"
    if seconds < 60:
        return "resets in <1m"
    minutes = seconds // 60
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"resets in {days}d {hours}h"
    if hours:
        return f"resets in {hours}h {minutes:02d}m"
    return f"resets in {minutes}m"
