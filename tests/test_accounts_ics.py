from __future__ import annotations

from datetime import datetime, timezone

import pytest

from faraday_ops.accounts.ics import IcsError, parse_ics


UTC = timezone.utc


def test_ics_unfolds_escapes_timezone_and_expands_weekly_events():
    source = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
        "UID:weekly\r\nDTSTART;TZID=America/Los_Angeles:20261130T090000\r\n"
        "DTEND;TZID=America/Los_Angeles:20261130T100000\r\n"
        "SUMMARY:Planning\\, weekly\\nreview\r\n"
        "RRULE:FREQ=WEEKLY;COUNT=3\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    result = parse_ics(source, now=datetime(2026, 11, 30, tzinfo=UTC))
    assert result["ok"] is True
    assert len(result["items"]) == 1
    assert result["items"][0]["title"] == "Planning, weekly review"
    assert result["items"][0]["start"].startswith("2026-11-30T09:00:00-08:00")


def test_ics_cancel_exdate_override_and_unknown_rule_are_not_silent():
    source = (
        "BEGIN:VCALENDAR\n"
        "BEGIN:VEVENT\nUID:a\nDTSTART:20261201T120000Z\n"
        "DTEND:20261201T130000Z\nSUMMARY:Base\n"
        "RRULE:FREQ=DAILY;COUNT=3\nEXDATE:20261203T120000Z\nEND:VEVENT\n"
        "BEGIN:VEVENT\nUID:a\nRECURRENCE-ID:20261202T120000Z\n"
        "DTSTART:20261202T150000Z\nDTEND:20261202T160000Z\n"
        "SUMMARY:Moved\nEND:VEVENT\n"
        "BEGIN:VEVENT\nUID:b\nDTSTART:20261201T120000Z\n"
        "DTEND:20261201T130000Z\nSUMMARY:Odd\n"
        "RRULE:FREQ=DAILY;BYHOUR=8\nEND:VEVENT\nEND:VCALENDAR\n"
    )
    result = parse_ics(source, now=datetime(2026, 12, 1, tzinfo=UTC))
    assert [item["title"] for item in result["items"]] == ["Base", "Moved"]
    assert result["not_understood"]


def test_ics_supports_weekday_and_nth_weekday_rules():
    source = (
        "BEGIN:VCALENDAR\n"
        "BEGIN:VEVENT\nUID:weekdays\nDTSTART:20261201T090000Z\n"
        "DTEND:20261201T100000Z\nSUMMARY:Weekly\n"
        "RRULE:FREQ=WEEKLY;COUNT=4;BYDAY=TU,TH\nEND:VEVENT\n"
        "BEGIN:VEVENT\nUID:monthly\nDTSTART:20261207T120000Z\n"
        "DTEND:20261207T130000Z\nSUMMARY:Monthly\n"
        "RRULE:FREQ=MONTHLY;COUNT=3;BYDAY=1MO\nEND:VEVENT\n"
        "END:VCALENDAR\n"
    )
    result = parse_ics(source, now=datetime(2026, 12, 1, tzinfo=UTC))
    assert [(item["title"], item["start"]) for item in result["items"]] == [
        ("Weekly", "2026-12-01T09:00:00+00:00"),
        ("Weekly", "2026-12-03T09:00:00+00:00"),
        ("Monthly", "2026-12-07T12:00:00+00:00"),
    ]


@pytest.mark.parametrize(
    "source",
    [
        "x" * (2 * 1024 * 1024 + 1),
        "BEGIN:VCALENDAR\n" + "BEGIN:VEVENT\nEND:VEVENT\n" * 5001 + "END:VCALENDAR",
    ],
)
def test_ics_enforces_size_event_and_date_limits(source):
    with pytest.raises(IcsError):
        parse_ics(source, now=datetime(2026, 11, 30, tzinfo=UTC))
