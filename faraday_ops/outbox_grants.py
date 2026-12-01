"""Separate, owner-approved mail permissions for connected accounts."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Any

from . import paths
from .accounts import google, microsoft, store

GOOGLE_SCOPES = {
    "read_one": "https://www.googleapis.com/auth/gmail.readonly",
    "save_draft": "https://www.googleapis.com/auth/gmail.compose",
    "send": "https://www.googleapis.com/auth/gmail.compose",
}
MICROSOFT_SCOPES = {
    "read_one": "https://graph.microsoft.com/Mail.Read",
    "save_draft": "https://graph.microsoft.com/Mail.ReadWrite",
    "send": "https://graph.microsoft.com/Mail.Send",
}
PERMISSIONS = ("read_one", "save_draft", "send")
_ACCOUNT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")


# Microsoft puts everything an app was ever granted into every token it hands out. So the mail
# permissions use an app registration of their own: sharing the read-only account's would give
# that account the right to send, and would make its own checks fail.
_MICROSOFT_MAIL = {"mail.read", "mail.readwrite", "mail.send"}
_MICROSOFT_EXTRA = {"offline_access", "openid", "profile", "email"}


def _microsoft_scopes_ok(granted: Any, scope: str) -> bool:
    scopes = granted.split() if isinstance(granted, str) else []
    normalized = {item.rsplit("/", 1)[-1].casefold() for item in scopes}
    wanted = scope.rsplit("/", 1)[-1].casefold()
    return wanted in normalized and not normalized - _MICROSOFT_MAIL - _MICROSOFT_EXTRA


class GrantError(ValueError):
    """A safe account permission or authorization error."""


def _validate(account_id: str, permission: str) -> dict[str, Any]:
    if not isinstance(account_id, str) or not _ACCOUNT_ID.fullmatch(account_id):
        raise GrantError("Account ID is invalid.")
    if permission not in PERMISSIONS:
        raise GrantError("Mail permission is invalid.")
    try:
        account = store.get_account(account_id)
    except store.AccountError:
        raise GrantError("Account was not found.") from None
    if account["provider"] not in {"google", "microsoft"}:
        raise GrantError("This account does not support provider mail permissions.")
    return account


def grant_path(account_id: str, permission: str) -> Path:
    if not isinstance(account_id, str) or not _ACCOUNT_ID.fullmatch(account_id):
        raise GrantError("Account ID is invalid.")
    if permission not in PERMISSIONS:
        raise GrantError("Mail permission is invalid.")
    root = paths.home()
    if root.is_symlink():
        raise GrantError("Mail permission storage is not a regular directory.")
    base = root / "outbox"
    grants = base / "grants"
    account_folder = grants / account_id
    if base.is_symlink() or grants.is_symlink() or account_folder.is_symlink():
        raise GrantError("Mail permission storage is not a regular directory.")
    return account_folder / f"{permission}.json"


def _read(path: Path) -> dict[str, Any]:
    if path.is_symlink():
        raise GrantError("Mail permission data could not be read.")
    try:
        metadata = path.stat()
        if not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) != 0o600:
            raise GrantError("Mail permission data is not private.")
        value = json.loads(path.read_text(encoding="utf-8"))
    except GrantError:
        raise
    except (OSError, UnicodeError, ValueError):
        raise GrantError("Mail permission data could not be read.") from None
    if not isinstance(value, dict):
        raise GrantError("Mail permission data could not be read.")
    return value


def _write(path: Path, value: dict[str, Any]) -> None:
    if path.is_symlink() or any(
        folder.is_symlink()
        for folder in (path.parent, path.parent.parent, path.parent.parent.parent)
    ):
        raise GrantError("Mail permission data could not be saved.")
    try:
        for folder in (
            path.parent.parent.parent,
            path.parent.parent,
            path.parent,
        ):
            folder.mkdir(mode=0o700, exist_ok=True)
            folder.chmod(0o700)
        descriptor, temporary = tempfile.mkstemp(prefix=".grant-", dir=path.parent)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(value, handle, separators=(",", ":"), ensure_ascii=True)
                handle.flush()
                os.fsync(handle.fileno())
            if path.is_symlink():
                raise OSError("permission data path changed")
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
        raise GrantError("Mail permission data could not be saved.") from None


def _scope(account: dict[str, Any], permission: str) -> str:
    return (GOOGLE_SCOPES if account["provider"] == "google" else MICROSOFT_SCOPES)[permission]


def _token_from(value: dict[str, Any], provider: str) -> dict[str, Any]:
    if provider == "google":
        token = value.get("token")
        return token if isinstance(token, dict) else {}
    return value


def _scope_is_granted(value: dict[str, Any], provider: str, scope: str) -> bool:
    token = _token_from(value, provider)
    granted = token.get("scope", "")
    scopes = granted.split() if isinstance(granted, str) else []
    if provider == "microsoft":
        wanted = scope.rsplit("/", 1)[-1].casefold()
        return any(item.rsplit("/", 1)[-1].casefold() == wanted for item in scopes)
    return scope in scopes


def _validate_token(account: dict[str, Any], permission: str, value: Any) -> dict[str, Any]:
    scope = _scope(account, permission)
    if not isinstance(value, dict):
        raise GrantError("Sign-in did not return a valid mail permission.")
    token = _token_from(value, account["provider"])
    access = token.get("access_token")
    if not isinstance(access, str) or not access or not _scope_is_granted(value, account["provider"], scope):
        raise GrantError("Sign-in did not grant the requested mail permission.")
    if not isinstance(token.get("expires_at"), (int, float)):
        raise GrantError("Sign-in did not return a valid token expiry.")
    refresh_token = token.get("refresh_token")
    if not isinstance(refresh_token, str) or not refresh_token:
        raise GrantError("Sign-in did not return offline access.")
    granted = token.get("scope", "")
    scopes = granted.split() if isinstance(granted, str) else []
    if account["provider"] == "google":
        if set(scopes) != {scope}:
            raise GrantError("Sign-in included an unrequested mail permission.")
    else:
        if not _microsoft_scopes_ok(granted, scope):
            raise GrantError("Sign-in included an unrequested permission.")
    if account["provider"] == "google":
        client = value.get("client")
        if not isinstance(client, dict) or not all(
            isinstance(client.get(name), str) and client[name]
            for name in ("client_id", "client_secret")
        ):
            raise GrantError("Google account credentials are incomplete.")
    else:
        client_id = value.get("client_id")
        if not isinstance(client_id, str) or not client_id:
            raise GrantError("Microsoft account credentials are incomplete.")
    return value


def permissions(account_id: str) -> dict[str, bool]:
    account = _validate(account_id, "send")
    result: dict[str, bool] = {}
    for permission in PERMISSIONS:
        path = grant_path(account_id, permission)
        if path.is_symlink():
            raise GrantError("Mail permission data could not be read.")
        if not path.exists():
            result[permission] = False
            continue
        value = _read(path)
        result[permission] = _scope_is_granted(
            _validate_token(account, permission, value), account["provider"], _scope(account, permission)
        )
    return result


def get_grant(account_id: str, permission: str) -> dict[str, Any] | None:
    account = _validate(account_id, permission)
    path = grant_path(account_id, permission)
    if path.is_symlink():
        raise GrantError("Mail permission data could not be read.")
    if not path.exists():
        return None
    return _validate_token(account, permission, _read(path))


def enable(
    account_id: str,
    permission: str,
    *,
    opener: Any = None,
    timeout_s: float = 180.0,
    from_address: str = "",
    client_id: str = "",
) -> None:
    from .outbox import _address

    account = _validate(account_id, permission)
    address = _address(from_address) if from_address else sender(account_id)
    if permission != "read_one" and not address:
        raise GrantError("Say which address this account sends from: --from.")
    value = _authorize(account, permission, opener=opener, timeout_s=timeout_s, client_id=client_id)
    if address:
        _write(grant_path(account_id, "send").with_name("sender.json"), {"from_address": address})
    _write(grant_path(account_id, permission), _validate_token(account, permission, value))


def sender(account_id: str) -> str:
    """The address the owner said this account sends from, or nothing."""
    path = grant_path(account_id, "send").with_name("sender.json")
    if not path.exists():
        return ""
    return str(_read(path).get("from_address") or "")


def senders() -> dict[str, str]:
    """Accounts mail can be written for: those with a draft or send permission and an address."""
    found = {}
    for account in store.list_accounts():
        if account["provider"] not in {"google", "microsoft"}:
            continue
        address = sender(account["id"])
        if address and any(get_grant(account["id"], p) for p in ("save_draft", "send")):
            found[account["id"]] = address
    return found


def disable(account_id: str, permission: str) -> None:
    _validate(account_id, permission)
    path = grant_path(account_id, permission)
    if path.is_symlink():
        raise GrantError("Mail permission data could not be removed.")
    try:
        path.unlink(missing_ok=True)
    except OSError:
        raise GrantError("Mail permission data could not be removed.") from None


def _authorize(
    account: dict[str, Any],
    permission: str,
    *,
    opener: Any = None,
    timeout_s: float = 180.0,
    client_id: str = "",
) -> dict[str, Any]:
    if account["provider"] == "google":
        return _authorize_google(account, permission, opener=opener, timeout_s=timeout_s)
    return _authorize_microsoft(
        account, permission, opener=opener, timeout_s=timeout_s, client_id=client_id
    )


def _authorize_google(
    account: dict[str, Any],
    permission: str,
    *,
    opener: Any,
    timeout_s: float,
) -> dict[str, Any]:
    secret = store.get_secret(account["id"])
    client = secret.get("client")
    if not isinstance(client, dict):
        raise GrantError("Google account credentials are incomplete.")
    listener = google._Loopback(timeout_s)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(32)
    scope = GOOGLE_SCOPES[permission]
    query = urllib.parse.urlencode({
        "client_id": client["client_id"],
        "redirect_uri": listener.redirect_uri,
        "response_type": "code",
        "scope": scope,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "consent",
    })
    url = f"{google.ENDPOINTS['auth']}?{query}"
    waiter = threading.Thread(target=listener.wait, daemon=True)
    browser_failed = threading.Event()

    def open_sign_in() -> None:
        try:
            if (opener or webbrowser.open)(url) is False:
                browser_failed.set()
        except Exception:  # noqa: BLE001 - browser exception text can include the sign-in URL
            browser_failed.set()

    browser = threading.Thread(target=open_sign_in, daemon=True)
    try:
        waiter.start()
        browser.start()
        deadline = time.monotonic() + timeout_s
        while waiter.is_alive() and listener.result is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or browser_failed.is_set():
                raise GrantError("Google sign-in did not complete.")
            waiter.join(min(remaining, 0.1))
        callback = listener.result
        if waiter.is_alive() or callback is None or listener.path != listener.expected_path:
            raise GrantError("Google sign-in did not complete.")
        if callback.get("error") or not hmac.compare_digest(callback.get("state", [""])[0], state):
            raise GrantError("Google authorization was not accepted.")
        code = callback.get("code", [""])[0]
        if not code:
            raise GrantError("Google authorization was not accepted.")
        payload = google._request_json(
            "POST",
            google.ENDPOINTS["token"],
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
        token_scope = payload.get("scope", scope)
        access = payload.get("access_token")
        if (
            not isinstance(token_scope, str)
            or set(token_scope.split()) != {scope}
            or not isinstance(access, str)
            or not access
        ):
            raise GrantError("Google did not grant only the requested mail permission.")
        return {
            "client": {"client_id": client["client_id"], "client_secret": client["client_secret"]},
            "token": {
                "access_token": access,
                "refresh_token": payload.get("refresh_token", ""),
                "expires_at": time.time() + max(0, int(payload.get("expires_in", 3600))),
                "scope": scope,
            },
        }
    except GrantError:
        raise
    except Exception:  # noqa: BLE001 - provider exceptions may contain credentials
        raise GrantError("Google sign-in failed.") from None
    finally:
        listener.close()
        if waiter.ident is not None:
            waiter.join(timeout=1)
        if browser.ident is not None:
            browser.join(timeout=1)


def _authorize_microsoft(
    account: dict[str, Any],
    permission: str,
    *,
    opener: Any,
    timeout_s: float,
    client_id: str = "",
) -> dict[str, Any]:
    source = store.get_secret(account["id"])
    if not isinstance(client_id, str) or not client_id.strip():
        raise GrantError("Microsoft mail permissions need an app registration of their own: --client-id.")
    if client_id == source.get("client_id"):
        raise GrantError("Use a different app registration from the read-only account's, or it could send too.")
    callback = microsoft._Callback(timeout_s)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    scope = MICROSOFT_SCOPES[permission]
    auth_query = urllib.parse.urlencode({
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": callback.redirect_uri,
        "response_mode": "query",
        "scope": f"offline_access {scope}",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    url = f"{microsoft.AUTHORITY}/authorize?{auth_query}"
    waiter = threading.Thread(target=callback.wait, daemon=True)
    browser_failed = threading.Event()

    def open_sign_in() -> None:
        try:
            if (opener or webbrowser.open)(url) is False:
                browser_failed.set()
        except Exception:  # noqa: BLE001 - browser exception text can include the sign-in URL
            browser_failed.set()

    browser = threading.Thread(target=open_sign_in, daemon=True)
    try:
        waiter.start()
        browser.start()
        deadline = time.monotonic() + timeout_s
        while waiter.is_alive() and not callback.query:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or browser_failed.is_set():
                raise GrantError("Microsoft sign-in did not complete.")
            waiter.join(min(remaining, 0.1))
        if waiter.is_alive() or callback.path != "/":
            raise GrantError("Microsoft sign-in did not complete.")
        code = callback.query.get("code", [""])[0]
        if callback.query.get("error") or not code or not hmac.compare_digest(
            callback.query.get("state", [""])[0], state
        ):
            raise GrantError("Microsoft authorization was not accepted.")
        token = microsoft._token_request({
            "client_id": client_id,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": callback.redirect_uri,
            "code_verifier": verifier,
            "scope": f"offline_access {scope}",
        })
        granted = token.get("scope", scope)
        if not _microsoft_scopes_ok(granted, scope):
            raise GrantError("Microsoft did not grant the requested mail permission, or granted more.")
        return {
            "client_id": client_id,
            "access_token": token["access_token"],
            "refresh_token": token.get("refresh_token", ""),
            "expires_at": time.time() + max(0, int(token.get("expires_in", 3600))),
            "scope": scope,
        }
    except GrantError:
        raise
    except Exception:  # noqa: BLE001 - provider exceptions may contain credentials
        raise GrantError("Microsoft sign-in failed.") from None
    finally:
        callback.close()
        if waiter.ident is not None:
            waiter.join(timeout=1)
        if browser.ident is not None:
            browser.join(timeout=1)


def refresh(account_id: str, permission: str) -> dict[str, Any]:
    account = _validate(account_id, permission)
    value = get_grant(account_id, permission)
    if value is None:
        raise GrantError("Mail permission is not enabled.")
    provider = account["provider"]
    token = _token_from(value, provider)
    if float(token.get("expires_at", 0)) - time.time() >= 60:
        return value
    refresh_token = token.get("refresh_token")
    if not isinstance(refresh_token, str) or not refresh_token:
        raise GrantError("Mail permission needs a new sign-in.")
    scope = _scope(account, permission)
    try:
        if provider == "google":
            client = value["client"]
            payload = google._request_json(
                "POST",
                google.ENDPOINTS["token"],
                fields={
                    "client_id": client["client_id"],
                    "client_secret": client["client_secret"],
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            returned_scope = payload.get("scope", scope)
            if not isinstance(returned_scope, str) or set(returned_scope.split()) != {scope}:
                raise GrantError("Google refreshed an unrequested mail permission.")
            updated = dict(value)
            updated_token = dict(token)
            updated_token.update({
                "access_token": payload["access_token"],
                "expires_at": time.time() + max(0, int(payload.get("expires_in", 3600))),
                "scope": scope,
            })
            if isinstance(payload.get("refresh_token"), str):
                updated_token["refresh_token"] = payload["refresh_token"]
            updated["token"] = updated_token
        else:
            payload = microsoft._token_request({
                "client_id": value["client_id"],
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "scope": f"offline_access {scope}",
            })
            returned_scope = payload.get("scope", scope)
            if not _microsoft_scopes_ok(returned_scope, scope):
                raise GrantError("Microsoft refreshed an unrequested permission.")
            updated = {
                **value,
                "access_token": payload["access_token"],
                "expires_at": time.time() + max(0, int(payload.get("expires_in", 3600))),
                "scope": scope,
                "refresh_token": payload.get("refresh_token", refresh_token),
            }
    except Exception:  # noqa: BLE001 - provider exceptions may contain credentials
        raise GrantError("Mail permission could not be refreshed.") from None
    validated = _validate_token(account, permission, updated)
    _write(grant_path(account_id, permission), validated)
    return validated
