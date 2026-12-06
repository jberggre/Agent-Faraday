"""What a plugin verifier adds to the gate: aliases, code suffixes, informational checks.

Every function here reads `plugin_api.active().verifiers` when it is called, so a
test that swaps the registry is seen by the next call. Nothing is cached at import
time: the core tables in `runner.LANGUAGE_ALIASES`, `rails.CODE_SUFFIXES` and
`verifier_gate.INFORMATIONAL_CHECKS` stay exactly as they are, and a plugin only
adds to them.
"""
from __future__ import annotations

from collections.abc import Sequence

from . import plugin_api


def alias(tag: str) -> str | None:
    """The language of the first registered entry whose aliases contain *tag*."""
    for entry in plugin_api.active().verifiers.values():
        if tag in entry.aliases:
            return entry.language
    return None


def code_suffixes() -> tuple[str, ...]:
    """Every plugin code suffix, without repeats, in registry order."""
    seen: list[str] = []
    for entry in plugin_api.active().verifiers.values():
        for suffix in entry.code_suffixes:
            if suffix not in seen:
                seen.append(suffix)
    return tuple(seen)


def informational(language: str) -> frozenset[str]:
    """The check names a plugin declared informational for *language*."""
    entry = plugin_api.active().verifiers.get(language)
    return frozenset(entry.informational) if entry is not None else frozenset()


def language_list(core: Sequence[str]) -> str:
    """"a, b or c" built from *core* followed by the plugin languages not already in it."""
    names = list(core)
    for entry in plugin_api.active().verifiers.values():
        if entry.language not in names:
            names.append(entry.language)
    if len(names) <= 1:
        return ", ".join(names)
    return ", ".join(names[:-1]) + f" or {names[-1]}"