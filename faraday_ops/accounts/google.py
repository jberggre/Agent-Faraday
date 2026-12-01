"""Read-only Google Calendar, Tasks and Gmail access for the local owner."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from email.header import decode_header, make_header
from email.utils import parseaddr
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .. import paths

SCOPES = (
    "https://www.googleapis.com/auth/calendar.events.readonly",
    "https://www.googleapis.com/auth/tasks.readonly",
    "https://www.googleapis.com/auth/gmail.metadata",
)

ENDPOINTS = {
    "auth": "https://accounts.google.com/o/oauth2/v2/auth",
    "token": "https://oauth2.googleapis.com/token",
    "revoke": "https://oauth2.googleapis.com/revoke",
    "calendar": "https://www.googleapis.com/calendar/v3/calendars/primary/events",
    "tasks": "https://tasks.googleapis.com/tasks/v1/lists/@default/tasks",
    "gmail": "https://gmail.googleapis.com/gmail/v1/users/me/messages",
    "gmail_message": "https://gmail.googleapis.com/gmail/v1/users/me/messages/{message_id}",
}

BODY_LIMIT = 1_000_000
REQUEST_TIMEOUT = 10.0
SIGN_IN_TIMEOUT = 180.0
_BIDI = {
    "\u061c",
    "\u200e",
    "\u200f",
    "\u202a",
    "\u202b",
    "\u202c",
    "\u202d",
    "\u202e",
    "\u2066",
    "\u2067",
    "\u2068",
    "\u2069",
}


class GoogleError(RuntimeError):
    """A safe, owner-readable Google connection or read failure."""


class NotConnected(GoogleError):
    """Google access is absent or must be authorized again."""


class _HTTPFailure(Exception):
    def __init__(self, status: int, word: str = "") -> None:
        self.status = status
        self.word = word


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _safe_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_NoRedirect)


def _google_dir(*, create: bool) -> Path:
    folder = paths.home() / "google"
    if folder.is_symlink():
        raise GoogleError("Google credential folder is not a regular directory.")
    if create:
        try:
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            folder.chmod(0o700)
        except OSError:
            raise GoogleError("Google credential folder could not be secured.") from None
    if folder.exists() and not folder.is_dir():
        raise GoogleError("Google credential folder is not a directory.")
    return folder


def _read_json(path: Path) -> dict[str, Any]:
    if path.is_symlink():
        raise GoogleError("Google credentials could not be read.")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        raise GoogleError("Google credentials could not be read.") from None
    if not isinstance(value, dict):
        raise GoogleError("Google credentials could not be read.")
    return value


def _write_json(path: Path, value: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.parent.chmod(0o700)
        descriptor, temporary = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
        )
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(value, stream, separators=(",", ":"), ensure_ascii=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        except BaseException:
            try:
                os.close(descriptor)
            except OSError:
                pass
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
    except BaseException as exc:
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        raise GoogleError("Google credentials could not be saved.") from None


def _scopes(value: Any) -> list[str]:
    if isinstance(value, str):
        raw = value.split()
    elif isinstance(value, (tuple, list)) and all(isinstance(item, str) for item in value):
        raw = list(value)
    else:
        return []
    return list(dict.fromkeys(raw))


def _valid_grants(granted: Any) -> list[str]:
    scopes = _scopes(granted)
    if not scopes or any(scope not in SCOPES for scope in scopes):
        raise GoogleError("Google granted an unapproved scope.")
    return scopes


def _client_credentials(path: str | os.PathLike[str]) -> dict[str, str]:
    value = _read_json(Path(path).expanduser())
    installed = value.get("installed")
    if not isinstance(installed, dict):
        raise GoogleError("The client file is not an installed-app client.")
    client_id = installed.get("client_id")
    client_secret = installed.get("client_secret")
    auth_uri = installed.get("auth_uri")
    token_uri = installed.get("token_uri")
    if not all(isinstance(item, str) and item for item in (client_id, client_secret)):
        raise GoogleError("The installed-app client file is incomplete.")
    if not _approved_client_url(auth_uri, "accounts.google.com"):
        raise GoogleError("The installed-app authorization endpoint is not approved.")
    if not _approved_client_url(token_uri, "oauth2.googleapis.com"):
        raise GoogleError("The installed-app token endpoint is not approved.")
    return {"client_id": client_id, "client_secret": client_secret}


def _approved_client_url(value: Any, hostname: str) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = urlsplit(value)
        return (
            parsed.scheme == "https"
            and parsed.hostname == hostname
            and parsed.username is None
            and parsed.password is None
            and parsed.port in (None, 443)
        )
    except ValueError:
        return False


def _status_word(payload: bytes) -> str:
    try:
        value = json.loads(payload[:BODY_LIMIT].decode("utf-8"))
        error = value.get("error", "")
        raw = error.get("status", "") if isinstance(error, dict) else error
        if not raw and isinstance(error, dict):
            raw = error.get("code", "")
        if raw == "invalid_grant":
            return "INVALID_GRANT"
        if isinstance(raw, str) and raw and len(raw) <= 48:
            if all(char.isascii() and (char.isupper() or char.isdigit() or char == "_") for char in raw):
                return raw
    except (UnicodeError, ValueError, AttributeError):
        pass
    return ""


def _open_bytes(
    request: urllib.request.Request,
    *,
    timeout: float,
    limit: int = BODY_LIMIT,
    opener: urllib.request.OpenerDirector | None = None,
) -> bytes:
    try:
        with (opener or _safe_opener()).open(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            if status in (301, 302, 303, 307, 308):
                raise GoogleError("Google redirected a read request.")
            payload = response.read(limit + 1)
            if len(payload) > limit:
                raise GoogleError("Google response was too large.")
            return payload
    except urllib.error.HTTPError as exc:
        try:
            payload = exc.read(limit + 1)
        except OSError:
            payload = b""
        word = _status_word(payload)
        raise _HTTPFailure(exc.code, word) from None
    except GoogleError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError):
        raise GoogleError("Google could not be reached.") from None


def _request_json(
    method: str,
    url: str,
    *,
    fields: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = REQUEST_TIMEOUT,
    opener: urllib.request.OpenerDirector | None = None,
) -> dict[str, Any]:
    if fields is not None:
        encoded = urllib.parse.urlencode(fields).encode("utf-8")
    else:
        encoded = None
    request = urllib.request.Request(
        url,
        data=encoded,
        headers=headers or {},
        method=method,
    )
    payload = _open_bytes(request, timeout=timeout, opener=opener)
    try:
        result = json.loads(payload.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise GoogleError("Google returned an unreadable response.") from None
    if not isinstance(result, dict):
        raise GoogleError("Google returned an unreadable response.")
    return result


def _pretty_http_error(exc: _HTTPFailure) -> str:
    if exc.status in (403, 429) or exc.status >= 500:
        return f"Google reported {exc.word}." if exc.word else "Google could not complete the request."
    return f"Google returned HTTP {exc.status}."


def _local_date(value: datetime) -> date:
    return value.astimezone().date()


def _clean(value: Any, limit: int = 500) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = "".join(
        char
        for char in value
        if char not in _BIDI and not (ord(char) < 32 or 127 <= ord(char) < 160)
    )
    return cleaned.strip()[:limit]


def _now(value: datetime | None) -> datetime:
    moment = value or datetime.now().astimezone()
    if moment.tzinfo is None:
        return moment.astimezone()
    return moment


def _iso(value: datetime) -> str:
    return value.isoformat()


def _expiry(token: dict[str, Any]) -> float:
    value = token.get("expires_at", 0)
    return float(value) if isinstance(value, (int, float)) else 0.0


class _Session:
    def __init__(
        self,
        *,
        opener: urllib.request.OpenerDirector | None = None,
        clock: Any = time.time,
        account: dict[str, Any] | None = None,
        secret: dict[str, Any] | None = None,
    ) -> None:
        self.opener = opener
        self.clock = clock
        self.account = account
        self.stored_secret = None
        if secret is not None:
            self.client = secret.get("client", {})
            self.token = secret.get("token", {})
            self.token_path = None
        elif account is not None and account.get("id") != "google-legacy":
            from . import store

            self.stored_secret = store.get_secret(account["id"])
            self.client = self.stored_secret.get("client", {})
            self.token = self.stored_secret.get("token", {})
            self.token_path = None
        else:
            folder = _google_dir(create=False)
            client_path, token_path = folder / "client.json", folder / "token.json"
            if not client_path.is_file() or not token_path.is_file():
                raise NotConnected("Google is not connected; run faraday google connect.")
            self.client = _read_json(client_path)
            self.token_path = token_path
            self.token = _read_json(token_path)
        if not all(
            isinstance(self.client.get(key), str) and self.client[key]
            for key in ("client_id", "client_secret")
        ):
            raise NotConnected("Google is not connected; run faraday google connect.")
        self.granted = _scopes(self.token.get("scope"))
        if not self.granted or any(scope not in SCOPES for scope in self.granted):
            raise NotConnected("Google is not connected; run faraday google connect.")
        self.lock = threading.Lock()

    def _post_token(self, fields: dict[str, str]) -> dict[str, Any]:
        try:
            return _request_json(
                "POST",
                ENDPOINTS["token"],
                fields=fields,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                opener=self.opener,
            )
        except _HTTPFailure as exc:
            if exc.status == 400 and exc.word == "INVALID_GRANT":
                raise NotConnected("sign in again: faraday google connect") from None
            raise GoogleError("Google token refresh failed.") from None
        except GoogleError:
            raise

    def refresh(self, *, old_token: str | None = None) -> str:
        with self.lock:
            current = self.token.get("access_token")
            if old_token is not None and current != old_token:
                return str(current)
            if old_token is None and _expiry(self.token) - self.clock() >= 60:
                return str(current)
            refresh_token = self.token.get("refresh_token")
            if not isinstance(refresh_token, str) or not refresh_token:
                raise NotConnected("sign in again: faraday google connect")
            payload = self._post_token(
                {
                    "client_id": str(self.client["client_id"]),
                    "client_secret": str(self.client["client_secret"]),
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                }
            )
            access = payload.get("access_token")
            if not isinstance(access, str) or not access:
                raise GoogleError("Google token refresh failed.")
            granted = payload.get("scope", self.token.get("scope"))
            scopes = _valid_grants(granted)
            updated = dict(self.token)
            updated.update(
                {
                    "access_token": access,
                    "expires_at": self.clock() + max(0, int(payload.get("expires_in", 3600))),
                    "scope": " ".join(scopes),
                }
            )
            if isinstance(payload.get("refresh_token"), str):
                updated["refresh_token"] = payload["refresh_token"]
            if self.stored_secret is not None:
                from . import store

                self.stored_secret["token"] = updated
                store.save_secret(self.account["id"], self.stored_secret)
            elif self.token_path is not None:
                _write_json(self.token_path, updated)
            self.token = updated
            self.granted = scopes
            return access

    def get(self, url: str, *, deadline: float) -> dict[str, Any]:
        access = self.token.get("access_token")
        if not isinstance(access, str) or not access or _expiry(self.token) - self.clock() < 60:
            access = self.refresh()
        for attempt in range(2):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise GoogleError("Google read took too long.")
            request = urllib.request.Request(
                url,
                headers={"Authorization": f"Bearer {access}"},
                method="GET",
            )
            try:
                payload = _open_bytes(
                    request,
                    timeout=min(REQUEST_TIMEOUT, remaining),
                    opener=self.opener,
                )
                try:
                    value = json.loads(payload.decode("utf-8"))
                except (UnicodeError, ValueError):
                    raise GoogleError("Google returned an unreadable response.") from None
                if not isinstance(value, dict):
                    raise GoogleError("Google returned an unreadable response.")
                return value
            except _HTTPFailure as exc:
                if exc.status == 401 and attempt == 0:
                    access = self.refresh(old_token=access)
                    continue
                if exc.status == 401:
                    raise NotConnected("sign in again: faraday google connect") from None
                raise GoogleError(_pretty_http_error(exc)) from None
        raise NotConnected("sign in again: faraday google connect")


def status() -> dict[str, Any]:
    folder = _google_dir(create=False)
    client_path, token_path = folder / "client.json", folder / "token.json"
    client_ok = client_path.is_file() and not client_path.is_symlink()
    scopes: list[str] = []
    connected = False
    if token_path.is_file() and not token_path.is_symlink():
        try:
            token = _read_json(token_path)
            scopes = _scopes(token.get("scope"))
            connected = (
                isinstance(token.get("access_token"), str)
                and bool(token["access_token"])
                and bool(scopes)
                and all(scope in SCOPES for scope in scopes)
            )
        except GoogleError:
            pass
    return {
        "connected": connected,
        "client": client_ok,
        "scopes": scopes if connected else [],
    }


class _Loopback:
    def __init__(self, timeout: float) -> None:
        from http.server import BaseHTTPRequestHandler, HTTPServer

        self.result: dict[str, list[str]] | None = None
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _format: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                owner.path = urllib.parse.urlsplit(self.path).path
                owner.result = urllib.parse.parse_qs(
                    urllib.parse.urlsplit(self.path).query, keep_blank_values=True
                )
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"OK")

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.server.timeout = timeout
        self.path = ""
        self.expected_path = "/oauth2/callback"

    @property
    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}{self.expected_path}"

    def wait(self) -> None:
        self.server.handle_request()

    def close(self) -> None:
        self.server.server_close()


def connect(
    client_file: str | os.PathLike[str],
    *,
    opener: Any = None,
    timeout_s: float = SIGN_IN_TIMEOUT,
) -> dict[str, Any]:
    client = _client_credentials(client_file)
    folder = _google_dir(create=True)
    _write_json(folder / "client.json", client)
    listener = _Loopback(timeout_s)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(32)
    query = urllib.parse.urlencode(
        {
            "client_id": client["client_id"],
            "redirect_uri": listener.redirect_uri,
            "response_type": "code",
            "scope": " ".join(SCOPES),
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent",
        }
    )
    authorization_url = f"{ENDPOINTS['auth']}?{query}"
    waiter = threading.Thread(target=listener.wait, daemon=True)
    browser_failed = threading.Event()

    def open_sign_in() -> None:
        try:
            if (opener or webbrowser.open)(authorization_url) is False:
                browser_failed.set()
        except Exception:  # noqa: BLE001 - any browser failure is reported the same way
            browser_failed.set()

    browser = threading.Thread(target=open_sign_in, daemon=True)
    try:
        waiter.start()
        browser.start()
        deadline = time.monotonic() + timeout_s
        while waiter.is_alive() and listener.result is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise GoogleError("Google sign-in timed out.")
            if browser_failed.is_set():
                raise GoogleError("The Google sign-in page could not be opened.")
            waiter.join(min(remaining, 0.1))
        if listener.result is None:  # its thread may still be answering the browser: that is not a timeout
            raise GoogleError("Google sign-in timed out.")
        callback = listener.result
        if listener.path != listener.expected_path:
            raise GoogleError("Google sign-in callback path was not accepted.")
        returned_state = callback.get("state", [""])[0]
        if not hmac.compare_digest(returned_state, state):
            raise GoogleError("Google authorization state did not match.")
        if callback.get("error"):
            raise GoogleError("Google authorization was not completed.")
        code = callback.get("code", [""])[0]
        if not code:
            raise GoogleError("Google authorization returned no code.")
        if "scope" in callback:
            _valid_grants(callback["scope"][0])
        payload = _request_json(
            "POST",
            ENDPOINTS["token"],
            fields={
                "client_id": client["client_id"],
                "client_secret": client["client_secret"],
                "code": code,
                "code_verifier": verifier,
                "grant_type": "authorization_code",
                "redirect_uri": listener.redirect_uri,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        granted = _valid_grants(payload.get("scope", " ".join(SCOPES)))
        access = payload.get("access_token")
        refresh_token = payload.get("refresh_token")
        if not isinstance(access, str) or not access:
            raise GoogleError("Google authorization returned no access token.")
        token = {
            "access_token": access,
            "refresh_token": refresh_token if isinstance(refresh_token, str) else "",
            "expires_at": time.time() + max(0, int(payload.get("expires_in", 3600))),
            "scope": " ".join(granted),
        }
        _write_json(folder / "token.json", token)
        return status()
    except _HTTPFailure as exc:
        raise GoogleError(_pretty_http_error(exc)) from None
    except (KeyError, TypeError, ValueError):
        raise GoogleError("Google sign-in response was not accepted.") from None
    finally:
        listener.close()
        if waiter.ident is not None:
            waiter.join(timeout=1)


def connect_account(
    client_file: str | os.PathLike[str],
    label: str,
    *,
    opener: Any = None,
    timeout_s: float = SIGN_IN_TIMEOUT,
) -> dict[str, Any]:
    client = _client_credentials(client_file)
    listener = _Loopback(timeout_s)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()
    ).decode().rstrip("=")
    state = secrets.token_urlsafe(32)
    query = urllib.parse.urlencode(
        {
            "client_id": client["client_id"],
            "redirect_uri": listener.redirect_uri,
            "response_type": "code",
            "scope": " ".join(SCOPES),
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent",
        }
    )
    authorization_url = f"{ENDPOINTS['auth']}?{query}"
    waiter = threading.Thread(target=listener.wait, daemon=True)
    browser_failed = threading.Event()

    def open_sign_in() -> None:
        try:
            if (opener or webbrowser.open)(authorization_url) is False:
                browser_failed.set()
        except Exception:  # noqa: BLE001 - any browser failure is reported the same way
            browser_failed.set()

    browser = threading.Thread(target=open_sign_in, daemon=True)
    try:
        waiter.start()
        browser.start()
        deadline = time.monotonic() + timeout_s
        while waiter.is_alive() and listener.result is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise GoogleError("Google sign-in timed out.")
            if browser_failed.is_set():
                raise GoogleError("The Google sign-in page could not be opened.")
            waiter.join(min(remaining, 0.1))
        if listener.result is None:  # its thread may still be answering the browser: that is not a timeout
            raise GoogleError("Google sign-in timed out.")
        if listener.path != listener.expected_path:
            raise GoogleError("Google sign-in callback path was not accepted.")
        callback = listener.result
        if not hmac.compare_digest(callback.get("state", [""])[0], state):
            raise GoogleError("Google authorization state did not match.")
        if callback.get("error"):
            raise GoogleError("Google authorization was not completed.")
        code = callback.get("code", [""])[0]
        if not code:
            raise GoogleError("Google authorization returned no code.")
        if "scope" in callback:
            _valid_grants(callback["scope"][0])
        payload = _request_json(
            "POST",
            ENDPOINTS["token"],
            fields={
                "client_id": client["client_id"],
                "client_secret": client["client_secret"],
                "code": code,
                "code_verifier": verifier,
                "grant_type": "authorization_code",
                "redirect_uri": listener.redirect_uri,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        granted = _valid_grants(payload.get("scope", " ".join(SCOPES)))
        access = payload.get("access_token")
        refresh_token = payload.get("refresh_token")
        if not isinstance(access, str) or not access:
            raise GoogleError("Google authorization returned no access token.")
        token = {
            "access_token": access,
            "refresh_token": refresh_token if isinstance(refresh_token, str) else "",
            "expires_at": time.time() + max(0, int(payload.get("expires_in", 3600))),
            "scope": " ".join(granted),
        }
        secret = {"client": client, "token": token}
        session = _Session(clock=time.time, secret=secret)
        available = {
            "calendar": SCOPES[0],
            "tasks": SCOPES[1],
            "mail": SCOPES[2],
        }
        readers = {"calendar": _calendar, "tasks": _tasks, "mail": _mail}
        reads = [part for part, scope in available.items() if scope in granted]
        if not reads:
            raise GoogleError("Google granted no supported read access.")
        readers[reads[0]](session, datetime.now().astimezone())
        from . import store

        return store.create_account("google", label, reads, secret)
    except _HTTPFailure as exc:
        raise GoogleError(_pretty_http_error(exc)) from None
    except (KeyError, TypeError, ValueError):
        raise GoogleError("Google sign-in response was not accepted.") from None
    finally:
        listener.close()
        if waiter.ident is not None:
            waiter.join(timeout=1)


def disconnect() -> dict[str, Any]:
    folder = _google_dir(create=False)
    token_path = folder / "token.json"
    if not token_path.exists():
        return {"connected": False, "revoked": True}
    revoke_error = False
    try:
        token = _read_json(token_path)
        # Revoking the long-lived token ends the access token too; the reverse is not certain.
        doomed = token.get("refresh_token") or token.get("access_token")
        if isinstance(doomed, str) and doomed:
            _request_json(
                "POST",
                ENDPOINTS["revoke"],
                fields={"token": doomed},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
    except (_HTTPFailure, GoogleError, OSError):
        revoke_error = True
    finally:
        try:
            token_path.unlink(missing_ok=True)
        except OSError:
            revoke_error = True
    if revoke_error:
        raise GoogleError("Google credentials were removed, but revocation failed.") from None
    return {"connected": False, "revoked": True}


def disconnect_account(account_id: str) -> dict[str, Any]:
    from . import store

    account = store.get_account(account_id)
    if account.get("_legacy"):
        raise GoogleError("Disconnect the legacy account with faraday google disconnect.")
    revoke_error = False
    try:
        secret = store.get_secret(account_id)
        token = secret.get("token", {})
        doomed = token.get("refresh_token") or token.get("access_token")
        if isinstance(doomed, str) and doomed:
            request = urllib.request.Request(
                ENDPOINTS["revoke"],
                data=urllib.parse.urlencode({"token": doomed}).encode("utf-8"),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            _open_bytes(request, timeout=REQUEST_TIMEOUT)
    except (_HTTPFailure, GoogleError, OSError):
        revoke_error = True
    finally:
        try:
            store.remove_account(account_id)
        except store.AccountError:
            revoke_error = True
    if revoke_error:
        raise GoogleError("Google credentials were removed, but revocation failed.") from None
    return {"removed": account_id, "revoked": True}


def _query_url(endpoint: str, values: list[tuple[str, str]]) -> str:
    return endpoint + "?" + urllib.parse.urlencode(values)


def _calendar(session: _Session, now: datetime) -> dict[str, Any]:
    deadline = time.monotonic() + REQUEST_TIMEOUT
    url = _query_url(
        ENDPOINTS["calendar"],
        [
            ("timeMin", _iso(now)),
            ("timeMax", _iso(now + timedelta(days=7))),
            ("singleEvents", "true"),
            ("orderBy", "startTime"),
            ("maxResults", "12"),
        ],
    )
    data = session.get(url, deadline=deadline)
    items = []
    event_list = data.get("items", [])
    if not isinstance(event_list, list):
        raise GoogleError("Google returned an unreadable calendar response.")
    for event in event_list[:12]:
        if not isinstance(event, dict):
            continue
        start = event.get("start") if isinstance(event.get("start"), dict) else {}
        end = event.get("end") if isinstance(event.get("end"), dict) else {}
        start_value = start.get("date") or start.get("dateTime") or ""
        end_value = end.get("date") or end.get("dateTime") or ""
        link = event.get("htmlLink", "")
        try:
            parsed_link = urlsplit(link) if isinstance(link, str) else None
        except ValueError:
            parsed_link = None
        if parsed_link is None or parsed_link.scheme != "https" or not parsed_link.netloc:
            link = ""
        items.append(
            {
                "title": _clean(event.get("summary"), 200),
                "start": _clean(start_value, 80),
                "end": _clean(end_value, 80),
                "all_day": bool(start.get("date")),
                "location": _clean(event.get("location"), 200),
                "link": _clean(link, 500),
            }
        )
    return {"ok": True, "items": items, "error": ""}


def _due_date(value: Any) -> date | None:
    """Google keeps a task's date only and sends it as midnight UTC: converting it would move it."""
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _tasks(session: _Session, now: datetime) -> dict[str, Any]:
    deadline = time.monotonic() + REQUEST_TIMEOUT
    url = _query_url(
        ENDPOINTS["tasks"],
        [("showCompleted", "false"), ("maxResults", "20")],
    )
    data = session.get(url, deadline=deadline)
    today = _local_date(now)
    items = []
    task_list = data.get("items", [])
    if not isinstance(task_list, list):
        raise GoogleError("Google returned an unreadable tasks response.")
    for task in task_list:
        if not isinstance(task, dict):
            continue
        if task.get("status") == "completed":
            continue
        due = task.get("due", "")
        due_date = _due_date(due)
        items.append(
            {
                "title": _clean(task.get("title"), 200),
                "due": due_date.isoformat() if due_date else "",
                "overdue": due_date is not None and due_date < today,
            }
        )
        if len(items) >= 20:
            break
    return {"ok": True, "items": items, "error": ""}


def _decoded_header(value: Any, limit: int = 200) -> str:
    if not isinstance(value, str):
        return ""
    try:
        value = str(make_header(decode_header(value)))
    except (LookupError, UnicodeError, ValueError):
        pass
    return _clean(value, limit)


def _mail(session: _Session, _now_value: datetime) -> dict[str, Any]:
    deadline = time.monotonic() + REQUEST_TIMEOUT
    list_url = _query_url(
        ENDPOINTS["gmail"],
        [
            ("labelIds", "INBOX"),
            ("labelIds", "UNREAD"),
            ("maxResults", "8"),
            ("fields", "messages/id"),
        ],
    )
    listing = session.get(list_url, deadline=deadline)
    messages = listing.get("messages", [])
    if not isinstance(messages, list):
        raise GoogleError("Google returned an unreadable mail response.")
    items = []
    for entry in messages[:8]:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            continue
        message_url = ENDPOINTS["gmail_message"].format(
            message_id=urllib.parse.quote(entry["id"], safe="")
        )
        message_url = _query_url(
            message_url,
            [
                ("format", "metadata"),
                ("metadataHeaders", "From"),
                ("metadataHeaders", "Subject"),
                ("metadataHeaders", "Date"),
                ("fields", "payload/headers"),
            ],
        )
        message = session.get(message_url, deadline=deadline)
        payload = message.get("payload")
        headers = payload.get("headers", []) if isinstance(payload, dict) else []
        found: dict[str, str] = {}
        if isinstance(headers, list):
            for header in headers:
                if isinstance(header, dict) and isinstance(header.get("name"), str):
                    name = header["name"].lower()
                    if name in {"from", "subject", "date"} and name not in found:
                        found[name] = header.get("value", "")
        from_name, from_address = parseaddr(str(found.get("from", ""))[:1000])
        items.append(
            {
                "from_name": _decoded_header(from_name, 200),
                "from_address": _clean(from_address, 200),
                "subject": _decoded_header(found.get("subject", ""), 200),
                "date": _decoded_header(found.get("date", ""), 100),
            }
        )
    return {"ok": True, "items": items, "error": ""}


def brief(
    now: datetime | None = None,
    *,
    opener: urllib.request.OpenerDirector | None = None,
) -> dict[str, Any]:
    moment = _now(now)
    result: dict[str, Any] = {
        "ok": False,
        "at": _iso(moment),
        "calendar": {"ok": False, "items": [], "error": ""},
        "tasks": {"ok": False, "items": [], "error": ""},
        "mail": {"ok": False, "items": [], "error": ""},
    }
    try:
        session = _Session(opener=opener, clock=lambda: moment.timestamp())
    except (GoogleError, OSError) as exc:
        message = str(exc)
        for part in ("calendar", "tasks", "mail"):
            result[part]["error"] = message
        return result

    reads = {"calendar": _calendar, "tasks": _tasks, "mail": _mail}
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="faraday-google") as pool:
        futures = {
            pool.submit(reader, session, moment): name for name, reader in reads.items()
        }
        pending = set(futures)
        try:
            completed = as_completed(futures, timeout=REQUEST_TIMEOUT + 1)
            for future in completed:
                pending.discard(future)
                name = futures[future]
                try:
                    result[name] = future.result()
                except _HTTPFailure as exc:
                    result[name]["error"] = _pretty_http_error(exc)
                except GoogleError as exc:
                    result[name]["error"] = str(exc)
                except Exception:  # noqa: BLE001 - one broken part never hides the others
                    result[name]["error"] = "Google data could not be read."
        except TimeoutError:
            for future in pending:
                result[futures[future]]["error"] = "Google read took too long."
                future.cancel()
    result["ok"] = all(result[name]["ok"] for name in reads)
    return result


def account_brief(account: dict[str, Any], now: datetime) -> dict[str, Any]:
    try:
        session = _Session(clock=lambda: now.timestamp(), account=account)
    except (GoogleError, OSError):
        raise NotConnected("Google account is not connected.") from None
    result = {
        "ok": False,
        "calendar": {"ok": False, "items": [], "error": ""},
        "tasks": {"ok": False, "items": [], "error": ""},
        "mail": {"ok": False, "items": [], "error": ""},
    }
    readers = {
        name: reader
        for name, reader in {"calendar": _calendar, "tasks": _tasks, "mail": _mail}.items()
        if name in account.get("reads", ())
    }
    pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="faraday-google-account")
    futures = {pool.submit(reader, session, now): name for name, reader in readers.items()}
    completed = set()
    try:
        try:
            for future in as_completed(futures, timeout=20):
                completed.add(future)
                name = futures[future]
                try:
                    result[name] = future.result()
                except _HTTPFailure as exc:
                    result[name]["error"] = _pretty_http_error(exc)
                except GoogleError as exc:
                    result[name]["error"] = str(exc)
                except Exception:  # noqa: BLE001 - parts are isolated just as in brief()
                    result[name]["error"] = "Google data could not be read."
        except TimeoutError:
            pass
        for future, name in futures.items():
            if future in completed:
                continue
            future.cancel()
            result[name]["error"] = "Google read took too long."
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    result["ok"] = all(result[name]["ok"] for name in ("calendar", "tasks", "mail"))
    return result
