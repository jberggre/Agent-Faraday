from __future__ import annotations

import json
import threading
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from faraday_ops import google_read


UTC = timezone.utc
SCOPES = [
    "https://www.googleapis.com/auth/calendar.events.readonly",
    "https://www.googleapis.com/auth/tasks.readonly",
    "https://www.googleapis.com/auth/gmail.metadata",
]


class LocalGoogle:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict[str, str], bytes]] = []
        self.responses: dict[str, object] = {}
        self.lock = threading.Lock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _format: str, *args: object) -> None:
                return

            def _handle(self) -> None:
                size = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(size) if size else b""
                with owner.lock:
                    owner.requests.append(
                        (self.command, self.path, dict(self.headers), body)
                    )
                    response = owner.responses.get(
                        urllib.parse.urlsplit(self.path).path,
                        (404, {}, b'{"error":{"status":"NOT_FOUND"}}'),
                    )
                    if isinstance(response, list):
                        response = response.pop(0)
                status, headers, payload = response
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = _handle
            do_POST = _handle

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def json(self, path: str, value: object, status: int = 200) -> None:
        self.responses[path] = (
            status,
            {"Content-Type": "application/json"},
            json.dumps(value).encode(),
        )


@pytest.fixture
def api(monkeypatch):
    server = LocalGoogle()
    monkeypatch.setattr(
        google_read,
        "ENDPOINTS",
        {
            "auth": server.base + "/oauth2/authorize",
            "token": server.base + "/oauth2/token",
            "revoke": server.base + "/oauth2/revoke",
            "calendar": server.base + "/calendar/v3/calendars/primary/events",
            "tasks": server.base + "/tasks/v1/lists/@default/tasks",
            "gmail": server.base + "/gmail/v1/users/me/messages",
            "gmail_message": server.base + "/gmail/v1/users/me/messages/{message_id}",
        },
    )
    try:
        yield server
    finally:
        server.close()


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "faraday"
    monkeypatch.setenv("FARADAY_HOME", str(root))
    return root


def write_client(path: Path, secret: str = "client-secret-private") -> Path:
    path.write_text(
        json.dumps(
            {
                "installed": {
                    "client_id": "client-id",
                    "client_secret": secret,
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                }
            }
        ),
        encoding="utf-8",
    )
    return path


def save_token(home: Path, **values: object) -> Path:
    folder = home / "google"
    folder.mkdir(parents=True, exist_ok=True)
    if not (folder / "client.json").exists():
        (folder / "client.json").write_text(
            json.dumps({"client_id": "client-id", "client_secret": "client-secret-private"}),
            encoding="utf-8",
        )
    token = {
        "access_token": "ya29" + ".x",
        "refresh_token": "refresh-private",
        "expires_at": 2_000_000_000,
        "scope": " ".join(SCOPES),
    }
    token.update(values)
    path = folder / "token.json"
    path.write_text(json.dumps(token), encoding="utf-8")
    return path


def authorize_callback(
    url: str, *, state: str | None = None, path: str | None = None, scopes: str | None = None
) -> bool:
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    redirect = urllib.parse.urlsplit(query["redirect_uri"][0])
    callback_query = {
        "code": ["authorization-code-private"],
        "state": [state if state is not None else query["state"][0]],
    }
    if scopes is not None:
        callback_query["scope"] = [scopes]
    target = urllib.parse.urlunsplit(
        (
            redirect.scheme,
            redirect.netloc,
            path if path is not None else redirect.path,
            urllib.parse.urlencode(callback_query, doseq=True),
            "",
        )
    )
    try:
        with urllib.request.urlopen(target, timeout=2) as response:
            response.read()
        return True
    except OSError:
        return False


def install_token_response(api: LocalGoogle, *, scope: str | None = None) -> None:
    payload = {
        "access_token": "ya29" + ".x",
        "refresh_token": "refresh-private",
        "expires_in": 3600,
    }
    if scope is not None:
        payload["scope"] = scope
    api.json("/oauth2/token", payload)


def test_status_is_local_and_reports_existing_files(home, monkeypatch):
    assert google_read.status() == {"connected": False, "client": False, "scopes": []}
    home.mkdir(parents=True)
    write_client(home / "client-source.json")
    (home / "google").mkdir()
    (home / "google" / "client.json").write_text("{}", encoding="utf-8")
    save_token(home)

    assert google_read.status() == {
        "connected": True,
        "client": True,
        "scopes": SCOPES,
    }


def test_connect_checks_state_with_constant_time_compare(api, home, tmp_path):
    write_client(tmp_path / "client.json")
    install_token_response(api)

    with pytest.raises(google_read.GoogleError, match="authorization"):
        google_read.connect(
            tmp_path / "client.json",
            opener=lambda url: authorize_callback(url, state="wrong-state-private"),
        )

    assert not (home / "google" / "token.json").exists()
    assert not any(path == "/oauth2/token" for _, path, _, _ in api.requests)


def test_connect_rejects_wrong_callback_path(api, home, tmp_path):
    write_client(tmp_path / "client.json")
    install_token_response(api)

    with pytest.raises(google_read.GoogleError, match="callback"):
        google_read.connect(
            tmp_path / "client.json",
            opener=lambda url: authorize_callback(url, path="/not-the-callback"),
        )

    assert not (home / "google" / "token.json").exists()


def test_connect_rejects_granted_scope_outside_allowlist(api, home, tmp_path):
    write_client(tmp_path / "client.json")
    install_token_response(api, scope=" ".join([*SCOPES, "https://www.googleapis.com/auth/drive"]))

    with pytest.raises(google_read.GoogleError, match="scope"):
        google_read.connect(
            tmp_path / "client.json",
            opener=lambda url: authorize_callback(url),
        )

    assert not (home / "google" / "token.json").exists()


def test_connect_creates_private_files(api, home, tmp_path):
    write_client(tmp_path / "client.json")
    install_token_response(api)
    opened: list[str] = []

    result = google_read.connect(
        tmp_path / "client.json",
        opener=lambda url: (opened.append(url), authorize_callback(url))[1],
    )

    folder = home / "google"
    client = json.loads((folder / "client.json").read_text(encoding="utf-8"))
    assert result["connected"] is True
    assert len(opened) == 1
    assert set(client) == {"client_id", "client_secret"}
    assert folder.stat().st_mode & 0o777 == 0o700
    assert (folder / "client.json").stat().st_mode & 0o777 == 0o600
    assert (folder / "token.json").stat().st_mode & 0o777 == 0o600
    assert {method for method, *_ in api.requests} == {"POST"}


def test_account_connect_proves_one_read_without_replacing_legacy(api, home, tmp_path):
    write_client(tmp_path / "client.json")
    install_token_response(api)
    api.json("/calendar/v3/calendars/primary/events", {"items": []})

    account = google_read.connect_account(
        tmp_path / "client.json",
        "Personal calendar",
        opener=lambda url: authorize_callback(url),
    )

    assert account["provider"] == "google"
    assert account["reads"] == ["calendar", "tasks", "mail"]
    assert not (home / "google").exists()
    secret = json.loads(
        (home / "accounts" / account["id"] / "secret.json").read_text()
    )
    assert secret["client"]["client_id"] == "client-id"
    assert [(method, path.split("?", 1)[0]) for method, path, *_ in api.requests] == [
        ("POST", "/oauth2/token"),
        ("GET", "/calendar/v3/calendars/primary/events"),
    ]


def test_atomic_write_preserves_old_file_on_replace_failure(tmp_path, monkeypatch):
    target = tmp_path / "token.json"
    target.write_text("old", encoding="utf-8")

    def fail_replace(_source, _target):
        raise OSError("refresh-private")

    monkeypatch.setattr(google_read.os, "replace", fail_replace)
    with pytest.raises(google_read.GoogleError) as caught:
        google_read._write_json(target, {"access_token": "ya29" + ".x"})

    assert "refresh-private" not in str(caught.value)
    assert target.read_text(encoding="utf-8") == "old"
    assert not list(tmp_path.glob("*.tmp"))


def test_expired_access_token_refreshes_before_get(api, home):
    save_token(home, expires_at=1_000)
    api.json(
        "/oauth2/token",
        {"access_token": "ya29" + ".x", "expires_in": 3600},
    )
    api.json("/calendar/v3/calendars/primary/events", {"items": []})
    api.json("/tasks/v1/lists/@default/tasks", {"items": []})
    api.json("/gmail/v1/users/me/messages", {"messages": []})

    result = google_read.brief(datetime.fromtimestamp(2_000, UTC))

    assert result["calendar"]["ok"] is True
    assert any(method == "POST" and path == "/oauth2/token" for method, path, *_ in api.requests)
    assert all(method == "GET" for method, path, *_ in api.requests if path != "/oauth2/token")
    assert (home / "google" / "token.json").stat().st_mode & 0o777 == 0o600


def test_unauthorized_read_refreshes_once_then_reports_not_connected(api, home):
    save_token(home)
    api.json("/oauth2/token", {"access_token": "ya29" + ".x", "expires_in": 3600})
    api.responses["/calendar/v3/calendars/primary/events"] = [
        (401, {}, b'{"error":"unauthorized"}'),
        (401, {}, b'{"error":"still unauthorized"}'),
    ]
    api.json("/tasks/v1/lists/@default/tasks", {"items": []})
    api.json("/gmail/v1/users/me/messages", {"messages": []})

    result = google_read.brief(datetime(2026, 11, 30, tzinfo=UTC))

    assert result["calendar"]["ok"] is False
    assert result["calendar"]["error"] == "sign in again: faraday google connect"
    assert sum(path == "/oauth2/token" for _, path, *_ in api.requests) == 1
    assert sum(path.startswith("/calendar/") for _, path, *_ in api.requests) == 2


def test_invalid_grant_requires_sign_in_again(api, home):
    save_token(home, expires_at=1_000)
    api.json("/oauth2/token", {"error": "invalid_grant"}, status=400)

    with pytest.raises(google_read.NotConnected, match="sign in again: faraday google connect"):
        google_read._Session(clock=lambda: 2_000).refresh()


def test_disconnect_removes_local_token_when_revocation_fails(api, home):
    token_path = save_token(home)
    api.json("/oauth2/revoke", {"error": "temporary_failure"}, status=500)

    with pytest.raises(google_read.GoogleError, match="credentials were removed"):
        google_read.disconnect()

    assert not token_path.exists()
    assert [(method, path) for method, path, *_ in api.requests] == [
        ("POST", "/oauth2/revoke")
    ]


def test_sensitive_values_never_escape_errors_or_cli_output(
    api, home, tmp_path, capsys, monkeypatch
):
    secret = "client-secret" + "-private"
    write_client(tmp_path / "client.json", secret)
    api.json("/oauth2/token", {"error": "bad_code", "description": secret}, status=400)

    with pytest.raises(google_read.GoogleError) as caught:
        google_read.connect(
            tmp_path / "client.json",
            opener=lambda url: authorize_callback(url),
        )
    assert secret not in str(caught.value)
    assert secret not in repr(caught.value)
    assert "authorization-code-private" not in str(caught.value)
    assert "authorization-code-private" not in repr(caught.value)
    assert "ya29" + ".x" not in repr(caught.value)

    from faraday_ops import cli

    monkeypatch.setattr(google_read.webbrowser, "open", lambda url: authorize_callback(url))
    code = cli.main(["google", "connect", "--client", str(tmp_path / "client.json")])
    output = capsys.readouterr()
    assert code == 1
    assert secret not in output.out + output.err
    assert "authorization-code-private" not in output.out + output.err
    assert "ya29" + ".x" not in output.out + output.err


def test_rejects_non_installed_client_and_unapproved_urls(tmp_path, home):
    bad = tmp_path / "bad.json"
    bad.write_text(
        json.dumps(
            {
                "web": {
                    "client_id": "client-id",
                    "client_secret": "secret-private",
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                }
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(google_read.GoogleError):
        google_read.connect(bad, opener=lambda _url: False)

    write_client(bad)
    value = json.loads(bad.read_text(encoding="utf-8"))
    value["installed"]["auth_uri"] = "https://attacker.example/oauth"
    bad.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(google_read.GoogleError):
        google_read.connect(bad, opener=lambda _url: False)
    assert not (home / "google" / "token.json").exists()


def test_api_redirect_is_not_followed(api, home):
    save_token(home)
    api.responses["/calendar/v3/calendars/primary/events"] = (
        302,
        {"Location": api.base + "/redirect-target"},
        b"",
    )
    api.json("/tasks/v1/lists/@default/tasks", {"items": []})
    api.json("/gmail/v1/users/me/messages", {"messages": []})

    result = google_read.brief(datetime(2026, 11, 30, tzinfo=UTC))

    assert result["calendar"]["ok"] is False
    assert not any(path == "/redirect-target" for _, path, *_ in api.requests)


def test_oversized_api_body_is_a_failure(api, home):
    save_token(home)
    api.responses["/calendar/v3/calendars/primary/events"] = (
        200,
        {"Content-Type": "application/json"},
        b" " * (1_000_001),
    )
    api.json("/tasks/v1/lists/@default/tasks", {"items": []})
    api.json("/gmail/v1/users/me/messages", {"messages": []})

    result = google_read.brief(datetime(2026, 11, 30, tzinfo=UTC))

    assert result["calendar"]["ok"] is False
    assert "too large" in result["calendar"]["error"]
    assert result["tasks"]["ok"] is True
    assert result["mail"]["ok"] is True


def test_one_part_failure_does_not_hide_other_reads(api, home):
    save_token(home)
    api.json(
        "/calendar/v3/calendars/primary/events",
        {"error": {"status": "PERMISSION_DENIED", "message": "secret-private"}},
        status=403,
    )
    api.json("/tasks/v1/lists/@default/tasks", {"items": []})
    api.json("/gmail/v1/users/me/messages", {"messages": []})

    result = google_read.brief(datetime(2026, 11, 30, tzinfo=UTC))

    assert result["calendar"]["ok"] is False
    assert result["calendar"]["error"] == "Google reported PERMISSION_DENIED."
    assert "secret-private" not in json.dumps(result)
    assert result["tasks"]["ok"] is True
    assert result["mail"]["ok"] is True


def test_plain_brief_names_each_section_and_reports_read_errors(home, monkeypatch, capsys):
    from faraday_ops import cli

    report = {
        "ok": False,
        "at": "2026-11-30T12:00:00+00:00",
        "calendar": {"ok": False, "items": [], "error": "PERMISSION_DENIED"},
        "tasks": {"ok": True, "items": [], "error": ""},
        "mail": {"ok": False, "items": [], "error": "UNAVAILABLE"},
    }
    monkeypatch.setattr(cli.config_mod, "load", lambda _path=None: {})
    monkeypatch.setattr(google_read, "brief", lambda: report)

    assert cli.main(["google", "brief"]) == 1
    output = capsys.readouterr().out
    assert "Today\n" in output
    assert "Later this week\n" in output
    assert "Tasks\n" in output
    assert "Unread mail\n" in output
    assert output.count("could not be read: PERMISSION_DENIED") == 2
    assert "could not be read: UNAVAILABLE" in output


def test_mail_reads_only_metadata_headers(api, home):
    save_token(home)
    api.json("/calendar/v3/calendars/primary/events", {"items": []})
    api.json("/tasks/v1/lists/@default/tasks", {"items": []})
    api.json("/gmail/v1/users/me/messages", {"messages": [{"id": "message-1"}]})
    api.json(
        "/gmail/v1/users/me/messages/message-1",
        {
            "snippet": "body-private",
            "payload": {
                "headers": [
                    {"name": "From", "value": "Owner <owner@example.com>"},
                    {"name": "Subject", "value": "A subject"},
                    {"name": "Date", "value": "Mon, 30 Nov 2026 12:00:00 +0000"},
                ]
            },
        },
    )

    result = google_read.brief(datetime(2026, 11, 30, 12, tzinfo=UTC))

    assert result["mail"]["items"] == [
        {
            "from_name": "Owner",
            "from_address": "owner@example.com",
            "subject": "A subject",
            "date": "Mon, 30 Nov 2026 12:00:00 +0000",
        }
    ]
    assert "body-private" not in json.dumps(result)
    requests = [request for request in api.requests if request[1].startswith("/gmail/")]
    assert all(method == "GET" and not body for method, _, _, body in requests)
    list_query = urllib.parse.parse_qs(urllib.parse.urlsplit(requests[0][1]).query)
    assert list_query["labelIds"] == ["INBOX", "UNREAD"]
    assert list_query["maxResults"] == ["8"]
    message_query = urllib.parse.parse_qs(urllib.parse.urlsplit(requests[1][1]).query)
    assert message_query["format"] == ["metadata"]
    assert message_query["metadataHeaders"] == ["From", "Subject", "Date"]
    assert message_query["fields"] == ["payload/headers"]


def test_all_day_dates_are_not_shifted_across_timezones(api, home):
    save_token(home)
    api.json(
        "/calendar/v3/calendars/primary/events",
        {
            "items": [
                {
                    "summary": "All\u202e day\x00",
                    "start": {"date": "2026-12-01"},
                    "end": {"date": "2026-12-02"},
                },
                {
                    "summary": "Timed",
                    "start": {"dateTime": "2026-12-01T00:30:00+14:00"},
                    "end": {"dateTime": "2026-12-01T01:30:00+14:00"},
                },
            ]
        },
    )
    api.json("/tasks/v1/lists/@default/tasks", {"items": []})
    api.json("/gmail/v1/users/me/messages", {"messages": []})

    result = google_read.brief(datetime(2026, 11, 30, 12, tzinfo=UTC))
    all_day, timed = result["calendar"]["items"]

    assert all_day["all_day"] is True
    assert all_day["title"] == "All day"
    assert all_day["start"] == "2026-12-01"
    assert all_day["end"] == "2026-12-02"
    assert timed["all_day"] is False
    assert timed["start"] == "2026-12-01T00:30:00+14:00"


@pytest.mark.parametrize("hours", [-8, 0, 13])
def test_a_task_is_overdue_by_its_own_date_wherever_the_owner_lives(api, home, monkeypatch, hours):
    """Google stores only a date and sends it as midnight UTC; it is not a moment in time."""
    save_token(home)
    zone = timezone(timedelta(hours=hours))
    monkeypatch.setattr(google_read, "_local_date", lambda value: value.astimezone(zone).date())
    api.json("/calendar/v3/calendars/primary/events", {"items": []})
    api.json(
        "/tasks/v1/lists/@default/tasks",
        {
            "items": [
                {"title": "Yesterday", "due": "2026-12-01T00:00:00.000Z"},
                {"title": "Today", "due": "2026-12-02T00:00:00.000Z"},
                {"title": "Odd", "due": "soon"},
            ]
        },
    )
    api.json("/gmail/v1/users/me/messages", {"messages": []})

    result = google_read.brief(datetime(2026, 12, 2, 12, tzinfo=zone))

    assert [(t["title"], t["due"], t["overdue"]) for t in result["tasks"]["items"]] == [
        ("Yesterday", "2026-12-01", True),
        ("Today", "2026-12-02", False),
        ("Odd", "", False),
    ]


def test_disconnect_revokes_the_long_lived_sign_in(api, home):
    save_token(home)
    api.json("/oauth2/revoke", {})
    google_read.disconnect()
    assert b"refresh-private" in api.requests[0][3]


def test_a_decoded_name_cannot_pose_as_the_address(api, home):
    save_token(home)
    api.json("/calendar/v3/calendars/primary/events", {"items": []})
    api.json("/tasks/v1/lists/@default/tasks", {"items": []})
    api.json("/gmail/v1/users/me/messages", {"messages": [{"id": "m"}]})
    trick = "=?utf-8?q?Bank_=3Cboss=40example=2Ecom=3E?= <real@example.com>"
    api.json(
        "/gmail/v1/users/me/messages/m",
        {"payload": {"headers": [{"name": "From", "value": trick}]}},
    )
    (item,) = google_read.brief(datetime(2026, 11, 30, 12, tzinfo=UTC))["mail"]["items"]
    assert item["from_address"] == "real@example.com"
    assert item["from_name"].startswith("Bank")


def test_a_sign_in_that_arrived_is_not_called_a_timeout_while_its_reply_is_sent(api, home, tmp_path, monkeypatch):
    """The listener's thread may still be answering the browser when the result is already here."""
    import time

    write_client(tmp_path / "client.json")
    install_token_response(api)
    module = google_read.connect.__globals__["_Loopback"]
    real = module.wait

    def slow(self):
        real(self)
        time.sleep(0.6)

    monkeypatch.setattr(module, "wait", slow)
    google_read.connect(tmp_path / "client.json", opener=lambda url: authorize_callback(url))
    assert (home / "google" / "token.json").exists()
