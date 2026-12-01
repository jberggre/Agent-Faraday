"""Calendars the way Google, Outlook and Apple really write them."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from faraday_ops.accounts import ics

HOME = timezone(timedelta(hours=-7))
NOW = datetime(2026, 11, 30, 20, tzinfo=HOME)  # a Monday evening, already Tuesday in UTC


def cal(*events: str) -> str:
    body = "".join(f"BEGIN:VEVENT\r\n{event}\r\nEND:VEVENT\r\n" for event in events)
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n{body}END:VCALENDAR\r\n"


def read(*events: str, now=NOW):
    return ics.parse_ics(cal(*events), now=now)


def starts(result):
    return [item["start"] for item in result["items"]]


def test_an_all_day_event_today_is_still_there_in_the_evening():
    result = read("UID:a\r\nSUMMARY:Trip\r\nDTSTART;VALUE=DATE:20261130\r\nDTEND;VALUE=DATE:20261201")
    assert [(i["start"], i["all_day"]) for i in result["items"]] == [("2026-11-30", True)]
    assert starts(read("UID:b\r\nSUMMARY:One day\r\nDTSTART;VALUE=DATE:20261130")) == ["2026-11-30"]
    assert starts(read("UID:c\r\nSUMMARY:Yesterday\r\nDTSTART;VALUE=DATE:20261129")) == []


def test_googles_wkst_does_not_hide_a_weekly_event():
    result = read(
        "UID:w\r\nSUMMARY:Stand-up\r\nDTSTART;TZID=Etc/GMT+7:20200106T090000\r\n"
        "DTEND;TZID=Etc/GMT+7:20200106T091500\r\nRRULE:FREQ=WEEKLY;WKST=SU;BYDAY=TU,TH"
    )
    assert starts(result) == ["2026-12-01T09:00:00-07:00", "2026-12-03T09:00:00-07:00"]
    assert result["not_understood"] == []


def test_old_and_many_recurring_events_do_not_use_up_anything():
    old = [
        f"UID:d{n}\r\nSUMMARY:Daily {n}\r\nDTSTART:19900101T{n % 24:02}0000Z\r\nRRULE:FREQ=DAILY"
        for n in range(300)
    ]
    result = read(*old)
    assert result["not_understood"] == []
    assert len(result["items"]) == 300 * 7


def test_a_birthday_and_a_monthly_day():
    result = read(
        "UID:b\r\nSUMMARY:Birthday\r\nDTSTART;VALUE=DATE:19551203\r\nRRULE:FREQ=YEARLY",
        "UID:r\r\nSUMMARY:Rent\r\nDTSTART;VALUE=DATE:20200101\r\nRRULE:FREQ=MONTHLY;BYMONTHDAY=1",
        "UID:l\r\nSUMMARY:Month end\r\nDTSTART;VALUE=DATE:20200131\r\nRRULE:FREQ=MONTHLY;BYMONTHDAY=-1",
        "UID:t\r\nSUMMARY:First Friday\r\nDTSTART;VALUE=DATE:20200103\r\nRRULE:FREQ=MONTHLY;BYDAY=1FR",
        "UID:y\r\nSUMMARY:Fourth Thursday\r\nDTSTART;VALUE=DATE:20191128\r\nRRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=4TH",
    )
    assert [(i["title"], i["start"]) for i in result["items"]] == [
        ("Month end", "2026-11-30"), ("Rent", "2026-12-01"), ("Birthday", "2026-12-03"), ("First Friday", "2026-12-04"),
    ]


def test_outlook_zone_names_are_known_and_a_strange_one_hides_only_itself():
    result = read(
        "UID:o\r\nSUMMARY:Call\r\nDTSTART;TZID=Pacific Standard Time:20261201T090000",
        "UID:q\r\nSUMMARY:Quoted\r\nDTSTART;TZID=\"W. Europe Standard Time\":20261201T090000",
        "UID:x\r\nSUMMARY:Strange\r\nDTSTART;TZID=Nowhere/At All:20261201T090000",
    )
    assert starts(result) == ["2026-12-01T09:00:00+01:00", "2026-12-01T09:00:00-08:00"]
    assert result["not_understood"] == [{"title": "Strange"}]


@pytest.mark.parametrize(
    "broken",
    ["UID:e\r\nSUMMARY:E\r\nDTSTART:soon", "UID:e\r\nSUMMARY:E", "UID:e\r\nSUMMARY:E\r\nDTSTART:20261201T090000Z\r\nDTEND:20261130T090000Z",
     "UID:e\r\nSUMMARY:E\r\nDTSTART:20261201T090000Z\r\nRRULE:FREQ=MONTHLY;BYSETPOS=-1;BYDAY=FR",
     "UID:e\r\nSUMMARY:E\r\nDTSTART:20261201T090000Z\r\nRRULE:nonsense",
     "UID:e\r\nSUMMARY:E\r\nDTSTART:20261201T090000Z\r\nRDATE:20261202T090000Z",
     "UID:e\r\nSUMMARY:E\r\nDTSTART:99999999T999999Z"],
)
def test_one_bad_event_is_named_and_the_rest_are_shown(broken):
    result = read(broken, "UID:ok\r\nSUMMARY:Fine\r\nDTSTART:20261201T170000Z")
    assert [i["title"] for i in result["items"]] == ["Fine"]
    assert result["not_understood"] == [{"title": "E"}]


def test_an_alarm_does_not_replace_the_event():
    result = read(
        "UID:a\r\nDTSTART:20261201T170000Z\r\nBEGIN:VALARM\r\nSUMMARY:Alarm\r\nTRIGGER:-PT10M\r\n"
        "DURATION:PT5M\r\nEND:VALARM\r\nSUMMARY:Dentist\r\nDURATION:PT1H30M"
    )
    (item,) = result["items"]
    assert (item["title"], item["end"]) == ("Dentist", "2026-12-01T18:30:00+00:00")


def test_a_moved_and_a_cancelled_one_are_matched_whatever_zone_they_were_written_in():
    series = (
        "UID:s\r\nSUMMARY:Series\r\nDTSTART;TZID=Etc/GMT+7:20261101T090000\r\nRRULE:FREQ=DAILY\r\n"
        "EXDATE;TZID=Etc/GMT+7:20261202T090000"
    )
    result = read(
        series,
        "UID:s\r\nRECURRENCE-ID:20261201T160000Z\r\nSUMMARY:Moved\r\nDTSTART:20261201T200000Z",
        "UID:s\r\nRECURRENCE-ID:20261203T160000Z\r\nSTATUS:CANCELLED\r\nDTSTART:20261203T160000Z",
    )
    assert [(i["title"], i["start"][:10]) for i in result["items"]] == [
        ("Moved", "2026-12-01"), ("Series", "2026-12-04"), ("Series", "2026-12-05"),
        ("Series", "2026-12-06"), ("Series", "2026-12-07"),
    ]


def test_count_and_until_end_a_series():
    result = read(
        "UID:c\r\nSUMMARY:Counted\r\nDTSTART:20261129T180000Z\r\nRRULE:FREQ=DAILY;COUNT=4",
        "UID:u\r\nSUMMARY:Until\r\nDTSTART:20200101T190000Z\r\nRRULE:FREQ=DAILY;UNTIL=20261201T190000Z",
        "UID:e\r\nSUMMARY:Ended\r\nDTSTART:20200101T190000Z\r\nRRULE:FREQ=DAILY;COUNT=3",
    )
    assert [(i["title"], i["start"][:10]) for i in result["items"]] == [
        ("Counted", "2026-12-01"), ("Until", "2026-12-01"), ("Counted", "2026-12-02"),
    ]


def test_a_clock_change_keeps_the_wall_time():
    now = datetime(2026, 10, 30, tzinfo=timezone.utc)
    result = read(
        "UID:d\r\nSUMMARY:Daily\r\nDTSTART;TZID=America/New_York:20260101T090000\r\nRRULE:FREQ=DAILY", now=now
    )
    assert {s[11:16] for s in starts(result)} == {"09:00"}
    assert {s[-6:] for s in starts(result)} == {"-04:00", "-05:00"}


def test_every_other_week_counts_weeks_from_the_chosen_first_day():
    event = "UID:i\r\nSUMMARY:X\r\nDTSTART:19970805T090000Z\r\nRRULE:FREQ=WEEKLY;INTERVAL=2;COUNT=4;BYDAY=TU,SU;WKST={}"
    def days(first):
        found = []
        for start in range(0, 40, 7):
            now = datetime(1997, 8, 1, tzinfo=timezone.utc) + timedelta(days=start)
            found += starts(read(event.format(first), now=now))
        return sorted({s[5:10] for s in found})
    # The worked example in RFC 5545, section 3.3.10.
    assert days("MO") == ["08-05", "08-10", "08-19", "08-24"]
    assert days("SU") == ["08-05", "08-17", "08-19", "08-31"]


def test_a_rule_that_would_take_forever_costs_one_event():
    result = read(
        "UID:z\r\nSUMMARY:Huge\r\nDTSTART:00010101T000000Z\r\nRRULE:FREQ=DAILY;COUNT=100000",
        "UID:ok\r\nSUMMARY:Fine\r\nDTSTART:20261201T170000Z",
    )
    assert [i["title"] for i in result["items"]] == ["Fine"]
