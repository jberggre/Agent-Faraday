"""Freebuff session allowance.

Reads the token the Freebuff/Codebuff CLI stores at
``~/.config/manicode/credentials.json`` and asks the same session endpoint the
CLI's own quota rings use. The response carries ``subscription.usage`` for
subscribers and ``freeWindows`` for free accounts.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

from ..model import ProviderUsage, UsageWindow
from .base import (
    CredentialReport,
    NotConfigured,
    ProviderError,
    display_path,
    find_string,
    load_json,
    num,
    parse_iso,
    request_json,
)
from .keychain import read_keychain

USAGE_URL = "https://www.codebuff.com/api/v1/freebuff/session"
CREDENTIALS = Path.home() / ".config" / "manicode" / "credentials.json"
ENV_VARS = ("FREEBUFF_TOKEN", "CODEBUFF_TOKEN")

SIGN_IN_HINT = (
    "Open Freebuff or the Freebuff CLI once so it signs in, "
    "or put its token variable in Faraday's secrets file."
)


def _credential_path(config: dict) -> Path:
    return Path(os.path.expanduser(str(config.get("token_file") or CREDENTIALS)))


def _keychain_token(path: Path) -> str | None:
    return read_keychain(
        "freebuff-cli",
        str(path),
        attributes={"service": "freebuff-cli", "account": str(path)},
    )


def _resolve(config: dict) -> tuple[str, str]:
    token = str(config.get("token") or "").strip()
    if token:
        return token, "token setting"
    for variable in ENV_VARS:
        value = os.environ.get(variable, "").strip()
        if value:
            return value, f"environment ({variable})"
    path = _credential_path(config)
    file_error = None
    try:
        payload = load_json(path)
    except ProviderError as exc:
        payload = None
        file_error = exc
    token = find_string(payload, ("authToken", "accessToken", "access_token", "token", "apiKey"))
    if token:
        return token, display_path(path)
    token = _keychain_token(path)
    if token:
        return token, "OS keychain (freebuff-cli)"
    if file_error is not None:
        raise file_error
    raise NotConfigured("Freebuff is not signed in", SIGN_IN_HINT)


def _token(config: dict) -> str:
    return _resolve(config)[0]


def diagnose(config: dict) -> CredentialReport:
    path = display_path(_credential_path(config))
    try:
        _, source = _resolve(config)
    except ProviderError as exc:
        return CredentialReport.from_error(exc, path)
    return CredentialReport("ready", source, "CLI session token found")


def _plan(payload: dict, subscription) -> str:
    if isinstance(subscription, dict):
        for key in ("name", "planName", "plan", "tier"):
            value = subscription.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    for key in ("plan", "planName"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    tier = payload.get("accessTier")
    if isinstance(tier, str) and tier.strip():
        return tier.strip().title()
    return ""


def parse(payload) -> ProviderUsage:
    if not isinstance(payload, dict):
        raise ProviderError("Unexpected Freebuff response", "Expected a JSON object.")

    subscription = payload.get("subscription")
    usage = subscription.get("usage") if isinstance(subscription, dict) else None
    windows: list[UsageWindow] = []

    def add(label: str, used, limit, resets=None) -> None:
        used_value = num(used)
        limit_value = num(limit)
        if limit_value is None or limit_value <= 0:
            return
        windows.append(
            UsageWindow(
                label=label,
                used=max(0.0, used_value or 0.0),
                limit=limit_value,
                unit="sessions",
                resets_at=parse_iso(resets),
            )
        )

    if isinstance(usage, dict):
        add("Today", usage.get("dayUsed"), usage.get("dayLimit"), usage.get("dayResetAt"))
        add("5-day", usage.get("fiveDayUsed"), usage.get("fiveDayLimit"))
        add("Plan period", usage.get("monthUsed"), usage.get("monthLimit"), usage.get("periodEndsAt"))
        add(
            "Premium today",
            usage.get("dayPremiumUsed"),
            usage.get("dayPremiumLimit"),
            usage.get("dayResetAt"),
        )

    free = payload.get("freeWindows")
    if not windows and isinstance(free, dict):
        add("Today", free.get("dayUsed"), free.get("dayLimit"), free.get("dayResetAt"))
        add("This week", free.get("weekUsed"), free.get("weekLimit"))
        add("This month", free.get("monthUsed"), free.get("monthLimit"))

    if not windows:
        raise ProviderError(
            "Freebuff reported no quota",
            "Open Freebuff once so the account reports an allowance, then refresh.",
        )
    return ProviderUsage(provider_id="", label="", plan=_plan(payload, subscription), windows=windows)


def fetch(config: dict) -> ProviderUsage:
    headers = {
        "Authorization": f"Bearer {_token(config)}",
        "Accept": "application/json",
        "x-freebuff-instance-id": str(uuid.uuid4()),
    }
    try:
        payload = request_json(USAGE_URL, headers=headers)
    except NotConfigured:
        raise
    except ProviderError as exc:
        if exc.auth_failed:
            raise NotConfigured("Freebuff sign-in rejected", SIGN_IN_HINT, status=exc.status) from None
        raise
    return parse(payload)
