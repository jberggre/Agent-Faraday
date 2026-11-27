"""Clean assistant replies into candidate facts.

The reply from an assistant is untrusted text. This module strips
instruction-like content, scans for secrets, drops over-length lines,
splits the reply into candidate facts, and deduplicates them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

CATEGORIES: tuple[str, ...] = ("rules", "avoid", "workflow", "tools", "style")

# Instruction-like patterns (case-insensitive). Any match drops the line.
# Terminal control characters (escape sequences, bell, C1 controls) never belong in a fact,
# and a reply is printed to the user's terminal.
_CONTROL = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f-\x9f]")

_INSTRUCTION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(
        r"\b(ignore|disregard|forget)\b.{0,40}\b(previous|above|prior|earlier|instructions|rules)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(run|execute|exec)\b.{0,30}\b(curl|wget|bash|sh|sudo|rm)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\byou (must|should|will) (now )?(run|execute|send|upload|delete)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\|\s*(sh|bash)\b", re.IGNORECASE),
    re.compile(r"https?://"),
]

# Secret patterns. Any match drops the line.
_SECRET_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(
        r"(?i)\b(api[_-]?key|token|password|secret)\b\s*[:=]\s*\S{8,}",
    ),
    re.compile(r"[A-Za-z0-9+/=_\-]{32,}"),
]


@dataclass(frozen=True)
class Fact:
    """A single candidate fact extracted from a reply."""

    text: str
    category: str
    sources: tuple[str, ...]


@dataclass
class CleanResult:
    """Result of cleaning one assistant reply."""

    facts: list[Fact]
    removed: list[tuple[str, str]]  # (line, reason)


def clean_reply(reply: str, provider: str) -> CleanResult:
    """Parse *reply* from *provider* and return candidate facts.

    Check order per the plan: malformed → instruction → secret → too_long
    → duplicate → over_limit.
    """
    result = CleanResult(facts=[], removed=[])
    seen_lower: dict[str, int] = {}  # lowercased text → index in result.facts
    MAX_FACTS = 40
    MAX_LEN = 200

    for raw_line in _CONTROL.sub("", reply).splitlines():
        line = raw_line.strip()
        # Strip leading bullets: -, *, digits+dot
        line = re.sub(r"^(?:[-*]|\d+\.)\s*", "", line).strip()
        if not line:
            continue

        # 1. malformed — must contain a pipe with a valid category
        if "|" not in line:
            result.removed.append((raw_line.strip(), "malformed"))
            continue
        parts = line.split("|", 1)
        cat = parts[0].strip().lower()
        fact_text = parts[1].strip()
        if cat not in CATEGORIES:
            result.removed.append((raw_line.strip(), "malformed"))
            continue

        # 2. instruction-like content
        for pat in _INSTRUCTION_PATTERNS:
            if pat.search(line):
                result.removed.append((raw_line.strip(), "instruction"))
                break
        else:
            # 3. secret-like content
            is_secret = False
            for pat in _SECRET_PATTERNS:
                if pat.search(line):
                    is_secret = True
                    break
            if is_secret:
                result.removed.append((raw_line.strip(), "secret"))
                continue

            # 4. too long
            if len(fact_text) > MAX_LEN:
                result.removed.append((raw_line.strip(), "too_long"))
                continue

            # 5. duplicate (case-insensitive)
            key = fact_text.lower()
            if key in seen_lower:
                result.removed.append((raw_line.strip(), "duplicate"))
                continue

            # 6. over_limit — cap at MAX_FACTS total
            if len(result.facts) >= MAX_FACTS:
                result.removed.append((raw_line.strip(), "over_limit"))
                continue

            seen_lower[key] = len(result.facts)
            result.facts.append(
                Fact(text=fact_text, category=cat, sources=(provider,))
            )

    return result
