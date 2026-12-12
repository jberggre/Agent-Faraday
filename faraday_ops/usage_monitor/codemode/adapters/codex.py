"""OpenAI Codex CLI subscription rate limits.

Reads the ChatGPT OAuth session the Codex CLI stores at ``~/.codex/auth.json``
and calls the same usage endpoint Codex's ``/status`` screen uses. The API
labels windows by duration, not by slot, so 5-hour/weekly labels are derived
from ``limit_window_seconds``.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
from pathlib import Path

from ..model import ProviderUsage, UsageWindow
from .base import (
    CredentialReport,
    NotConfigured,
    ProviderError,
    clamp,
    display_path,
    load_json,
    num,
    parse_iso,
    request_json,
)

USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
AUTH_FILE = Path.home() / ".codex" / "auth.json"
ENV_VARS = ("CODEX_ACCESS_TOKEN", "CHATGPT_ACCESS_TOKEN")
ACCOUNT_ENV_VAR = "CODEX_ACCOUNT_ID"

SIGN_IN_HINT = (
    "Run `codex login` once on this machine so it saves a ChatGPT session, "
    "or put its token variables in Faraday's secrets file."
)


def _jwt_claims(token: str) -> dict:
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        payload = json.loads(base64.urlsafe_b64decode(part.encode("ascii")))
    except (IndexError, ValueError, TypeError, UnicodeError, binascii.Error):
        return {}
    return payload if isinstance(payload, dict) else {}


def _auth_path(config: dict) -> Path:
    return Path(os.path.expanduser(str(config.get("token_file") or AUTH_FILE)))


def _credentials_with_source(config: dict) -> tuple[str, str, str]:
    token = str(config.get("token") or "").strip()
    account = str(config.get("account_id") or "").strip()
    source = "token setting" if token else ""
    if not token:
        for variable in ENV_VARS:
            value = os.environ.get(variable, "").strip()
            if value:
                token = value
                source = f"environment ({variable})"
                break
    if not account:
        account = os.environ.get(ACCOUNT_ENV_VAR, "").strip()

    path = _auth_path(config)
    payload = {}
    if not token or not account:
        try:
            payload = load_json(path) or {}
        except ProviderError:
            # A supplied token is usable without a readable CLI auth file; the
            # file is only consulted to fill in a missing account id.
            if not token:
                raise
    if isinstance(payload, dict):
        tokens = payload.get("tokens") if isinstance(payload.get("tokens"), dict) else {}
        if not token:
            token = str(tokens.get("access_token") or payload.get("access_token") or "").strip()
        if token and not source:
            source = display_path(path)
        if not account:
            account = str(
                tokens.get("account_id")
                or payload.get("account_id")
                or ""
            ).strip()
        if not account:
            id_token = str(tokens.get("id_token") or payload.get("id_token") or "")
            auth = _jwt_claims(id_token).get("https://api.openai.com/auth")
            if isinstance(auth, dict):
                account = str(auth.get("chatgpt_account_id") or "").strip()

    if not token:
        raise NotConfigured("Codex is not signed in", SIGN_IN_HINT)
    return token, account, source or display_path(_auth_path(config))


def _credentials(config: dict) -> tuple[str, str]:
    token, account, _ = _credentials_with_source(config)
    return token, account


def diagnose(config: dict) -> CredentialReport:
    path = display_path(_auth_path(config))
    try:
        _, account, source = _credentials_with_source(config)
    except ProviderError as exc:
        return CredentialReport.from_error(exc, path)
    detail = "ChatGPT OAuth access token found"
    if not account:
        detail += "; account id missing, so the usage request may be rejected"
    return CredentialReport("ready", source, detail)


def _duration_label(seconds) -> str:
    value = num(seconds)
    if value is None or value <= 0:
        return ""
    if 4 * 3600 <= value < 6 * 3600:
        return "5-hour"
    if 6 * 86400 <= value < 8 * 86400:
        return "Weekly"
    if 28 * 86400 <= value < 32 * 86400:
        return "Monthly"
    if value % 86400 == 0:
        return f"{int(value // 86400)}-day"
    if value % 3600 == 0:
        return f"{int(value // 3600)}-hour"
    return f"{int(value // 60)}-minute"


def _label(title: str, seconds) -> str:
    duration = _duration_label(seconds)
    title = title.strip()
    if not title:
        return duration or "Usage"
    if not duration or duration.lower() in title.lower():
        return title
    return f"{title} · {duration}"


def parse(payload) -> ProviderUsage:
    if not isinstance(payload, dict):
        raise ProviderError("Unexpected Codex response", "Expected a JSON object.")

    plan = str(payload.get("plan_type") or "").strip().title()
    windows: list[UsageWindow] = []
    seen: set[str] = set()

    def add_block(block, title: str = "") -> None:
        if not isinstance(block, dict):
            return
        for key in ("primary_window", "secondary_window"):
            raw = block.get(key)
            if not isinstance(raw, dict):
                continue
            percent = num(raw.get("used_percent"))
            if percent is None:
                continue
            label = _label(title, raw.get("limit_window_seconds"))
            if label in seen:
                continue
            seen.add(label)
            windows.append(
                UsageWindow(
                    label=label,
                    percent=clamp(percent),
                    resets_at=parse_iso(raw.get("reset_at")),
                )
            )

    add_block(payload.get("rate_limit"))
    add_block(payload.get("code_review_rate_limit"), "Code review")
    additional = payload.get("additional_rate_limits")
    if isinstance(additional, list):
        for entry in additional:
            if not isinstance(entry, dict):
                continue
            title = str(entry.get("title") or entry.get("id") or "Extra limit").strip()
            add_block(entry, title)

    if not windows:
        raise ProviderError(
            "Codex reported no rate limit",
            "Run `codex login` and check that the account has a ChatGPT plan, then ping again.",
        )
    return ProviderUsage(provider_id="", label="", plan=plan, windows=windows)


def fetch(config: dict) -> ProviderUsage:
    token, account = _credentials(config)
    headers = {
        "Authorization": f"Bearer {token}",
        "originator": "Codex Desktop",
        "OpenAI-Beta": "codex-1",
        "User-Agent": "codex_cli_rs/0.56.0",
    }
    if account:
        headers["ChatGPT-Account-Id"] = account
    try:
        payload = request_json(USAGE_URL, headers=headers)
    except NotConfigured:
        raise
    except ProviderError as exc:
        if exc.auth_failed:
            raise NotConfigured("Codex sign-in expired", SIGN_IN_HINT, status=exc.status) from None
        raise
    return parse(payload)
