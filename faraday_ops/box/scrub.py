"""Secret, canary, and high-entropy scrubbing for cloud-agent responses.

Drops tainted fields before any response can reach a cloud agent, and enforces
a drop-ratio threshold that discards the whole payload when too much is tainted.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Sequence

from faraday_ops.safety.patterns import scan_text_patterns

# High-severity pattern categories that must never reach a cloud agent.
_HIGH_CATEGORIES = frozenset({
    "luhn_card", "us_ssn", "passport_id", "iban", "aba_routing", "passport_mrz",
    "pem_private_key", "aws_access_key", "github_token", "slack_token", "sk_api_key", "jwt_token",
})

# Characters allowed in a high-entropy token candidate.
_TOKEN_CHARS = re.compile(r"[A-Za-z0-9+/=_-]+")


@dataclass(frozen=True)
class ScrubResult:
    """Outcome of scrubbing a payload: clean data or a dropped-all verdict."""
    clean: Any
    dropped_fields: int
    total_fields: int
    drop_ratio: float
    dropped_all: bool
    categories: tuple[str, ...]


def _shannon_entropy(token: str) -> float:
    """Return the Shannon entropy in bits per character of *token*."""
    if not token:
        return 0.0
    counts = Counter(token)
    length = len(token)
    entropy = 0.0
    for count in counts.values():
        p = count / length
        entropy -= p * math.log2(p)
    return entropy


def is_high_entropy_token(token: str) -> bool:
    """Return True when *token* looks like a random secret.

    Flags contiguous tokens of >= 24 characters from [A-Za-z0-9+/=_-] that mix
    letters and digits and have Shannon entropy >= 3.8 bits/char, excluding
    path-like segments (containing '/') and repeating single characters.
    """
    if not isinstance(token, str):
        return False
    if len(token) < 24:
        return False
    if "/" in token:
        return False
    # Exclude repeating single characters (e.g. "aaaaaaaaaaaaaaaaaaaaaaaa").
    if len(set(token)) == 1:
        return False
    # Require mixed character classes: letters AND digits.
    has_letter = any(c.isalpha() for c in token)
    has_digit = any(c.isdigit() for c in token)
    if not (has_letter and has_digit):
        return False
    return _shannon_entropy(token) >= 3.8


def _tokenize(text: str) -> list[str]:
    """Split *text* into candidate tokens on whitespace and punctuation."""
    return _TOKEN_CHARS.findall(text)


def scrub_text(text: str, *, sensitive_values: Sequence[str] = ()) -> tuple[str, list[str], bool]:
    """Scrub *text* of secrets, canaries, and high-entropy tokens.

    Returns (cleaned_text_or_empty, matched_categories, was_dropped). When any
    high-severity pattern, literal sensitive value, or high-entropy token is
    found, the text is dropped (cleaned_text is empty) and was_dropped is True.
    """
    if not isinstance(text, str):
        return "", [], True
    categories: list[str] = []
    dropped = False

    # 1. Literal sensitive values (case-sensitive substring, >= 4 chars).
    for value in sensitive_values:
        if isinstance(value, str) and len(value) >= 4 and value in text:
            categories.append("sensitive_value")
            dropped = True
            break

    # 2. High-severity pattern scan.
    high, _medium = scan_text_patterns(text)
    high_hits = [c for c in high if c in _HIGH_CATEGORIES]
    if high_hits:
        categories.extend(high_hits)
        dropped = True

    # 3. High-entropy token scan across whitespace/punctuation tokens.
    for token in _tokenize(text):
        if is_high_entropy_token(token):
            if "high_entropy" not in categories:
                categories.append("high_entropy")
            dropped = True
            break

    if dropped:
        return "", list(dict.fromkeys(categories)), True
    return text, [], False


def _finding_is_tainted(finding: dict[str, Any], sensitive_values: Sequence[str]) -> bool:
    """Return True when a finding's description or path trips a scrub check."""
    description = finding.get("description")
    path = finding.get("path")
    if isinstance(description, str):
        _clean, cats, dropped = scrub_text(description, sensitive_values=sensitive_values)
        if dropped:
            return True
    if isinstance(path, str):
        _clean, _cats, dropped = scrub_text(path, sensitive_values=sensitive_values)
        if dropped:
            return True
    return False


def scrub_findings(
    payload: dict[str, Any],
    *,
    sensitive_values: Sequence[str] = (),
    drop_threshold: float = 0.30,
) -> ScrubResult:
    """Scrub a findings payload, dropping tainted findings.

    If more than *drop_threshold* of the findings are tainted, the whole payload
    is dropped (clean=None, dropped_all=True).
    """
    if not isinstance(payload, dict):
        return ScrubResult(None, 0, 0, 0.0, True, ())
    findings = payload.get("findings")
    if not isinstance(findings, list):
        return ScrubResult(None, 0, 0, 0.0, True, ())

    total = len(findings)
    dropped_fields = 0
    categories: list[str] = []
    clean_findings: list[dict[str, Any]] = []

    for finding in findings:
        if not isinstance(finding, dict):
            dropped_fields += 1
            continue
        if _finding_is_tainted(finding, sensitive_values):
            dropped_fields += 1
            # Collect categories from the description for the result.
            description = finding.get("description")
            if isinstance(description, str):
                _clean, cats, _dropped = scrub_text(description, sensitive_values=sensitive_values)
                categories.extend(cats)
            continue
        clean_findings.append(finding)

    drop_ratio = (dropped_fields / total) if total > 0 else 0.0
    dropped_all = total > 0 and drop_ratio > drop_threshold

    if dropped_all:
        return ScrubResult(None, dropped_fields, total, drop_ratio, True, tuple(dict.fromkeys(categories)))

    clean_payload = dict(payload)
    clean_payload["findings"] = clean_findings
    return ScrubResult(clean_payload, dropped_fields, total, drop_ratio, False, tuple(dict.fromkeys(categories)))


def _summary_core_tainted(summary: Any, answer: Any, sensitive_values: Sequence[str]) -> bool:
    """Return True when the core summary or answer field is tainted."""
    for value in (summary, answer):
        if isinstance(value, str):
            _clean, _cats, dropped = scrub_text(value, sensitive_values=sensitive_values)
            if dropped:
                return True
    return False


def scrub_summary(
    payload: dict[str, Any],
    *,
    sensitive_values: Sequence[str] = (),
    drop_threshold: float = 0.30,
) -> ScrubResult:
    """Scrub a summary payload, dropping tainted fields.

    Checks doc_type, summary, answer, and each item in disclosed_facts and
    placeholders. Drops tainted fields; triggers dropped_all=True with clean=None
    if the drop ratio exceeds *drop_threshold* or if core summary/answer is tainted.
    """
    if not isinstance(payload, dict):
        return ScrubResult(None, 0, 0, 0.0, True, ())

    total_fields = 0
    dropped_fields = 0
    categories: list[str] = []
    clean_payload: dict[str, Any] = {}

    # Scalar string fields: doc_type, summary, answer.
    for field in ("doc_type", "summary", "answer"):
        value = payload.get(field)
        total_fields += 1
        if isinstance(value, str):
            _clean, cats, dropped = scrub_text(value, sensitive_values=sensitive_values)
            if dropped:
                dropped_fields += 1
                categories.extend(cats)
                continue
        clean_payload[field] = value

    # List-of-strings fields: placeholders, disclosed_facts.
    for field in ("placeholders", "disclosed_facts"):
        value = payload.get(field)
        if not isinstance(value, list):
            continue
        clean_items: list[Any] = []
        for item in value:
            total_fields += 1
            if isinstance(item, str):
                _clean, cats, dropped = scrub_text(item, sensitive_values=sensitive_values)
                if dropped:
                    dropped_fields += 1
                    categories.extend(cats)
                    continue
            clean_items.append(item)
        clean_payload[field] = clean_items

    drop_ratio = (dropped_fields / total_fields) if total_fields > 0 else 0.0

    # Core summary/answer taint always drops the whole payload.
    core_tainted = _summary_core_tainted(payload.get("summary"), payload.get("answer"), sensitive_values)
    dropped_all = core_tainted or (total_fields > 0 and drop_ratio > drop_threshold)

    if dropped_all:
        return ScrubResult(None, dropped_fields, total_fields, drop_ratio, True, tuple(dict.fromkeys(categories)))

    return ScrubResult(clean_payload, dropped_fields, total_fields, drop_ratio, False, tuple(dict.fromkeys(categories)))