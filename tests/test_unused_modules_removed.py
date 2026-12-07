"""Verify that removed unused modules are gone and nothing references them."""
from __future__ import annotations

import importlib
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_SEARCH_DIRS = ["faraday_ops", "mcp_servers", "bin", "daemons", "web", "docs"]
_SEARCH_FILES = ["README.md"]
_REMOVED = ["project_brain", "terminal_prompt_router"]


def test_project_brain_is_gone():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("faraday_ops.project_brain")


def test_terminal_prompt_router_is_gone():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("faraday_ops.terminal_prompt_router")


def test_nothing_names_the_removed_modules():
    hits: list[str] = []
    for d in _SEARCH_DIRS:
        base = _ROOT / d
        if not base.is_dir():
            continue
        for f in base.rglob("*.py"):
            text = f.read_text(encoding="utf-8", errors="replace")
            for name in _REMOVED:
                if name in text:
                    hits.append(f"{f.relative_to(_ROOT)}: {name}")
    for name in _SEARCH_FILES:
        p = _ROOT / name
        if p.is_file():
            text = p.read_text(encoding="utf-8", errors="replace")
            for mod in _REMOVED:
                if mod in text:
                    hits.append(f"{name}: {mod}")
    assert hits == [], "Removed module names still appear in:\n" + "\n".join(hits)