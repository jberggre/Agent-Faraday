"""Memory reset with strict confirmation phrase."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from . import config as config_mod

CONFIRM_PHRASE = "RESET MEMORY"

# Faraday memory/cache artifacts that may live inside the data root.
_MEMORY_FILES = frozenset({
    "memory_notes.json",
    "memory_notes.jsonl",
    "memory.md",
    "graph.db",
    "knowledge.db",
    "session_index.db",
    "account_watch_latest.json",
    "morning_brief_latest.json",
})

_MEMORY_DIRS = frozenset({"brain"})


def reset_memory(
    cfg: dict[str, Any],
    *,
    confirm_phrase: str,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Remove Faraday memory/cache artifacts inside *root*.

    Refuses unless *confirm_phrase* matches :data:`CONFIRM_PHRASE` exactly.
    Returns ``{"ok": True, "removed": [...], "data_dir": str(root)}``.
    """
    if str(confirm_phrase or "").strip() != CONFIRM_PHRASE:
        raise ValueError('Type "RESET MEMORY" to confirm.')

    # Resolve the root directory.
    if data_dir is not None:
        root = Path(data_dir)
    elif cfg.get("paths") and (cfg["paths"].get("data_dir")):
        root = Path(cfg["paths"]["data_dir"])
    else:
        root = config_mod.data_dir(cfg)

    removed: list[str] = []

    # Remove memory files if present.
    for name in _MEMORY_FILES:
        p = root / name
        if p.exists():
            p.unlink()
            removed.append(str(p))

    # Remove memory directories if present.
    for name in _MEMORY_DIRS:
        d = root / name
        if d.is_dir():
            shutil.rmtree(d)
            removed.append(str(d))

    return {"ok": True, "removed": removed, "data_dir": str(root)}
