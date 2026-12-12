"""Google Antigravity model quotas.

Antigravity stores its Google session beside the CLI's config; the quota itself
comes from the Cloud Code endpoint the product calls. Buckets report a
``remainingFraction`` per model group and window, which is inverted to "used".

The saved session lasts about an hour. When its JSON also carries the OAuth
client credentials, CodeMode renews it directly. The keychain copy usually does
not, so the official ``agy`` CLI is asked to renew it instead: ``agy models`` is
a cheap, read-only call that makes agy refresh its own keychain entry. That
fallback runs only after a token has expired or been rejected, never through a
shell, with a timeout and discarded output, and at most once every five minutes.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from ..model import ProviderUsage, UsageWindow
from .base import (
    CredentialReport,
    NotConfigured,
    ProviderError,
    clamp,
    display_path,
    find_string,
    load_json,
    num,
    parse_iso,
    request_json,
)
from .keychain import read_keychain

QUOTA_URL = "https://cloudcode-pa.googleapis.com/v1internal:retrieveUserQuotaSummary"
TOKEN_URL = "https://oauth2.googleapis.com/token"
TOKEN_FILE = Path.home() / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
ENV_VARS = ("ANTIGRAVITY_ACCESS_TOKEN",)

KEYCHAIN_SOURCE = "OS keychain (gemini/antigravity)"
AGY_COMMAND = "agy"
AGY_COOLDOWN_SECONDS = 300.0
AGY_TIMEOUT_SECONDS = 25

_last_agy_attempt: float | None = None

SIGN_IN_HINT = (
    "Open Antigravity (or run `agy models`) once so it signs in, "
    "or put its token variable in Faraday's secrets file."
)

BUCKET_LABELS = {
    "gemini-5h": "Gemini · 5h",
    "gemini-weekly": "Gemini · week",
    "3p-5h": "Claude/GPT · 5h",
    "3p-weekly": "Claude/GPT · week",
}


def _credential_path(config: dict) -> Path:
    return Path(os.path.expanduser(str(config.get("token_file") or TOKEN_FILE)))


def _session_from_payload(payload) -> dict | None:
    if isinstance(payload, str) and payload.strip():
        return {"access_token": payload.strip()}
    if isinstance(payload, dict):
        access = find_string(payload, ("access_token", "accessToken", "token"))
        session = {
            "access_token": access or "",
            "refresh_token": find_string(payload, ("refresh_token", "refreshToken")),
            "client_id": find_string(payload, ("client_id", "clientId")),
            "client_secret": find_string(payload, ("client_secret", "clientSecret")),
            "expiry": find_string(payload, ("expiry", "expires_at", "expiresAt")),
        }
        if session["access_token"] or (session["refresh_token"] and session["client_id"]):
            return session
    return None


def _session_with_source(config: dict) -> tuple[dict, str]:
    token = str(config.get("token") or "").strip()
    if token:
        return {"access_token": token}, "token setting"
    for variable in ENV_VARS:
        token = os.environ.get(variable, "").strip()
        if token:
            return {"access_token": token}, f"environment ({variable})"
    path = _credential_path(config)
    file_error = None
    try:
        payload = load_json(path)
    except ProviderError as exc:
        payload = None
        file_error = exc
    session = _session_from_payload(payload)
    if session is not None:
        return session, display_path(path)

    secret = read_keychain(
        "gemini",
        "antigravity",
        attributes={"service": "gemini", "username": "antigravity"},
    )
    if secret:
        try:
            stored = json.loads(secret)
        except (TypeError, ValueError):
            stored = secret
        session = _session_from_payload(stored)
        if session is not None:
            return session, KEYCHAIN_SOURCE

    if file_error is not None:
        raise file_error
    raise NotConfigured("Antigravity is not signed in", SIGN_IN_HINT)


def _session(config: dict) -> dict:
    return _session_with_source(config)[0]


def _expiry(session: dict) -> datetime | None:
    return parse_iso(session.get("expiry"))


def _expired(session: dict, *, within: float = 60.0) -> bool:
    """True when the saved access token is gone or about to expire."""
    if not session.get("access_token"):
        return True
    expiry = _expiry(session)
    if expiry is None:
        return False
    return (expiry - datetime.now(timezone.utc)).total_seconds() <= within


def diagnose(config: dict) -> CredentialReport:
    path = display_path(_credential_path(config))
    try:
        session, source = _session_with_source(config)
    except ProviderError as exc:
        return CredentialReport.from_error(exc, path)
    if session.get("access_token"):
        detail = "OAuth access token found"
        expiry = _expiry(session)
        if expiry is not None:
            detail += f"; expires {expiry.astimezone():%Y-%m-%d %H:%M}"
        if session.get("refresh_token"):
            if session.get("client_id"):
                detail += "; refresh token available"
            elif source == KEYCHAIN_SOURCE:
                detail += "; agy renews it when it expires"
        return CredentialReport("ready", source, detail)
    return CredentialReport(
        "ready",
        source,
        "OAuth refresh token found; a fresh access token will be requested",
    )


def _refresh(session: dict) -> str | None:
    if not session.get("refresh_token") or not session.get("client_id"):
        return None
    form = {
        "grant_type": "refresh_token",
        "refresh_token": session["refresh_token"],
        "client_id": session["client_id"],
    }
    if session.get("client_secret"):
        form["client_secret"] = session["client_secret"]
    request = urllib.request.Request(
        TOKEN_URL,
        data=urllib.parse.urlencode(form).encode("utf-8"),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            payload = json.loads(response.read().decode("utf-8", "replace"))
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, ValueError):
        return None
    token = payload.get("access_token") if isinstance(payload, dict) else None
    return token.strip() if isinstance(token, str) and token.strip() else None


def _agy_command(config: dict) -> list[str]:
    """The command that starts agy; empty when the fallback is turned off."""
    if config.get("agy_refresh") is False:
        return []
    raw = config.get("agy_command")
    text = AGY_COMMAND if raw in (None, "") else str(raw).strip()
    if not text:
        return []
    try:
        parts = shlex.split(text)
    except ValueError:
        return []
    return parts if parts and parts[0] else []


def _refresh_via_agy(config: dict) -> dict | None:
    """Let agy renew its own keychain session, then read it again.

    Only a fixed argument list is run, never a shell, and the output is
    discarded so a token can never reach a log. A cooldown keeps a signed-out
    account from launching agy on every ping.
    """
    global _last_agy_attempt
    command = _agy_command(config)
    if not command:
        return None
    now = time.monotonic()
    if _last_agy_attempt is not None and now - _last_agy_attempt < AGY_COOLDOWN_SECONDS:
        return None
    _last_agy_attempt = now
    environment = dict(os.environ)
    environment.setdefault("TERM", "dumb")
    try:
        subprocess.run(
            [*command, "models"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=AGY_TIMEOUT_SECONDS,
            env=environment,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    secret = read_keychain(
        "gemini",
        "antigravity",
        attributes={"service": "gemini", "username": "antigravity"},
    )
    if not secret:
        return None
    try:
        stored = json.loads(secret)
    except (TypeError, ValueError):
        stored = secret
    session = _session_from_payload(stored)
    if session is None or _expired(session, within=0):
        return None
    return session


def _renew(session: dict, config: dict, *, allow_agy: bool) -> dict | None:
    if session.get("refresh_token") and session.get("client_id"):
        token = _refresh(session)
        if token:
            return {**session, "access_token": token, "expiry": ""}
    if allow_agy:
        return _refresh_via_agy(config)
    return None


def _quota(access_token: str):
    return request_json(
        QUOTA_URL,
        method="POST",
        body={},
        headers={
            "Authorization": f"Bearer {access_token}",
            "User-Agent": "antigravity",
        },
    )


def _label(bucket: dict) -> str:
    bucket_id = str(bucket.get("bucketId") or "").strip()
    if bucket_id in BUCKET_LABELS:
        return BUCKET_LABELS[bucket_id]
    name = str(bucket.get("displayName") or "").strip()
    for suffix in (" Limit Remaining", " Remaining", " Limit"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
    return name or bucket_id or "Quota"


def parse(payload) -> ProviderUsage:
    if not isinstance(payload, dict):
        raise ProviderError("Unexpected Antigravity response", "Expected a JSON object.")
    body = payload.get("response") if isinstance(payload.get("response"), dict) else payload
    groups = body.get("groups")
    if not isinstance(groups, list):
        raise ProviderError("Antigravity returned no quota", "The response had no model groups.")

    windows: list[UsageWindow] = []
    seen: set[str] = set()
    for group in groups:
        if not isinstance(group, dict):
            continue
        buckets = group.get("buckets")
        if not isinstance(buckets, list):
            continue
        for bucket in buckets:
            if not isinstance(bucket, dict):
                continue
            remaining = num(bucket.get("remainingFraction"))
            if remaining is None or not 0.0 <= remaining <= 1.0:
                continue
            label = _label(bucket)
            if label in seen:
                continue
            seen.add(label)
            windows.append(
                UsageWindow(
                    label=label,
                    percent=clamp((1.0 - remaining) * 100.0),
                    resets_at=parse_iso(bucket.get("resetTime")),
                )
            )

    if not windows:
        raise ProviderError(
            "Antigravity returned no quota",
            "The response contained no buckets with a remaining fraction.",
        )
    plan = ""
    for source in (body, payload):
        value = source.get("plan")
        if isinstance(value, str) and value.strip():
            plan = value.strip()
            break
    return ProviderUsage(provider_id="", label="", plan=plan, windows=windows)


def fetch(config: dict) -> ProviderUsage:
    session, source = _session_with_source(config)
    allow_agy = source == KEYCHAIN_SOURCE
    if _expired(session):
        renewed = _renew(session, config, allow_agy=allow_agy)
        if renewed is not None:
            session = renewed
        elif not session.get("access_token"):
            raise NotConfigured("Antigravity sign-in expired", SIGN_IN_HINT)

    try:
        payload = _quota(session["access_token"])
    except ProviderError as exc:
        if not exc.auth_failed:
            raise
        renewed = _renew(session, config, allow_agy=allow_agy)
        if renewed is None:
            raise NotConfigured("Antigravity sign-in expired", SIGN_IN_HINT, status=exc.status) from None
        try:
            payload = _quota(renewed["access_token"])
        except ProviderError as retry_exc:
            if retry_exc.auth_failed:
                raise NotConfigured(
                    "Antigravity sign-in expired",
                    SIGN_IN_HINT,
                    status=retry_exc.status,
                ) from None
            raise
    return parse(payload)
