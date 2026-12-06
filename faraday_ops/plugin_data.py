"""Plugin data dirs: one folder per plugin, read by core at call time.

Each plugin calls ``host.data_dir(path)`` during setup.  Core reads rosters,
skills, MCP overlays and web scripts from those folders via the helpers below.
All functions read ``plugin_api.active()`` when called, never at import time.
"""
from __future__ import annotations

from pathlib import Path

# Well-known file / directory names inside a plugin data folder.
AGENTS = "agents.yaml"
SKILLS = "skills"
MCP_SERVERS = "mcp_servers.yaml"
WEB = "web"
BENCHMARK_TASKS = "benchmark_tasks.yaml"


def roots() -> list[Path]:
    """Data folders sorted by plugin name."""
    from . import plugin_api
    registry = plugin_api.active()
    return [entry.path for _, entry in sorted(registry.data_dirs.items())]


def files(relative: str) -> list[Path]:
    """For each root, return ``root / relative`` when it is a file."""
    return [r / relative for r in roots() if (r / relative).is_file()]


def dirs(relative: str) -> list[Path]:
    """For each root, return ``root / relative`` when it is a directory."""
    return [r / relative for r in roots() if (r / relative).is_dir()]


def web_file(relative: str) -> Path | None:
    """Return the first plugin web file matching *relative*, or None.

    Only paths starting with ``views/``, containing no ``..`` part and not
    absolute are accepted.  The resolved path must stay inside the plugin's
    ``web/`` directory and its suffix must be a key of
    ``workbench.host.STATIC_TYPES``.
    """
    if not relative.startswith("views/") or ".." in Path(relative).parts or Path(relative).is_absolute():
        return None
    from .workbench.host import STATIC_TYPES
    for root in roots():
        web_root = (root / WEB).resolve()
        candidate = (root / WEB / relative).resolve(strict=False)
        if not candidate.is_file():
            continue
        if not candidate.is_relative_to(web_root):
            continue
        if candidate.suffix.lower() not in STATIC_TYPES:
            continue
        return candidate
    return None