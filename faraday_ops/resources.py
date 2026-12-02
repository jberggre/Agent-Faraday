"""Resolve Faraday assets (`config`, `skills`, `mcp_servers`, `web/workbench`) in checkouts or installed wheels."""
from __future__ import annotations

import importlib.resources
import shutil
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


def default_config_file() -> Path:
    """Return the shipped config file (`config.yaml`, falling back to `config.example.yaml`)."""
    cfg_dir = asset_dir("config")
    for name in ("config.yaml", "config.example.yaml"):
        candidate = cfg_dir / name
        if candidate.is_file():
            return candidate
    return cfg_dir / "config.yaml"


def stage_bundled(dest_root: Path | None = None) -> Path:
    """Copy `config`, `skills`, `mcp_servers`, and `web/workbench` into `_bundled` for packaging."""
    src_root = checkout_root()
    target_root = dest_root if dest_root is not None else (package_root() / "_bundled")
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".DS_Store", "node_modules")
    for name in KNOWN_ASSETS:
        src = src_root / name
        if not src.is_dir():
            continue
        dst = target_root / name
        if dst.exists():
            shutil.rmtree(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dst, ignore=ignore)
    return target_root
