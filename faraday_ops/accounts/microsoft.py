"""Read-only public-client calendar, task and mail access."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
import urllib.parse
import webbrowser
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import urlsplit

from . import oauth, store
from .google import _clean, _local_date

AUTHORITY = "https://login.microsoftonline.com/common/oauth2/v2.0"
GRAPH = "https://graph.microsoft.com/v1.0"
SCOPES = (
    "offline_access",
    "https://graph.microsoft.com/Calendars.ReadBasic",
    "https://graph.microsoft.com/Mail.ReadBasic",
    "https://graph.microsoft.com/Tasks.Read",
)
_SCOPE_SHORT = {
    "Calendars.ReadBasic": SCOPES[1],
    "Mail.ReadBasic": SCOPES[2],
    "Tasks.Read": SCOPES[3],
    "offline_access": SCOPES[0],
}
_OPTIONAL_SCOPES = {"openid", "profile", "email"}


def _validate_scopes(value: Any) -> list[str]:
    raw = value.split() if isinstance(value, str) else []
    granted = {_SCOPE_SHORT.get(item, item) for item in raw}
    # Microsoft does not list offline_access in its answer: the refresh token is the sign of it.
    needed = set(SCOPES) - {"offline_access"}
    if granted - set(SCOPES) - _OPTIONAL_SCOPES or not needed.issubset(granted):
        raise oauth.NetworkError("Microsoft granted unapproved access.")
    return list(SCOPES)


class _Callback:
    def __init__(self, timeout: float):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _format: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                owner.path = urllib.parse.urlsplit(self.path).path
                owner.query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"OK")

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.server.timeout = timeout
        self.path = ""
        self.query: dict[str, list[str]] = {}

    @property
    def redirect_uri(self) -> str:
        return f"http://localhost:{self.server.server_port}/"

    def wait(self):
        self.server.handle_request()

    def close(self):
        self.server.server_close()


def authorize(client_id: str, *, opener: Any = None, timeout: float = 180.0) -> dict[str, Any]:
    if not client_id or any(ord(char) < 32 or 127 <= ord(char) < 160 for char in client_id):
        raise oauth.NetworkError("A valid public client ID is required.")
    callback = _Callback(timeout)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    query = urllib.parse.urlencode({
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": callback.redirect_uri,
        "response_mode": "query",
        "scope": " ".join(SCOPES),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    url = f"{AUTHORITY}/authorize?{query}"
    waiter = threading.Thread(target=callback.wait, daemon=True)
    browser_failed = threading.Event()

    def open_sign_in() -> None:
        try:
            if (opener or webbrowser.open)(url) is False:
                browser_failed.set()
        except Exception:  # noqa: BLE001 - any browser failure is reported safely
            browser_failed.set()

    browser = threading.Thread(target=open_sign_in, daemon=True)
    try:
        waiter.start()
        browser.start()
        deadline = time.monotonic() + timeout
        while waiter.is_alive() and not callback.query:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise oauth.NetworkError("Microsoft sign-in timed out.")
            if browser_failed.is_set():
                raise oauth.NetworkError("The Microsoft sign-in page could not be opened.")
            waiter.join(min(remaining, 0.1))
        if not callback.query or callback.path != "/":
            raise oauth.NetworkError("Microsoft sign-in timed out.")
        if not hmac.compare_digest(callback.query.get("state", [""])[0], state):
            raise oauth.NetworkError("Microsoft authorization state did not match.")
        code = callback.query.get("code", [""])[0]
        if callback.query.get("error") or not code:
            raise oauth.NetworkError("Microsoft authorization was not completed.")
        token = _token_request({
            "client_id": client_id,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": callback.redirect_uri,
            "code_verifier": verifier,
            "scope": " ".join(SCOPES),
        })
        _validate_scopes(token.get("scope", " ".join(SCOPES)))
        return _token_secret(client_id, token)
    finally:
        callback.close()
        if waiter.ident is not None:
            waiter.join(timeout=1)
        if browser.ident is not None:
            browser.join(timeout=1)


def _token_request(fields: dict[str, str]) -> dict[str, Any]:
    status, _, body = oauth.request(
        f"{AUTHORITY}/token",
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        body=urllib.parse.urlencode(fields).encode(),
        allow_post=True,
    )
    if status < 200 or status >= 300:
        raise oauth.NetworkError("Microsoft token request failed.")
    try:
        result = json.loads(body.decode())
    except (UnicodeError, ValueError):
        raise oauth.NetworkError("Microsoft token response was unreadable.") from None
    if not isinstance(result, dict) or not isinstance(result.get("access_token"), str):
        raise oauth.NetworkError("Microsoft token request failed.")
    return result


def _token_secret(client_id: str, token: dict[str, Any]) -> dict[str, Any]:
    now = time.time()
    return {
        "client_id": client_id,
        "access_token": token["access_token"],
        "refresh_token": token.get("refresh_token", ""),
        "expires_at": now + max(0, int(token.get("expires_in", 3600))),
        "scope": " ".join(_validate_scopes(token.get("scope", " ".join(SCOPES)))),
    }


def _get(secret: dict[str, Any], url: str, *, prefer_utc: bool = False) -> dict[str, Any]:
    token = secret.get("access_token", "")
    if not isinstance(token, str) or not token:
        raise oauth.NetworkError("Microsoft sign-in is required.")
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    if prefer_utc:
        headers["Prefer"] = 'outlook.timezone="UTC"'
    status, _, body = oauth.request(url, headers=headers)
    if status < 200 or status >= 300:
        raise oauth.NetworkError(f"Microsoft returned HTTP {status}.")
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise oauth.NetworkError("Microsoft returned unreadable data.") from None
    if not isinstance(value, dict):
        raise oauth.NetworkError("Microsoft returned unreadable data.")
    return value


def _url(path: str, params: dict[str, str] | None = None) -> str:
    return f"{GRAPH}{path}" + (f"?{urllib.parse.urlencode(params)}" if params else "")


def _graph_time(value: dict[str, Any]) -> str:
    """Graph was asked for UTC and answers without saying so; say so."""
    text = _clean(value.get("dateTime"), 80)
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return ""
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).isoformat()


def _https_link(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    try:
        parsed = urlsplit(value)
    except ValueError:
        return ""
    return (
        _clean(value, 500)
        if parsed.scheme == "https"
        and parsed.netloc
        and parsed.username is None
        and parsed.password is None
        else ""
    )


def _graph_brief(secret: dict[str, Any], now: datetime) -> dict[str, Any]:
    calendar = {"ok": True, "items": [], "error": ""}
    tasks = {"ok": True, "items": [], "error": ""}
    mail = {"ok": True, "items": [], "error": ""}
    start = now.astimezone(timezone.utc)
    end = start + timedelta(days=7)
    today = _local_date(now).isoformat()
    try:
        params = {
            "startDateTime": start.isoformat(),
            "endDateTime": end.isoformat(),
            "$select": "subject,start,end,isAllDay,location,webLink",
            "$top": "12",
        }
        data = _get(secret, _url("/me/calendarView", params), prefer_utc=True)
        for event in data.get("value", [])[:12]:
            if not isinstance(event, dict):
                continue
            start_obj = event.get("start") if isinstance(event.get("start"), dict) else {}
            end_obj = event.get("end") if isinstance(event.get("end"), dict) else {}
            start_value = _graph_time(start_obj)
            end_value = _graph_time(end_obj)
            all_day = bool(event.get("isAllDay"))
            if all_day:
                start_value, end_value = start_value[:10], end_value[:10]
            location = event.get("location")
            calendar["items"].append({
                "title": _clean(event.get("subject"), 200),
                "start": start_value,
                "end": end_value,
                "all_day": all_day,
                "location": _clean(location.get("displayName"), 200) if isinstance(location, dict) else "",
                "link": _https_link(event.get("webLink")),
            })
    except (oauth.NetworkError, AttributeError, TypeError) as exc:
        calendar.update(ok=False, error=str(exc) if isinstance(exc, oauth.NetworkError) else "Microsoft calendar data was unreadable.")
    try:
        lists = _get(secret, _url("/me/todo/lists", {"$top": "5"})).get("value", [])
        for todo_list in lists[:5]:
            if not isinstance(todo_list, dict) or not isinstance(todo_list.get("id"), str):
                continue
            path = f"/me/todo/lists/{urllib.parse.quote(todo_list['id'], safe='')}/tasks"
            for task in _get(secret, _url(path, {"$top": "20", "$filter": "status ne 'completed'"})).get("value", []):
                if not isinstance(task, dict) or task.get("status") == "completed":
                    continue
                due_raw = task.get("dueDateTime", {})
                due = due_raw.get("dateTime", "") if isinstance(due_raw, dict) else ""
                due_date = str(due)[:10] if due else ""
                tasks["items"].append({
                    "title": _clean(task.get("title"), 200),
                    "due": due_date,
                    "overdue": bool(due_date and due_date < today),
                })
                if len(tasks["items"]) >= 20:
                    break
            if len(tasks["items"]) >= 20:
                break
    except (oauth.NetworkError, AttributeError, TypeError) as exc:
        tasks.update(ok=False, error=str(exc) if isinstance(exc, oauth.NetworkError) else "Microsoft task data was unreadable.")
    try:
        path = "/me/mailFolders/inbox/messages"
        data = _get(secret, _url(path, {
            "$filter": "isRead eq false",
            "$select": "from,subject,receivedDateTime",
            "$top": "8",
        }))
        for message in data.get("value", [])[:8]:
            if not isinstance(message, dict):
                continue
            sender = message.get("from", {}).get("emailAddress", {})
            address = sender.get("address", "") if isinstance(sender, dict) else ""
            # Two fields, never joined and parsed: a name could then pose as the address.
            name = sender.get("name", "") if isinstance(sender, dict) else ""
            mail["items"].append({
                "from_name": _clean(name, 200),
                "from_address": _clean(address, 200),
                "subject": _clean(message.get("subject"), 200),
                "date": _clean(message.get("receivedDateTime"), 100),
            })
    except (oauth.NetworkError, AttributeError, TypeError) as exc:
        mail.update(ok=False, error=str(exc) if isinstance(exc, oauth.NetworkError) else "Microsoft mail data was unreadable.")
    return {"ok": calendar["ok"] and tasks["ok"] and mail["ok"], "calendar": calendar, "tasks": tasks, "mail": mail}


def brief_account(account: dict[str, Any], now: datetime) -> dict[str, Any]:
    secret = store.get_secret(account["id"])
    if not isinstance(secret.get("client_id"), str):
        raise oauth.NetworkError("Microsoft sign-in is required again.")
    raw_exp = secret.get("expires_at")
    try:
        expires_at = float(raw_exp) if raw_exp is not None else 0.0
    except (TypeError, ValueError):
        expires_at = 0.0
    if expires_at - time.time() < 60:
        refresh = secret.get("refresh_token")
        if not isinstance(refresh, str) or not refresh:
            raise oauth.NetworkError("Microsoft sign-in is required again.")
        token = _token_request({
            "client_id": str(secret["client_id"]),
            "grant_type": "refresh_token",
            "refresh_token": refresh,
            "scope": " ".join(SCOPES),
        })
        _validate_scopes(token.get("scope", secret.get("scope", "")))
        updated = _token_secret(str(secret["client_id"]), token)
        if not updated.get("refresh_token"):
            updated["refresh_token"] = refresh
        store.save_secret(account["id"], updated)
        secret = updated
    return _graph_brief(secret, now)


def disconnect_message() -> str:
    return "Remove Microsoft access at https://account.live.com/consent/Manage or https://myapps.microsoft.com."
