"""Cursor plan usage.

Cursor keeps its session JWT in the editor's SQLite state database; the
dashboard uses that bearer token against its Connect RPC endpoint. The token is
read-only here. Older builds are handled by the legacy request-count endpoint
when the current-period RPC is unavailable.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

from ..model import ProviderUsage, UsageWindow
from .base import (
    CredentialReport,
    NotConfigured,
    ProviderError,
    clamp,
    display_path,
    find_string,
    num,
    parse_iso,
    request_json,
)

USAGE_URL = "https://api2.cursor.sh/aiserver.v1.DashboardService/GetCurrentPeriodUsage"
LEGACY_URL = "https://api2.cursor.sh/auth/usage"
ENV_VARS = ("CURSOR_SESSION_TOKEN", "CURSOR_ACCESS_TOKEN")

SIGN_IN_HINT = (
    "Open Cursor (or run `agent login`) once so it saves a session, "
    'or set CURSOR_SESSION_TOKEN / add "token" to this provider.'
)

STATE_KEYS = (
    "cursorAuth/accessToken",
    "cursorAuth/stripeMembershipType",
)


def _default_state_path() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA", "").strip()
        root = Path(base) if base else Path.home() / "AppData" / "Roaming"
        return root / "Cursor" / "User" / "globalStorage" / "state.vscdb"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Cursor" / "User" / "globalStorage" / "state.vscdb"
    base = os.environ.get("XDG_CONFIG_HOME", "").strip()
    root = Path(base) if base else Path.home() / ".config"
    return root / "Cursor" / "User" / "globalStorage" / "state.vscdb"


STATE_PATH = _default_state_path()


def _clean_token(value) -> str:
    if not isinstance(value, str):
        return ""
    token = value.strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    for separator in ("%3A%3A", "::"):
        if separator in token:
            token = token.split(separator)[-1].strip()
    return token


def _read_state(path: Path) -> tuple[str, str]:
    if not path.exists():
        return "", ""
    try:
        uri = f"{path.resolve().as_uri()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=2)
    except (OSError, sqlite3.Error, ValueError):
        return "", ""
    try:
        rows = connection.execute(
            "SELECT key, value FROM ItemTable WHERE key IN (?, ?)",
            STATE_KEYS,
        ).fetchall()
    except sqlite3.Error:
        return "", ""
    finally:
        connection.close()

    values = {}
    for key, value in rows:
        if isinstance(value, bytes):
            value = value.decode("utf-8", "replace")
        values[str(key)] = str(value)
    return (
        _clean_token(values.get("cursorAuth/accessToken")),
        values.get("cursorAuth/stripeMembershipType", "").strip(),
    )


def _read_token_file(path: Path) -> tuple[str, str]:
    if path.suffix.lower() in (".vscdb", ".db", ".sqlite", ".sqlite3"):
        return _read_state(path)
    if not path.exists():
        return "", ""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return "", ""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return _clean_token(text), ""
    if isinstance(payload, str):
        return _clean_token(payload), ""
    return _clean_token(find_string(payload, ("accessToken", "access_token", "sessionToken"))), ""


def _credential_path(config: dict) -> Path:
    return Path(os.path.expanduser(str(config.get("token_file") or STATE_PATH)))


def _credentials_with_source(config: dict) -> tuple[str, str, str]:
    token = _clean_token(config.get("token"))
    plan = str(config.get("plan") or "").strip()
    source = "token setting" if token else ""
    if not token:
        for variable in ENV_VARS:
            token = _clean_token(os.environ.get(variable, ""))
            if token:
                source = f"environment ({variable})"
                break

    membership = ""
    path = _credential_path(config)
    if not token:
        token, membership = _read_token_file(path)
        if token:
            source = display_path(path)

    if not token:
        raise NotConfigured("Cursor is not signed in", SIGN_IN_HINT)
    if not plan and membership:
        plan = membership.title()
    return token, plan, source or display_path(path)


def _credentials(config: dict) -> tuple[str, str]:
    token, plan, _ = _credentials_with_source(config)
    return token, plan


def diagnose(config: dict) -> CredentialReport:
    path = display_path(_credential_path(config))
    try:
        _, plan, source = _credentials_with_source(config)
    except ProviderError as exc:
        return CredentialReport.from_error(exc, path)
    detail = f"Session token found; plan {plan}" if plan else "Session token found"
    return CredentialReport("ready", source, detail)


def _add_percent(windows: list[UsageWindow], label: str, value, reset) -> bool:
    percent = num(value)
    if percent is None:
        return False
    windows.append(
        UsageWindow(label=label, percent=clamp(percent), resets_at=reset)
    )
    return True


def parse(payload, plan: str = "") -> ProviderUsage:
    if not isinstance(payload, dict):
        raise ProviderError("Unexpected Cursor response", "Expected a JSON object.")

    reset = parse_iso(payload.get("billingCycleEnd"))
    plan_usage = payload.get("planUsage") if isinstance(payload.get("planUsage"), dict) else {}
    windows: list[UsageWindow] = []

    total_percent = _add_percent(windows, "Total usage", plan_usage.get("totalPercentUsed"), reset)
    _add_percent(windows, "Auto usage", plan_usage.get("autoPercentUsed"), reset)
    _add_percent(windows, "API usage", plan_usage.get("apiPercentUsed"), reset)

    if not total_percent:
        limit_cents = num(plan_usage.get("limit"))
        remaining_cents = num(plan_usage.get("remaining"))
        spent_cents = num(plan_usage.get("totalSpend"))
        if limit_cents and limit_cents > 0:
            if spent_cents is not None:
                windows.append(
                    UsageWindow(
                        label="Total usage",
                        used=spent_cents / 100.0,
                        limit=limit_cents / 100.0,
                        unit="$",
                        resets_at=reset,
                    )
                )
            elif remaining_cents is not None:
                windows.append(
                    UsageWindow(
                        label="Total usage",
                        percent=clamp((limit_cents - remaining_cents) * 100.0 / limit_cents),
                        resets_at=reset,
                    )
                )

    spend = payload.get("spendLimitUsage") if isinstance(payload.get("spendLimitUsage"), dict) else {}
    limit = num(spend.get("individualLimit"))
    used = num(spend.get("individualUsed"))
    remaining = num(spend.get("individualRemaining"))
    if not limit or limit <= 0:
        limit = num(spend.get("pooledLimit"))
        used = num(spend.get("pooledUsed"))
        remaining = num(spend.get("pooledRemaining"))
    if limit and limit > 0:
        if used is None and remaining is not None:
            used = max(0.0, limit - remaining)
        if used is not None:
            windows.append(
                UsageWindow(
                    label="On-demand",
                    used=used / 100.0,
                    limit=limit / 100.0,
                    unit="$",
                    resets_at=reset,
                )
            )

    if not windows:
        raise ProviderError(
            "Cursor reported no usage",
            "Open Cursor once and check that the account has an active plan.",
        )
    return ProviderUsage(provider_id="", label="", plan=plan, windows=windows)


def parse_legacy(payload, plan: str = "") -> ProviderUsage:
    if not isinstance(payload, dict):
        raise ProviderError("Unexpected Cursor response", "Expected a JSON object.")
    block = payload.get("gpt-4") if isinstance(payload.get("gpt-4"), dict) else None
    used = num(block.get("numRequests")) if block else None
    limit = num(block.get("maxRequestUsage")) if block else None
    if limit is None or limit <= 0 or used is None:
        raise ProviderError(
            "Cursor reported no usage",
            "Open Cursor once and check that the account has an active plan.",
        )
    return ProviderUsage(
        provider_id="",
        label="",
        plan=plan,
        windows=[UsageWindow(label="Requests", used=max(0.0, used), limit=limit, unit="requests")],
    )


def fetch(config: dict) -> ProviderUsage:
    token, plan = _credentials(config)
    headers = {
        "Authorization": f"Bearer {token}",
        "Connect-Protocol-Version": "1",
        "User-Agent": "CodeMode/1.0",
    }
    try:
        payload = request_json(USAGE_URL, method="POST", body={}, headers=headers)
    except NotConfigured:
        raise
    except ProviderError as exc:
        if exc.auth_failed:
            raise NotConfigured("Cursor sign-in expired", SIGN_IN_HINT, status=exc.status) from None
        if exc.status in (404, 405):
            return parse_legacy(request_json(LEGACY_URL, headers=headers), plan)
        raise
    return parse(payload, plan)
