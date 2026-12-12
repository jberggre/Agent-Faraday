"""Claude (Claude Code) plan usage.

Uses the endpoint the official CLI itself reads for ``/usage`` and the OAuth
token Claude Code stores during sign-in:
    ~/.claude/.credentials.json  ->  claudeAiOauth.accessToken
"""

from __future__ import annotations

import os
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

USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CREDENTIALS = Path.home() / ".claude" / ".credentials.json"
ENV_VARS = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_OAUTH_TOKEN")

WINDOWS = (
    ("five_hour", "Session · 5h"),
    ("seven_day", "Week"),
    ("seven_day_opus", "Week · Opus"),
    ("seven_day_sonnet", "Week · Sonnet"),
)

SIGN_IN_HINT = (
    "Run `claude` once on this machine so it saves a sign-in, "
    "or put its token variable in Faraday's secrets file."
)


def _credential_path(config: dict) -> Path:
    return Path(os.path.expanduser(str(config.get("token_file") or CREDENTIALS)))


def _resolve(config: dict) -> tuple[str, str]:
    token = str(config.get("token") or "").strip()
    if token:
        return token, "token setting"
    for variable in ENV_VARS:
        value = os.environ.get(variable, "").strip()
        if value:
            return value, f"environment ({variable})"
    path = _credential_path(config)
    payload = load_json(path)
    oauth = payload.get("claudeAiOauth") if isinstance(payload, dict) else None
    token = find_string(oauth, ("accessToken", "access_token")) if isinstance(oauth, dict) else None
    if not token:
        token = find_string(payload, ("accessToken", "access_token"))
    if token:
        return token, display_path(path)
    raise NotConfigured("Claude is not signed in", SIGN_IN_HINT)


def _token(config: dict) -> str:
    return _resolve(config)[0]


def diagnose(config: dict) -> CredentialReport:
    path = display_path(_credential_path(config))
    try:
        _, source = _resolve(config)
    except ProviderError as exc:
        return CredentialReport.from_error(exc, path)
    return CredentialReport("ready", source, "OAuth access token found")


def parse(payload) -> ProviderUsage:
    if not isinstance(payload, dict):
        raise ProviderError("Unexpected Claude response", "Expected a JSON object.")
    windows: list[UsageWindow] = []
    for key, label in WINDOWS:
        block = payload.get(key)
        if not isinstance(block, dict):
            continue
        utilization = num(block.get("utilization"))
        if utilization is None:
            continue
        windows.append(
            UsageWindow(
                label=label,
                percent=clamp(utilization),
                resets_at=parse_iso(block.get("resets_at")),
            )
        )

    extra = payload.get("extra_usage")
    if isinstance(extra, dict) and extra.get("is_enabled") is not False:
        limit_cents = num(extra.get("monthly_limit"))
        used_cents = num(extra.get("used_credits"))
        if limit_cents and used_cents is not None:
            windows.append(
                UsageWindow(
                    label="Extra usage",
                    used=used_cents / 100.0,
                    limit=limit_cents / 100.0,
                    unit="$",
                )
            )

    if not windows:
        raise ProviderError(
            "Claude reported no quota",
            "The account may not have any active limits, or the token is for a different plan.",
        )
    return ProviderUsage(provider_id="", label="", windows=windows)


def fetch(config: dict) -> ProviderUsage:
    headers = {
        "Authorization": f"Bearer {_token(config)}",
        "anthropic-beta": "oauth-2025-04-20",
        "User-Agent": "claude-code/2.0.0",
    }
    try:
        payload = request_json(USAGE_URL, headers=headers)
    except NotConfigured:
        raise
    except ProviderError as exc:
        if exc.auth_failed:
            raise NotConfigured("Claude sign-in expired", SIGN_IN_HINT, status=exc.status) from None
        raise
    return parse(payload)
