from __future__ import annotations

from datetime import datetime, timezone

import pytest

from faraday_ops.accounts import caldav, oauth


def test_caldav_refuses_dtd_and_entity_declarations():
    for body in (
        b'<!DOCTYPE x [<!ENTITY e "x">]><x/>',
        b'<!ENTITY e "x"><x/>',
        '<!DOCTYPE x><x/>'.encode("utf-16"),
    ):
        with pytest.raises(oauth.NetworkError, match="rejected"):
            caldav.parse_response(body)


def test_caldav_probe_uses_report_and_credentials_are_not_in_request_body(monkeypatch):
    seen = []
    response = (
        b'<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
        b'<d:response><d:href>/calendar/</d:href></d:response></d:multistatus>'
    )

    def fake_request(url, **values):
        seen.append((url, values))
        return 207, {}, response

    monkeypatch.setattr(caldav.oauth, "request", fake_request)
    password = "sec" + "ret"
    caldav.probe(
        "https://calendar.example.com/home/",
        "owner@example.com",
        password,
    )
    # One question asking for both kinds at once matches nothing: no entry is an event and a task.
    kinds = [(b"VEVENT" in v["body"], b"VTODO" in v["body"]) for _, v in seen]
    assert kinds == [(True, False), (False, True)]
    for _, values in seen:
        assert values["method"] == "REPORT"
        assert values["headers"]["Authorization"].startswith("Basic ")
        assert password.encode() not in values["body"]


def test_events_and_tasks_both_arrive(monkeypatch):
    def reply(text):
        return (
            '<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:response><d:href>/a</d:href>'
            f"<d:propstat><d:prop><c:calendar-data>{text}</c:calendar-data></d:prop></d:propstat></d:response></d:multistatus>"
        ).encode()

    event = "BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:a\nSUMMARY:Lunch\nDTSTART:20261201T190000Z\nEND:VEVENT\nEND:VCALENDAR"
    task = "BEGIN:VCALENDAR\nBEGIN:VTODO\nSUMMARY:Call\nDUE:20261201T190000Z\nEND:VTODO\nEND:VCALENDAR"

    def fake_request(url, **values):
        return 207, {}, reply(event if b"VEVENT" in values["body"] else task)

    monkeypatch.setattr(caldav.oauth, "request", fake_request)
    monkeypatch.setattr(
        caldav.store, "get_secret", lambda _i: {"url": "https://c.example.com/", "user": "o", "password": "p" + "w"}
    )
    out = caldav.brief_account({"id": "x"}, datetime(2026, 11, 30, tzinfo=timezone.utc))
    assert [e["title"] for e in out["calendar"]["items"]] == ["Lunch"]
    assert [t["title"] for t in out["tasks"]["items"]] == ["Call"]


def test_task_dates_stay_dates_without_timezone_conversion(monkeypatch):
    monkeypatch.setattr(caldav, "_local_date", lambda value: value.date())
    tasks = caldav._parse_todos(
        "BEGIN:VTODO\nSUMMARY:Due\\, soon\nDUE;VALUE=DATE:20261129\n"
        "END:VTODO\nBEGIN:VTODO\nSTATUS:COMPLETED\nEND:VTODO",
        datetime(2026, 11, 30, tzinfo=timezone.utc),
    )
    assert tasks == [{
        "title": "Due, soon",
        "due": "2026-11-29",
        "overdue": True,
    }]
