"""Resolve Faraday assets (`config`, `skills`, `mcp_servers`, `web/workbench`) in checkouts or installed wheels."""
from __future__ import annotations

import importlib.resources
from pathlib import Path

KNOWN_ASSETS = ("config", "skills", "mcp_servers", "web/workbench")


def package_root() -> Path:
    """Return the `faraday_ops` package directory."""
    return Path(__file__).resolve().parent


def checkout_root() -> Path:
    """Return the repository root when running from a source checkout."""
    return package_root().parent


def asset_dir(name: str) -> Path:
    """Return the directory for a known Faraday asset group, checking checkout then package data."""
    normalized = name.strip().strip("/")
    if normalized not in KNOWN_ASSETS:
        raise FileNotFoundError(f"unknown asset group: {name!r}")
    checkout_candidate = checkout_root() / normalized
    if checkout_candidate.is_dir():
        return checkout_candidate
    try:
        pkg_candidate = Path(str(importlib.resources.files("faraday_ops").joinpath("_bundled", normalized)))
    except (ModuleNotFoundError, TypeError, OSError):
        pkg_candidate = package_root() / "_bundled" / normalized
    if pkg_candidate.is_dir():
        return pkg_candidate
    raise FileNotFoundError(f"asset directory not found: {normalized}")


def list_assets(name: str) -> list[str]:
    """List relative file paths inside a resolved asset directory."""
    root = asset_dir(name)
    return sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file()
    )
