"""Shared atomic-write and data-dir helpers used by account_watcher, morning_brief, and make_outputs."""
from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path
from typing import Any

from . import config as config_mod


def write_text_atomic(path: Path, content: str) -> None:
    """Write *content* atomically via a temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    closed = False
    try:
        handle = os.fdopen(fd, "wb")
        closed = True
        with handle:
            handle.write(content.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, str(path))
    except BaseException:
        if not closed:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def data_dir_from(cfg: dict[str, Any]) -> Path:
    """Resolve the data directory from *cfg*."""
    paths_cfg = cfg.get("paths") or {}
    raw = paths_cfg.get("data_dir") or cfg.get("data_dir")
    if raw:
        return Path(raw).expanduser()
    return config_mod.data_dir(cfg)
