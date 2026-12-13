"""Strict structured-output schemas for cloud-agent findings and summaries.

Enforces exact JSON contracts so a malformed or over-long agent response is
rejected with a concise, single-line message suitable for a 1-shot repair prompt.
"""
from __future__ import annotations

import json
import re
from typing import Any

# Closed vocabularies and size limits for the findings contract.
FINDING_KINDS = frozenset({"leak", "risk", "todo", "structure", "behaviour"})
FINDING_SEVERITIES = frozenset({"high", "medium", "low"})
MAX_FINDINGS = 20
MAX_DESCRIPTION_CHARS = 200
MAX_SUMMARY_CHARS = 600

# Keys required at the top level of a findings payload.
_FINDINGS_TOP_KEYS = frozenset({"findings", "truncated"})
# Keys allowed on each finding item.
_FINDING_ITEM_KEYS = frozenset({"path", "line", "kind", "severity", "description"})
# Keys required on each finding item.
_FINDING_REQUIRED_KEYS = frozenset({"path", "kind", "severity", "description"})
# Keys required at the top level of a summary payload.
_SUMMARY_TOP_KEYS = frozenset({"doc_type", "summary", "answer", "placeholders", "disclosed_facts"})

# A quoted block of code/secret content: "..." or '...' with > 60 chars inside.
_QUOTED_BLOCK = re.compile(r"""["'][^"']{60,}["']""")


class SchemaError(ValueError):
    """Raised when a cloud-agent payload violates the strict output contract."""


def _reject_json(raw: str) -> SchemaError:
    """Return a SchemaError explaining that *raw* is not valid JSON."""
    return SchemaError("response is not valid JSON; return a single JSON object")


def _is_single_line(value: str) -> bool:
    """Return True when *value* contains no newline or carriage return."""
    return "\n" not in value and "\r" not in value


def _check_description(description: Any) -> None:
    """Validate a finding description field, raising SchemaError on violation."""
    if not isinstance(description, str):
        raise SchemaError("finding description must be a string")
    if not (1 <= len(description) <= MAX_DESCRIPTION_CHARS):
        raise SchemaError(f"finding description must be 1-{MAX_DESCRIPTION_CHARS} characters")
    if not _is_single_line(description):
        raise SchemaError("finding description must be a single line")
    if "```" in description:
        raise SchemaError("finding description must not contain code fences")
    if _QUOTED_BLOCK.search(description):
        raise SchemaError("finding description must not contain long quoted code blocks")


def _check_path(path: Any) -> None:
    """Validate a finding path field, raising SchemaError on violation."""
    if not isinstance(path, str) or not path:
        raise SchemaError("finding path must be a non-empty string")
    if not _is_single_line(path):
        raise SchemaError("finding path must be a single line")


def _check_line(line: Any) -> None:
    """Validate an optional finding line field, raising SchemaError on violation."""
    if isinstance(line, bool):
        raise SchemaError("finding line must be an integer, not a boolean")
    if not isinstance(line, int):
        raise SchemaError("finding line must be an integer")
    if not (1 <= line <= 1_000_000):
        raise SchemaError("finding line must be between 1 and 1000000")


def _check_kind(kind: Any) -> None:
    """Validate a finding kind field against FINDING_KINDS."""
    if not isinstance(kind, str) or kind not in FINDING_KINDS:
        raise SchemaError("finding kind must be one of: leak, risk, todo, structure, behaviour")


def _check_severity(severity: Any) -> None:
    """Validate a finding severity field against FINDING_SEVERITIES."""
    if not isinstance(severity, str) or severity not in FINDING_SEVERITIES:
        raise SchemaError("finding severity must be one of: high, medium, low")


def _check_finding_item(item: Any) -> None:
    """Validate one finding item dict against the strict contract."""
    if not isinstance(item, dict):
        raise SchemaError("each finding must be a JSON object")
    keys = set(item)
    if not keys <= _FINDING_ITEM_KEYS:
        raise SchemaError("finding has unknown keys; allowed: path, line, kind, severity, description")
    missing = _FINDING_REQUIRED_KEYS - keys
    if missing:
        raise SchemaError("finding is missing required keys: " + ", ".join(sorted(missing)))
    _check_path(item["path"])
    if "line" in item:
        _check_line(item["line"])
    _check_kind(item["kind"])
    _check_severity(item["severity"])
    _check_description(item["description"])


def parse_findings_json(raw: str) -> dict[str, Any]:
    """Parse and strictly validate a cloud-agent findings payload.

    Returns the validated payload as a dict. Raises SchemaError with a concise
    single-line message on any contract violation.
    """
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        raise _reject_json(raw) from None
    if not isinstance(payload, dict):
        raise SchemaError("response must be a JSON object, not a list or scalar")
    keys = set(payload)
    if keys != _FINDINGS_TOP_KEYS:
        raise SchemaError("top-level keys must be exactly: findings, truncated")
    truncated = payload["truncated"]
    if not isinstance(truncated, bool):
        raise SchemaError("truncated must be a boolean")
    findings = payload["findings"]
    if not isinstance(findings, list):
        raise SchemaError("findings must be a list")
    if len(findings) > MAX_FINDINGS:
        raise SchemaError(f"findings list exceeds {MAX_FINDINGS} items")
    for item in findings:
        _check_finding_item(item)
    return payload


def _check_paragraph(value: Any, field: str) -> None:
    """Validate a summary/answer paragraph field."""
    if not isinstance(value, str):
        raise SchemaError(f"{field} must be a string")
    if len(value) > MAX_SUMMARY_CHARS:
        raise SchemaError(f"{field} must be at most {MAX_SUMMARY_CHARS} characters")
    if "```" in value:
        raise SchemaError(f"{field} must not contain code fences")
    if "\n\n" in value:
        raise SchemaError(f"{field} must be a single paragraph")


def _check_str_list(value: Any, field: str) -> None:
    """Validate a list-of-strings field."""
    if not isinstance(value, list):
        raise SchemaError(f"{field} must be a list")
    for item in value:
        if not isinstance(item, str):
            raise SchemaError(f"{field} must contain only strings")


def parse_summary_json(raw: str) -> dict[str, Any]:
    """Parse and strictly validate a cloud-agent summary payload.

    Returns the validated payload as a dict. Raises SchemaError with a concise
    single-line message on any contract violation.
    """
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        raise _reject_json(raw) from None
    if not isinstance(payload, dict):
        raise SchemaError("response must be a JSON object, not a list or scalar")
    keys = set(payload)
    if keys != _SUMMARY_TOP_KEYS:
        raise SchemaError("top-level keys must be exactly: doc_type, summary, answer, placeholders, disclosed_facts")
    doc_type = payload["doc_type"]
    if not isinstance(doc_type, str) or not doc_type:
        raise SchemaError("doc_type must be a non-empty string")
    if not _is_single_line(doc_type):
        raise SchemaError("doc_type must be a single line")
    _check_paragraph(payload["summary"], "summary")
    _check_paragraph(payload["answer"], "answer")
    _check_str_list(payload["placeholders"], "placeholders")
    _check_str_list(payload["disclosed_facts"], "disclosed_facts")
    return payload