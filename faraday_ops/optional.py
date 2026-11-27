"""Imports for modules the public build may leave out.

`pack` is the one boundary: a missing module file means the pack was omitted,
while any other import failure is a real fault and must surface.
"""
from __future__ import annotations

from importlib import import_module
from types import ModuleType


def pack(name: str) -> ModuleType | None:
    """Return ``faraday_ops.<name>``, or None when that module is absent."""
    fullname = f"faraday_ops.{name}"
    try:
        return import_module(fullname)
    except ModuleNotFoundError as exc:
        if exc.name == fullname:
            return None
        raise
