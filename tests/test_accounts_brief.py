from __future__ import annotations

from datetime import datetime, timezone
import threading
import time

from faraday_ops import accounts


def test_brief_merges_labels_deduplicates_and_names_failing_accounts(monkeypatch):
    rows = [
        {"id": "a1", "label": "Personal", "provider": "ics", "reads": ["calendar"]},
        {"id": "a2", "label": "Shared", "provider": "caldav", "reads": ["calendar"]},
    ]
    monkeypatch.setattr(accounts.store, "scan", lambda: (rows, []))

    def report(row, _now):
        broken = row["id"] == "a2"
        calendar_items = [
            {
                "title": "Planning",
                "start": "2026-11-30T09:00:00+00:00",
                "end": "2026-11-30T10:00:00+00:00",
                "account": row["label"],
            }
        ]
        return {
            "id": row["id"],
            "label": row["label"],
            "provider": row["provider"],
            "ok": not broken,
            "calendar": {
                "ok": not broken,
                "items": calendar_items,
                "error": "temporarily unavailable" if broken else "",
            },
            "tasks": {"ok": True, "items": [], "error": ""},
            "mail": {"ok": True, "items": [], "error": ""},
        }

    monkeypatch.setattr(accounts, "_read_account", report)
    result = accounts.brief(datetime(2026, 11, 30, tzinfo=timezone.utc))
    assert result["ok"] is False
    assert result["calendar"]["ok"] is False
    assert result["calendar"]["error"] == "Shared: temporarily unavailable"
    assert len(result["calendar"]["items"]) == 1
    assert result["calendar"]["items"][0]["account"] == "Personal"
    assert [row["label"] for row in result["accounts"]] == ["Personal", "Shared"]


def test_brief_never_runs_more_than_eight_accounts_at_once(monkeypatch):
    rows = [
        {"id": f"{index:02}", "label": str(index), "provider": "ics", "reads": ["calendar"]}
        for index in range(12)
    ]
    monkeypatch.setattr(accounts.store, "scan", lambda: (rows, []))
    active = 0
    peak = 0
    lock = threading.Lock()

    def report(row, _now):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.01)
        with lock:
            active -= 1
        return {
            "id": row["id"],
            "label": row["label"],
            "provider": row["provider"],
            "ok": True,
            **{
                part: {"ok": True, "items": [], "error": ""}
                for part in ("calendar", "tasks", "mail")
            },
        }

    monkeypatch.setattr(accounts, "_read_account", report)
    assert accounts.brief()["calendar"]["ok"] is True
    assert peak <= 8


def one(monkeypatch, report, reads=("calendar",), problems=()):
    row = {"id": "a", "label": "Home", "provider": "ics", "reads": list(reads)}
    monkeypatch.setattr(accounts.store, "scan", lambda: ([row], list(problems)))
    monkeypatch.setattr("faraday_ops.accounts.ics.brief_account", lambda _a, _n: report)
    return accounts.brief(datetime(2026, 11, 30, tzinfo=timezone.utc))


def parts(**changed):
    empty = {"ok": True, "items": [], "error": ""}
    return {"ok": True, **{p: dict(empty) for p in ("calendar", "tasks", "mail")}, **changed}


def test_nothing_connected_is_not_nothing_scheduled(monkeypatch):
    monkeypatch.setattr(accounts.store, "scan", lambda: ([], []))
    result = accounts.brief()
    assert all(not result[p]["ok"] and "no connected account" in result[p]["error"] for p in ("calendar", "tasks", "mail"))


def test_only_what_the_owner_asked_for_is_shown(monkeypatch):
    mail = {"ok": True, "items": [{"subject": "Hello"}], "error": ""}
    result = one(monkeypatch, parts(mail=mail))
    assert result["mail"]["items"] == []
    assert result["calendar"]["ok"] is True
    broken = {"ok": False, "items": [], "error": "x"}
    assert one(monkeypatch, parts(mail=broken))["accounts"][0]["ok"] is True


def test_events_that_could_not_be_read_are_mentioned(monkeypatch):
    good = {"ok": True, "items": [{"title": "Fine", "start": "2026-12-01", "end": "2026-12-02"}], "error": ""}
    result = one(monkeypatch, {**parts(calendar=good), "not_understood": [{"title": "Odd"}]})
    assert [i["title"] for i in result["calendar"]["items"]] == ["Fine"]
    assert result["calendar"]["error"] == "Home: 1 event could not be understood"


def test_a_damaged_account_is_said_and_the_rest_still_read(monkeypatch):
    good = {"ok": True, "items": [{"title": "Fine", "start": "2026-12-01", "end": "2026-12-02"}], "error": ""}
    result = one(monkeypatch, parts(calendar=good), problems=["bad: unreadable"])
    assert [i["title"] for i in result["calendar"]["items"]] == ["Fine"]
    assert "could not be read" in result["calendar"]["error"]
