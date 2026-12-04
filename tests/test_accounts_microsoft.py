from __future__ import annotations

from datetime import datetime, timezone
import json
import urllib.parse
import urllib.request
from urllib.parse import parse_qs, urlsplit

import pytest

from faraday_ops.accounts import microsoft, oauth, store


UTC = timezone.utc
SCOPES = " ".join(microsoft.SCOPES)


def test_scope_aliases_are_allowed_but_unrequested_access_is_refused():
    assert microsoft._validate_scopes(
        "offline_access Calendars.ReadBasic Mail.ReadBasic Tasks.Read openid profile email"
    ) == list(microsoft.SCOPES)
    with pytest.raises(oauth.NetworkError, match="unapproved"):
        microsoft._validate_scopes(SCOPES + " User.Read")


def test_public_client_authorization_uses_pkce_loopback_and_exact_scopes(monkeypatch):
    seen = []
    granted = "Calendars.ReadBasic Mail.ReadBasic Tasks.Read openid profile email"

    def fake_request(url, **values):
        seen.append((url, values))
        return 200, {}, json.dumps({
            "access_token": "access" + "-value",
            "refresh_token": "refresh" + "-value",
            "expires_in": 3600,
            "scope": granted,
        }).encode()

    def open_callback(url):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        redirect = urllib.parse.urlsplit(query["redirect_uri"][0])
        target = urllib.parse.urlunsplit((
            "http",
            f"127.0.0.1:{redirect.port}",
            "/",
            urllib.parse.urlencode({
                "code": "auth" + "-code",
                "state": query["state"][0],
            }),
            "",
        ))
        with urllib.request.urlopen(target, timeout=2) as response:
            response.read()
        assert redirect.hostname == "localhost"
        assert redirect.path == "/"
        assert query["scope"] == [SCOPES]
        assert query["code_challenge_method"] == ["S256"]
        assert query["code_challenge"]
        assert query["state"]
        return True

    monkeypatch.setattr(microsoft.oauth, "request", fake_request)
    secret = microsoft.authorize("public-client-id", opener=open_callback, timeout=2)
    assert secret["client_id"] == "public-client-id"
    assert secret["scope"] == SCOPES
    assert len(seen) == 1
    url, options = seen[0]
    assert url == f"{microsoft.AUTHORITY}/token"
    assert options["method"] == "POST"
    assert options["allow_post"] is True
    body = options["body"].decode()
    assert "client_secret" not in body
    assert "public-client-id" in body


def test_graph_reader_uses_only_read_urls_and_limits(monkeypatch):
    seen = []

    def fake_request(url, *, headers, **_kwargs):
        parsed = urlsplit(url)
        query = parse_qs(parsed.query)
        seen.append((parsed.path, query, dict(headers)))
        if parsed.path.endswith("calendarView"):
            result = {"value": [{
                "subject": "Planning",
                "start": {"dateTime": "2026-11-30T09:00:00.0000000"},
                "end": {"dateTime": "2026-11-30T10:00:00"},
                "location": {"displayName": "Home"},
                "webLink": "https://calendar.example.com/item",
            }]}
        elif parsed.path == "/v1.0/me/todo/lists":
            result = {"value": [{"id": "list-1"}]}
        elif parsed.path.endswith("/tasks"):
            result = {"value": [{
                "title": "Due today",
                "dueDateTime": {"dateTime": "2026-11-30T00:00:00Z"},
                "status": "notStarted",
            }]}
        else:
            result = {"value": [{
                "from": {"emailAddress": {"name": "Bank <boss@example.com>", "address": "owner@example.com"}},
                "subject": "Unread",
                "receivedDateTime": "2026-11-30T08:00:00Z",
            }]}
        return 200, {}, json.dumps(result).encode()

    monkeypatch.setattr(microsoft.oauth, "request", fake_request)
    result = microsoft._graph_brief(
        {"access_token": "private" + "-token"},
        datetime(2026, 11, 30, tzinfo=UTC),
    )
    assert result["ok"] is True
    assert result["calendar"]["items"][0]["start"] == "2026-11-30T09:00:00+00:00"
    assert result["mail"]["items"][0]["from_address"] == "owner@example.com"
    paths = [entry[0] for entry in seen]
    assert paths == [
        "/v1.0/me/calendarView",
        "/v1.0/me/todo/lists",
        "/v1.0/me/todo/lists/list-1/tasks",
        "/v1.0/me/mailFolders/inbox/messages",
    ]
    calendar_query = seen[0][1]
    assert calendar_query["$top"] == ["12"]
    assert calendar_query["$select"] == ["subject,start,end,isAllDay,location,webLink"]
    assert seen[0][2]["Prefer"] == 'outlook.timezone="UTC"'
    assert seen[1][1]["$top"] == ["5"]
    assert seen[2][1]["$top"] == ["20"]
    assert seen[2][1]["$filter"] == ["status ne 'completed'"]
    assert seen[3][1]["$filter"] == ["isRead eq false"]
    assert seen[3][1]["$top"] == ["8"]
    assert all("Authorization" in row[2] for row in seen)


def test_rotated_refresh_token_is_saved_locally(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    account = store.create_account(
        "microsoft",
        "Work account",
        ["calendar", "tasks", "mail"],
        {
            "client_id": "public-client",
            "access_token": "old" + "-access",
            "refresh_token": "old" + "-refresh",
            "expires_at": 1,
            "scope": SCOPES,
        },
    )
    monkeypatch.setattr(
        microsoft,
        "_token_request",
        lambda _fields: {
            "access_token": "new" + "-access",
            "refresh_token": "rotated" + "-refresh",
            "expires_in": 3600,
            "scope": SCOPES,
        },
    )
    monkeypatch.setattr(
        microsoft,
        "_graph_brief",
        lambda _secret, _now: {
            "ok": True,
            **{
                part: {"ok": True, "items": [], "error": ""}
                for part in ("calendar", "tasks", "mail")
            },
        },
    )
    assert microsoft.brief_account(account, datetime(2026, 11, 30, tzinfo=UTC))["ok"]
    saved = store.get_secret(account["id"])
    assert saved["refresh_token"] == "rotated-refresh"
    assert saved["access_token"] == "new-access"


@pytest.mark.parametrize("bad_expires", [None, "not-a-number"])
def test_non_numeric_expires_at_triggers_refresh_cleanly(tmp_path, monkeypatch, bad_expires):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    account = store.create_account(
        "microsoft",
        "Work account",
        ["calendar", "tasks", "mail"],
        {
            "client_id": "public-client",
            "access_token": "old-access",
            "refresh_token": "old-refresh",
            "expires_at": bad_expires,
            "scope": SCOPES,
        },
    )
    monkeypatch.setattr(
        microsoft,
        "_token_request",
        lambda _fields: {
            "access_token": "refreshed-access",
            "refresh_token": "refreshed-token",
            "expires_in": 3600,
            "scope": SCOPES,
        },
    )
    monkeypatch.setattr(
        microsoft,
        "_graph_brief",
        lambda _secret, _now: {
            "ok": True,
            **{
                part: {"ok": True, "items": [], "error": ""}
                for part in ("calendar", "tasks", "mail")
            },
        },
    )
    result = microsoft.brief_account(account, datetime(2026, 11, 30, tzinfo=UTC))
    assert result["ok"] is True
    saved = store.get_secret(account["id"])
    assert saved["access_token"] == "refreshed-access"
