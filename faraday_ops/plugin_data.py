"""Plugin data dirs: one folder per plugin, read by core at call time.

Each plugin calls ``host.data_dir(path)`` during setup.  Core reads rosters,
skills, MCP overlays and web scripts from those folders via the helpers below.
All functions read ``plugin_api.active()`` when called, never at import time.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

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


def web_tabs() -> list[dict[str, Any]]:
    """Return metadata for all registered web tabs, sorted by id."""
    from . import plugin_api
    registry = plugin_api.active()
    return [
        {"id": e.id, "title": e.title, "plugin": e.plugin, "has_api": e.api is not None}
        for e in sorted(registry.web_tabs.values(), key=lambda x: x.id)
    ]


def web_tab_file(tab_id: str, relative: str) -> Path | None:
    """Resolve a file inside a web tab's static directory, or None if invalid."""
    from . import plugin_api
    from .workbench.host import STATIC_TYPES
    
    registry = plugin_api.active()
    entry = registry.web_tabs.get(tab_id)
    if entry is None:
        return None
    
    # Prevent path traversal
    if ".." in Path(relative).parts or Path(relative).is_absolute():
        return None
    
    static_root = entry.static_dir.resolve()
    try:
        candidate = (entry.static_dir / relative).resolve(strict=True)
    except (FileNotFoundError, OSError):
        return None
    
    # Must be inside the static directory
    if not candidate.is_relative_to(static_root):
        return None
    
    # Must be a file
    if not candidate.is_file():
        return None
    
    # Must have a known static type
    if candidate.suffix.lower() not in STATIC_TYPES:
        return None
    
    return candidate