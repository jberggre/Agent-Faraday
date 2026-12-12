"""One parser for stored timestamps, shared by five modules."""
from __future__ import annotations

from datetime import UTC, datetime

from faraday_ops import autonomy, desktop, gateway_watchdog, initiative, stamps, telemetry


def test_the_five_modules_share_one_parser() -> None:
    assert telemetry.parse_stamp is stamps.parse_stamp
    assert initiative._stamp is stamps.parse_stamp
    assert desktop._stamp is stamps.parse_stamp
    assert autonomy._stamp is stamps.parse_stamp
    assert gateway_watchdog._stamp is stamps.parse_stamp


def test_unreadable_values_give_none() -> None:
    for value in (None, "", "nonsense", 0, False):
        assert stamps.parse_stamp(value) is None


def test_a_time_without_a_zone_is_utc() -> None:
    assert stamps.parse_stamp("2026-12-12T10:00:00") == datetime(
        2026, 12, 12, 10, 0, tzinfo=UTC
    )


def test_a_time_with_a_zone_keeps_it() -> None:
    parsed = stamps.parse_stamp("2026-12-12T10:00:00+02:00")
    assert parsed is not None
    assert parsed.utcoffset() is not None
    assert parsed.utcoffset().total_seconds() == 2 * 3600
