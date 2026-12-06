"""Earlier persona names that still work wherever a saved or typed value is read.

The companion had another name for a while. Settings, preferences and databases written then
still carry it, so every place that reads a persona name passes it through here first.
"""
from __future__ import annotations

import re

LEGACY_PERSONAS = {"buddy": "sparky"}  # LEGACY-ALIAS
_WORD = re.compile(r"\b(" + "|".join(LEGACY_PERSONAS) + r")\b", re.IGNORECASE)


def canonical_persona(value):
    """The current name for a persona name; anything that is not an old name comes back unchanged."""
    if isinstance(value, str):
        return LEGACY_PERSONAS.get(value.strip().lower(), value)
    return value


def canonical_text(text: str) -> str:
    """Replace an old persona name used as a word in typed text, such as a slash command."""
    return _WORD.sub(lambda m: LEGACY_PERSONAS[m.group(0).lower()], text)


def stored_names(current: str) -> tuple[str, ...]:
    """A persona's current name and the old names rows may still carry in a saved database."""
    return (current, *(old for old, new in LEGACY_PERSONAS.items() if new == current))


def migrate_config(cfg: dict) -> dict:
    """Move a ``personas`` section saved under an old name to the current name, in place."""
    personas = cfg.get("personas")
    if isinstance(personas, dict):
        for old, new in LEGACY_PERSONAS.items():
            if old in personas:
                moved = personas.pop(old)
                personas[new] = {**moved, **personas[new]} if isinstance(moved, dict) and isinstance(personas.get(new), dict) else moved
    return cfg
