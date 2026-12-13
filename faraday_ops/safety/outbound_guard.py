"""Outgoing content guard — Luhn cards, SSNs, passport/ID, health/financial gating."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .patterns import _HARD_PATTERNS, _SENSITIVE_PATTERNS, luhn_valid


class OutboundBlockedError(ValueError):
    """Raised when outbound content is blocked by the guard. Carries the scan result."""

    def __init__(self, reason: str, result: OutboundScanResult) -> None:
        super().__init__(reason)
        self.result = result  # type: ignore[assignment]


@dataclass(frozen=True)
class OutboundScanResult:
    blocked: bool
    hard_blocked: bool = False
    needs_owner_ok: bool = False
    patterns: tuple[str, ...] = ()
    reason: str = ""


# Re-exported from .patterns for backward compatibility
__all__ = [
    "OutboundBlockedError",
    "OutboundScanResult",
    "_HARD_PATTERNS",
    "_SENSITIVE_PATTERNS",
    "enforce_outbound_guard",
    "luhn_valid",
    "scan_outbound",
]


def _scan_for_patterns(text: str) -> tuple[list[str], bool]:
    """Return (matched_category_names, hard_blocked)."""
    matched: list[str] = []
    hard = False

    # Hard patterns
    for name, pat in _HARD_PATTERNS:
        if name == "luhn_card":
            for m in pat.finditer(text):
                candidate = m.group(1)
                if luhn_valid(candidate):
                    matched.append(name)
                    hard = True
                    break  # one hit is enough
        else:
            if pat.search(text):
                matched.append(name)
                hard = True

    return matched, hard


def _scan_sensitive(text: str) -> list[str]:
    """Return sensitive category names that matched."""
    out: list[str] = []
    for name, pat in _SENSITIVE_PATTERNS:
        if pat.search(text):
            out.append(name)
    return out


# ------------------------------------------------------------------ Public API

def scan_outbound(
    text: str,
    *,
    channel: str = "outbound",
    cfg: dict[str, Any] | None = None,
    explicit_sensitive_ok: bool = False,
    audit_log: Path | None = None,
) -> OutboundScanResult:
    """Scan *text* for sensitive outbound content.

    Returns an ``OutboundScanResult`` describing what was found.
    When *explicit_sensitive_ok* is True, sensitive (non-hard) patterns are
    allowed through; hard-blocked patterns always block.
    """
    # Check if guard is explicitly disabled in config
    enabled = bool(
        ((cfg or {}).get("safety") or {}).get("outbound_guard", {}).get("enabled", True)
    )
    if not enabled:
        return OutboundScanResult(blocked=False)

    hard_patterns, hard_blocked = _scan_for_patterns(text)
    sensitive_patterns = [] if explicit_sensitive_ok else _scan_sensitive(text)

    all_patterns = tuple(dict.fromkeys(hard_patterns + sensitive_patterns))  # dedupe order

    if hard_blocked:
        blocked = True
        needs_owner = False
        reason = f"Outbound content blocked by safety guard ({', '.join(all_patterns)})."
    elif sensitive_patterns:
        blocked = True
        needs_owner = True
        reason = f"Sensitive outbound content requires explicit owner approval ({', '.join(all_patterns)})."
    else:
        blocked = False
        needs_owner = False
        reason = ""

    result = OutboundScanResult(
        blocked=blocked,
        hard_blocked=hard_blocked,
        needs_owner_ok=needs_owner,
        patterns=all_patterns,
        reason=reason,
    )

    # Audit log (pattern names only — never matched values)
    if audit_log is not None and all_patterns:
        line = json.dumps(
            {
                "at": datetime.now(UTC).isoformat(),
                "channel": channel,
                "blocked": blocked,
                "hard_blocked": hard_blocked,
                "needs_owner_ok": needs_owner,
                "patterns": list(all_patterns),
            }
        )
        audit_log.parent.mkdir(parents=True, exist_ok=True)
        with open(audit_log, "a", encoding="utf-8") as f:
            f.write(line + "\n")

    return result


def enforce_outbound_guard(
    text: str,
    *,
    channel: str = "outbound",
    cfg: dict[str, Any] | None = None,
    explicit_sensitive_ok: bool = False,
    audit_log: Path | None = None,
) -> OutboundScanResult:
    """Call ``scan_outbound`` and raise ``OutboundBlockedError`` when blocked."""
    res = scan_outbound(text, channel=channel, cfg=cfg, explicit_sensitive_ok=explicit_sensitive_ok, audit_log=audit_log)
    if res.blocked:
        raise OutboundBlockedError(res.reason, res)
    return res
