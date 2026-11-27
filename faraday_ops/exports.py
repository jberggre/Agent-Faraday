"""Where verified artifacts are published.

The build spec puts the Samba share at `/var/lib/faraday/exports` with `models/`
and `code/` beside it. Keeping the resolution here means the gate, the daily
prune and the docs agree on one path, and a workstation run writes somewhere
ignored by git instead of failing on a directory it cannot create.
"""
from __future__ import annotations

import os
from pathlib import Path

EXPORTS_ENV = "FARADAY_EXPORTS"
# Prefix the gate gives its scratch files. The daily prune deletes only names
# carrying it, so "clean up /tmp" can never touch another program's files.
GATE_SCRATCH_PREFIX = "faraday-verify-"
SYSTEM_ROOT = Path("/var/lib/faraday/exports")
DEVELOPMENT_ROOT = Path(__file__).resolve().parent.parent / "data" / "exports"


def resolve_exports_dir(override: str | os.PathLike[str] | None = None) -> Path:
    """FARADAY_EXPORTS wins; then the hub share; then a repo-local dev folder."""
    if override:
        return Path(override).expanduser()
    env = os.environ.get(EXPORTS_ENV)
    if env:
        return Path(env).expanduser()
    if os.name != "nt" and SYSTEM_ROOT.parent.is_dir():
        return SYSTEM_ROOT
    return DEVELOPMENT_ROOT


def ensure_dirs(root: str | os.PathLike[str] | None = None) -> dict[str, Path]:
    """Create models/, models/previews/, listings/ and code/. Idempotent."""
    base = Path(root) if root else resolve_exports_dir()
    dirs = {
        "root": base,
        "models": base / "models",
        "previews": base / "models" / "previews",
        "listings": base / "listings",
        "code": base / "code",
    }
    for path in dirs.values():
        path.mkdir(parents=True, exist_ok=True)
    return dirs
