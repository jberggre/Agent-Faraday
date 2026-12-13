"""Deterministic session placeholders for masking personal data.

Assigns stable ``[KIND_N]`` labels per session so the same raw value always maps
to the same placeholder, and raw values never leave the session.
"""
from __future__ import annotations

import re

# Standard shapes detected automatically by mask_text.
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?\d{1,3}[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]?\d{3}[\s.-]?\d{4}(?!\d)")

# Canonical kind order for deterministic label allocation.
_KIND_ORDER = ("PERSON", "ADDRESS", "DOB", "PHONE", "EMAIL")


class PlaceholderSession:
    """Per-session deterministic placeholder allocator.

    Each kind gets its own counter: the first PERSON value becomes ``[PERSON_1]``,
    the second ``[PERSON_2]``, and so on. The same (kind, value) pair always maps
    to the same label.
    """

    def __init__(self) -> None:
        # kind -> {raw value: label}
        self._by_kind: dict[str, dict[str, str]] = {}
        # kind -> next counter value
        self._counters: dict[str, int] = {}
        # raw value -> label, for fast mask_text lookup
        self._value_to_label: dict[str, str] = {}

    @staticmethod
    def _normalize_kind(kind: str) -> str:
        """Normalize a kind string to its canonical uppercase form."""
        return kind.strip().upper()

    def register(self, kind: str, value: str) -> str:
        """Return the deterministic label for (kind, value), allocating if new."""
        norm = self._normalize_kind(kind)
        if not norm:
            raise ValueError("placeholder kind must be non-empty")
        if not isinstance(value, str) or not value:
            raise ValueError("placeholder value must be a non-empty string")
        bucket = self._by_kind.setdefault(norm, {})
        existing = bucket.get(value)
        if existing is not None:
            return existing
        count = self._counters.get(norm, 0) + 1
        self._counters[norm] = count
        label = f"[{norm}_{count}]"
        bucket[value] = label
        self._value_to_label[value] = label
        return label

    def mask_text(self, text: str) -> str:
        """Replace registered raw values and auto-detected emails/phones.

        Registered values are replaced longest-first so a longer value is never
        partially masked by a shorter one. Standard email addresses and phone
        numbers found in *text* are registered and masked automatically.
        """
        if not isinstance(text, str):
            raise TypeError("mask_text expects a string")
        # Auto-detect emails and phones, registering them deterministically.
        for match in _EMAIL_RE.finditer(text):
            self.register("EMAIL", match.group(0))
        for match in _PHONE_RE.finditer(text):
            self.register("PHONE", match.group(0))
        # Replace registered raw values, longest first.
        for value in sorted(self._value_to_label, key=len, reverse=True):
            label = self._value_to_label[value]
            text = text.replace(value, label)
        return text

    def placeholder_labels(self) -> list[str]:
        """Return the ordered list of allocated labels (never raw values)."""
        labels: list[str] = []
        for kind in _KIND_ORDER:
            bucket = self._by_kind.get(kind)
            if not bucket:
                continue
            # Sort by the numeric suffix for deterministic ordering.
            entries = sorted(bucket.values(), key=lambda lbl: int(lbl.split("_")[-1].rstrip("]")))
            labels.extend(entries)
        # Include any non-canonical kinds deterministically.
        for kind in sorted(self._by_kind):
            if kind in _KIND_ORDER:
                continue
            bucket = self._by_kind[kind]
            entries = sorted(bucket.values(), key=lambda lbl: int(lbl.split("_")[-1].rstrip("]")))
            labels.extend(entries)
        return labels