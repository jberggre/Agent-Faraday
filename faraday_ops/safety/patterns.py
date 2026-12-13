"""Shared safety patterns — secrets, personal IDs, and financial data.

This module is the single source of truth for pattern definitions used by
``outbound_guard`` and Faraday Box. It exports:

- ``luhn_valid`` — credit-card number validation
- ``_HARD_PATTERNS`` — always-blocked patterns (cards, SSN, passport)
- ``_SENSITIVE_PATTERNS`` — owner-approval-required patterns (health, financial)
- ``iban_valid`` — ISO 13616 mod-97 IBAN checksum
- ``aba_routing_valid`` — 3-7-1 weighted mod-10 ABA routing number checksum
- ``MRZ_PATTERN`` — passport Machine-Readable Zone (two-line, < padded)
- ``DOB_PATTERN`` — date of birth near DOB labels or name context
- ``KEY_PATTERNS`` — API keys, private keys, JWT tokens, cloud credentials
- ``scan_text_patterns`` — unified scanner returning (high, medium) category names
"""

from __future__ import annotations

import re

# ------------------------------------------------------------------ Luhn

def luhn_valid(digits: str) -> bool:
    """Return True when *digits* is a valid credit-card number per the Luhn algorithm."""
    cleaned = digits.replace(" ", "").replace("-", "")
    if len(cleaned) < 13 or len(cleaned) > 19:
        return False
    if not cleaned.isdigit():
        return False
    if all(c == "0" for c in cleaned):
        return False
    # Luhn checksum
    total = 0
    reverse = cleaned[::-1]
    for i, ch in enumerate(reverse):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


# ------------------------------------------------------------------ Hard patterns (always blocked)

_HARD_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "luhn_card",
        re.compile(
            r"(?<!\d)"                          # not preceded by a digit
            r"(\d(?:[\s-]?\d){11,18})"         # 13–19 digits with optional single sep
            r"(?!\d)"                            # not followed by a digit
        ),
    ),
    (
        "us_ssn",
        re.compile(
            r"\b"
            r"(?!000|666|9\d\d)"               # area: not 000, 666, 9xx
            r"(\d{3})"
            r"-("
            r"(?!00)"                            # group: not 00
            r"\d{2}"
            r")-"
            r"("
            r"(?!0000)"                          # serial: not 0000
            r"\d{4}"
            r")"
            r"\b",
        ),
    ),
    (
        "passport_id",
        re.compile(
            r"passport\s*(?:#|no\.?|number)?\s*[:=]?\s*[A-Z0-9]{6,12}"
            r"|driver'?s?\s+licen[cs]e\s*(?:#|no\.?|number)?\s*[:=]?\s*[A-Z0-9\-]{6,15}",
            re.IGNORECASE,
        ),
    ),
]

# ------------------------------------------------------------------ Sensitive patterns (owner approval)

_SENSITIVE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "health_details",
        re.compile(
            r"\b(?:medical\s+diagnosis|prescription|patient\s+record|lab\s+result"
            r"|dosage\s+\d+(?:\s*mg)?"
            r"|HIPAA"
            r"|hypertension|diabetes|cancer|HIV|AIDS|depression|anxiety"
            r"|chemotherapy|antibiotic|insulin|antidepressant)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "financial_details",
        re.compile(
            r"(?:bank\s+routing\s+number|bank\s+account\s+number|routing\s+number)"
            r"|tax\s+return"
            r"|\bW[-–]?2\b|\b1099(?:-[A-Z]+)?\b|\bEIN\b"
            r"|brokerage\s+balance"
            r"|credit\s+score",
            re.IGNORECASE,
        ),
    ),
]

# ------------------------------------------------------------------ IBAN validation

def iban_valid(value: str) -> bool:
    """Return True when *value* is a valid IBAN per ISO 13616 mod-97 checksum.

    An IBAN is 15–34 alphanumeric characters: 2-letter country code, 2 check digits,
    then up to 30 alphanumeric body characters. The mod-97 check rearranges the string
    (move first 4 chars to end, replace letters with digits) and verifies remainder == 1.
    """
    cleaned = value.replace(" ", "").upper()
    if len(cleaned) < 15 or len(cleaned) > 34:
        return False
    if not re.match(r"^[A-Z]{2}\d{2}[A-Z0-9]+$", cleaned):
        return False
    # ISO 13616 mod-97: rearrange, convert letters to digits, check mod 97 == 1
    rearranged = cleaned[4:] + cleaned[:4]
    numeric = ""
    for ch in rearranged:
        if ch.isdigit():
            numeric += ch
        else:
            numeric += str(ord(ch) - ord("A") + 10)
    # Python's int() handles arbitrarily large numbers, so no overflow concern
    return int(numeric) % 97 == 1


def iban_scan(text: str) -> list[str]:
    """Return list of valid IBANs found in *text* (for testing and scanning)."""
    # IBAN pattern: 2 letters, 2 digits, then 11–30 alphanumeric chars
    pattern = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b", re.IGNORECASE)
    found = []
    for m in pattern.finditer(text):
        candidate = m.group(0)
        if iban_valid(candidate):
            found.append(candidate)
    return found


# ------------------------------------------------------------------ ABA routing number validation

def aba_routing_valid(value: str) -> bool:
    """Return True when *value* is a valid 9-digit US ABA routing number.

    ABA routing numbers use a 3-7-1 weighted checksum:
    3*(d0+d3+d6) + 7*(d1+d4+d7) + (d2+d5+d8) ≡ 0 (mod 10)

    Valid first-two-digit ranges: 00–12, 21–32, 61–72, 80.
    """
    cleaned = value.replace(" ", "").replace("-", "")
    if len(cleaned) != 9 or not cleaned.isdigit():
        return False
    # Check first two digits are in valid ranges
    prefix = int(cleaned[:2])
    valid_ranges = [(0, 12), (21, 32), (61, 72), (80, 80)]
    if not any(lo <= prefix <= hi for lo, hi in valid_ranges):
        return False
    # 3-7-1 weighted checksum
    digits = [int(c) for c in cleaned]
    checksum = 3 * (digits[0] + digits[3] + digits[6]) + 7 * (digits[1] + digits[4] + digits[7]) + (digits[2] + digits[5] + digits[8])
    return checksum % 10 == 0


# ------------------------------------------------------------------ MRZ pattern

MRZ_PATTERN = re.compile(
    r"^[A-Z0-9<]{44}\n[A-Z0-9<]{44}$",
    re.MULTILINE,
)


# ------------------------------------------------------------------ DOB pattern

DOB_PATTERN = re.compile(
    r"(?:DOB|date\s+of\s+birth|birth\s+date)\s*[:=]?\s*"
    r"(?:\d{1,2}[/\-\.]\d{1,2}[/\-\.]\d{2,4}|\d{4}[/\-\.]\d{1,2}[/\-\.]\d{1,2})",
    re.IGNORECASE,
)


# ------------------------------------------------------------------ Key patterns (API keys, private keys, JWT)

KEY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "pem_private_key",
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ),
    (
        "aws_access_key",
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    ),
    (
        "github_token",
        re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}\b"),
    ),
    (
        "slack_token",
        re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    ),
    (
        "sk_api_key",
        re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    ),
    (
        "jwt_token",
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    ),
)


# ------------------------------------------------------------------ Unified scanner

def scan_text_patterns(text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Scan *text* and return (high_categories, medium_categories).

    High categories (always blocked): luhn_card, us_ssn, passport_id, iban, aba_routing,
    passport_mrz, and all KEY_PATTERNS.

    Medium categories (owner approval required): health_details, financial_details, dob_personal.

    Returns category names only, never matched secret values.
    """
    high: list[str] = []
    medium: list[str] = []

    # Hard patterns from _HARD_PATTERNS
    for name, pat in _HARD_PATTERNS:
        if name == "luhn_card":
            for m in pat.finditer(text):
                candidate = m.group(1)
                if luhn_valid(candidate):
                    high.append(name)
                    break  # one hit is enough
        else:
            if pat.search(text):
                high.append(name)

    # Sensitive patterns from _SENSITIVE_PATTERNS
    for name, pat in _SENSITIVE_PATTERNS:
        if pat.search(text):
            medium.append(name)

    # IBAN
    if iban_scan(text):
        high.append("iban")

    # ABA routing
    aba_pattern = re.compile(r"\b\d{9}\b")
    for m in aba_pattern.finditer(text):
        if aba_routing_valid(m.group(0)):
            high.append("aba_routing")
            break

    # MRZ
    if MRZ_PATTERN.search(text):
        high.append("passport_mrz")

    # DOB
    if DOB_PATTERN.search(text):
        medium.append("dob_personal")

    # Key patterns
    for name, pat in KEY_PATTERNS:
        if pat.search(text):
            high.append(name)

    return tuple(dict.fromkeys(high)), tuple(dict.fromkeys(medium))