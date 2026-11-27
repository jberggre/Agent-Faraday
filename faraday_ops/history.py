"""Prompt history that outlives the process.

A shell remembers what you typed; the console only remembered the current
process, so `Ctrl+O` after a restart searched an empty list and line mode's
arrow keys forgot the previous session. This is one plain-text file under the
harness home, oldest first, one entry per line, mode 600, capped and rewritten
atomically when it grows.

Reading and writing are best-effort by design: a read-only home costs the
owner a convenience, never a turn. Nothing here reads or writes anything but
the history file, and no entry is interpreted.
"""
from __future__ import annotations

import contextlib
import os
from collections.abc import Iterable
from pathlib import Path

from . import paths

MAX_ENTRIES = 1000
MAX_ENTRY_CHARS = 2000
FILE_NAME = "history.txt"
PRIVATE_MODE = 0o600


def file_path(override: str | os.PathLike[str] | None = None) -> Path:
    """Where the history lives: `<harness home>/history.txt`."""
    return paths.home(override) / FILE_NAME


def _entries(line: str) -> list[str]:
    """One submitted prompt as history rows.

    A row is one line. A multi-line prompt is stored as its non-blank lines,
    because the file format is one entry per line and escaping it would make
    the file unreadable in an editor.
    """
    parts = str(line or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return [part.strip()[:MAX_ENTRY_CHARS] for part in parts if part.strip()]


def _read(target: Path) -> list[str]:
    try:
        with target.open("r", encoding="utf-8", errors="replace") as handle:
            rows = [row.rstrip("\n") for row in handle]
    except OSError:
        return []
    return [row for row in rows if row.strip()]


def load(
    override: str | os.PathLike[str] | None = None,
    *,
    path: str | os.PathLike[str] | None = None,
    limit: int = MAX_ENTRIES,
) -> list[str]:
    """The newest entries, oldest first. A missing or unreadable file is empty."""
    target = Path(path) if path else file_path(override)
    return _read(target)[-max(1, limit) :]


def record(
    line: str,
    *,
    path: str | os.PathLike[str] | None = None,
    override: str | os.PathLike[str] | None = None,
) -> bool:
    """Append one prompt; consecutive repeats are not stored twice.

    Returns whether anything was written. An unwritable home is reported by
    the return value, not raised: losing history must not fail the turn.
    """
    target = Path(path) if path else file_path(override)
    entries = _entries(line)
    if not entries:
        return False
    try:
        existing = _read(target)
        if existing and existing[-1] == entries[0]:
            entries = entries[1:]
        if not entries:
            return False
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with target.open("a", encoding="utf-8") as handle:
            handle.write("\n".join(entries) + "\n")
        with contextlib.suppress(OSError):
            target.chmod(PRIVATE_MODE)
        _trim(target)
    except OSError:
        return False
    return True


def _trim(target: Path) -> None:
    """Keep the newest `MAX_ENTRIES` rows, rewritten atomically when over."""
    rows = _read(target)
    if len(rows) <= MAX_ENTRIES:
        return
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text("\n".join(rows[-MAX_ENTRIES:]) + "\n", encoding="utf-8")
    with contextlib.suppress(OSError):
        temporary.chmod(PRIVATE_MODE)
    temporary.replace(target)


def seed_readline(entries: Iterable[str]) -> bool:
    """Put earlier sessions' lines behind line mode's arrow keys.

    Python's `input()` uses GNU readline when the module can be imported, so
    importing it is the switch. A platform without readline simply has no
    arrow-key history; that is not an error.
    """
    try:
        import readline
    except ImportError:
        return False
    for entry in entries:
        readline.add_history(entry)
    return True
