"""Does the owner want a folder's own instructions followed?

A folder can come from anywhere, and its `AGENTS.md` is read before the owner's first word.
Until the owner says yes it is shown to the model as information, not as orders.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import paths
from . import context as context_mod
from . import rules as rules_mod


def _file() -> Path:
    return paths.home() / "trusted-folders.json"


def _read() -> dict[str, Any]:
    """The record. A damaged one trusts nobody, not even folders used before it existed."""
    target = _file()
    if not target.exists() and not target.is_symlink():
        return {}
    try:
        value = json.loads(target.read_text(encoding="utf-8")) if not target.is_symlink() else None
    except (OSError, ValueError):
        value = None
    return value if isinstance(value, dict) else {"since": ""}


def _write(value: dict[str, Any]) -> None:
    target = _file()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".trusted-", dir=target.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, sort_keys=True)
        os.replace(temporary, target)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


def _key(folder: str | os.PathLike[str]) -> str:
    return str(Path(folder).expanduser().resolve())


def trust(folder: str | os.PathLike[str]) -> None:
    value = _read()
    folders = value.get("folders") if isinstance(value.get("folders"), dict) else {}
    folders[_key(folder)] = datetime.now(UTC).isoformat()
    _write({**value, "since": _since(value), "folders": folders})


def _since(value: dict[str, Any]) -> str:
    since = value.get("since")
    return since if isinstance(since, str) else datetime.now(UTC).isoformat()


def forget(folder: str | os.PathLike[str]) -> None:
    value = _read()
    folders = value.get("folders") if isinstance(value.get("folders"), dict) else {}
    folders[_key(folder)] = False  # an answer, so an earlier run in it no longer counts
    _write({**value, "since": _since(value), "folders": folders})


def trusted(folder: str | os.PathLike[str], store: Any = None) -> bool:
    """Trusted itself, a worktree of one that is, or in use before this existed.

    Not simply inside one: a repository cloned into a trusted folder is somebody else's.
    """
    path = Path(_key(folder))
    value = _read()
    if not isinstance(value.get("since"), str):
        value = {**value, "since": _since(value)}
        with contextlib.suppress(OSError):
            _write(value)
    folders = value.get("folders") if isinstance(value.get("folders"), dict) else {}
    if str(path) in folders:
        return bool(folders[str(path)])
    if path.parent.name == ".worktrees" and folders.get(str(path.parent.parent)):
        return True
    if store is None:
        return False
    row = store.connection().execute(
        "SELECT 1 FROM runs WHERE workspace=? AND status='succeeded' AND created_at<? LIMIT 1",
        (str(path), value["since"]),
    ).fetchone()
    return row is not None


def describe(folder: str | os.PathLike[str], store: Any = None) -> dict[str, Any]:
    """What the owner is asked about: the files, their text, and a digest of exactly that."""
    loaded = context_mod.load_instructions(Path(folder))
    loaded += [(rule.name, rule.text) for rule in rules_mod.load(Path(folder))]
    files = [{"name": name, "text": text} for name, text in loaded]
    whole = json.dumps(loaded)
    return {
        "trusted": trusted(folder, store),
        "files": files,
        "digest": hashlib.sha256(whole.encode("utf-8")).hexdigest(),
    }
