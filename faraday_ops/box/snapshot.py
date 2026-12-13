"""Policy snapshot generator for Tier A shim.

Builds a prebuilt policy.json containing all rule tuples from protected_paths,
box config, and workspace paths so shim.py can classify without importing yaml
or heavy faraday_ops modules.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from faraday_ops import paths
from faraday_ops.box.policy import _extract_cfg_layers, _load_project_paths
from faraday_ops.safety.protected_paths import (
    _HARD_DIRS,
    _HARD_FILES,
    _READ_PROTECTED,
    _SHELL_CONFIGS,
)

SNAPSHOT_VERSION = 1

# Personal document filename cues (must match policy.py exactly)
PERSONAL_CUES = (
    "passport", "w-2", "1099", "tax-return", "statement",
    "payslip", "lab-results", "diagnosis", "lease", "nda",
    "contract", "license", "ssn",
)


def snapshot_path(home: Path | None = None) -> Path:
    """Return the path to the policy snapshot file."""
    return paths.home(home) / "box" / "policy.json"


def build_policy_snapshot(
    cfg: dict[str, Any] | None,
    *,
    workspaces: list[Path] | None = None,
    home: Path | None = None,
) -> dict[str, Any]:
    """Build a complete policy snapshot for the shim.

    Resolves box config, readonly paths, private projects, private keywords,
    protected path rules, and workspace add-only paths into a single dict.
    """
    # Extract config layers using policy.py's logic
    readonly_paths: tuple[str, ...] = ()
    private_projects: list[str] | None = None
    private_keywords: list[str] | None = None

    box_cfg, readonly_paths, private_projects, private_keywords = _extract_cfg_layers(
        cfg, readonly_paths, private_projects, private_keywords
    )

    # Resolve home path
    resolved_home = Path.home().resolve() if home is None else Path(home).expanduser().resolve()

    # Build workspace paths dict
    workspace_paths: dict[str, list[str]] = {}
    if workspaces:
        for ws in workspaces:
            ws_resolved = Path(ws).expanduser().resolve()
            proj_paths = _load_project_paths(ws_resolved)
            if proj_paths:
                workspace_paths[str(ws_resolved)] = proj_paths

    # Build the snapshot
    snapshot: dict[str, Any] = {
        "version": SNAPSHOT_VERSION,
        "generated_at": time.time(),
        "home": str(resolved_home),
        "box": {
            "enabled": box_cfg["enabled"],
            "paths": box_cfg["paths"],
            "except": box_cfg["except"],
            "projects_from_improve": box_cfg["projects_from_improve"],
            "keywords_from_seats": box_cfg["keywords_from_seats"],
            "content_scan": box_cfg["content_scan"],
            "scan_secrets": box_cfg["scan_secrets"],
            "project_file": box_cfg["project_file"],
        },
        "readonly_paths": list(readonly_paths),
        "private_projects": private_projects or [],
        "private_keywords": private_keywords or [],
        "protected": {
            "hard_dirs": list(_HARD_DIRS),
            "shell_configs": list(_SHELL_CONFIGS),
            "hard_files": [list(pair) for pair in _HARD_FILES],
            "read_protected": list(_READ_PROTECTED),
        },
        "personal_cues": list(PERSONAL_CUES),
        "workspace_paths": workspace_paths,
    }

    return snapshot


def write_policy_snapshot(
    cfg: dict[str, Any] | None,
    *,
    workspaces: list[Path] | None = None,
    home: Path | None = None,
) -> Path:
    """Build and atomically write the policy snapshot to disk.

    Creates parent directory with 0700 permissions, writes temp file with 0600,
    then atomically replaces the target.
    """
    snapshot = build_policy_snapshot(cfg, workspaces=workspaces, home=home)
    path = snapshot_path(home)

    # Ensure parent directory exists with private permissions
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass

    # Write to temp file with private permissions
    tmp = path.with_suffix(".tmp")
    try:
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(snapshot, f, indent=2)
        tmp.chmod(0o600)
        os.replace(tmp, path)
    except Exception:
        # Clean up temp file on error
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return path