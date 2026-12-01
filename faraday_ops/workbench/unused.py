"""A new file that only tests load, in a run that changed other code: its tests prove nothing about that code.

Measured 2026-12-01: a local model fixed three bugs in one file, wrote a second file with a copy of the logic,
tested the copy, and reported 513 passing tests. Nothing loaded the copy, and the real fix broke a panel.
"""
from __future__ import annotations

import fnmatch
import os
import re
from collections.abc import Iterable
from pathlib import Path

from ..improve.checks import JUDGES
from . import tools as tools_mod

_JS = frozenset({".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".mts", ".cts"})
_PY = frozenset({".py"})
_LOADS_JS = _JS | {".html", ".htm", ".vue", ".svelte", ".astro", ".json"}
MAX_FILES = 4000
MAX_BYTES = 1_000_000
_SKIP = {*tools_mod.SEARCH_SKIP, ".worktrees", "dist", "build"}


def _family(name: str) -> frozenset[str]:
    suffix = Path(name).suffix.lower()
    return _JS if suffix in _JS else _PY if suffix in _PY else frozenset()


def _is_test(name: str) -> bool:
    return any(fnmatch.fnmatchcase(name.casefold(), pattern.casefold()) for pattern in JUDGES)


def _loads(name: str) -> re.Pattern[str]:
    stem = re.escape(Path(name).stem)
    if _family(name) is _PY:
        return re.compile(
            rf"^\s*(?:from\s+[\w.]*\b{stem}\s+import\b|import\s+[^\n#]*\b{stem}\b"
            rf"|from\s+[\w.]+\s+import\s+(?:\([^)]*\b{stem}\b|[^\n(#]*\b{stem}\b))"
            rf"|[\"'][\w.]*\.{stem}[\"']",
            re.M,
        )
    suffix = re.escape(Path(name).suffix)
    # A bare word is only a word: a file is named with its folder or its ending.
    return re.compile(rf"[\"'`](?:[^\"'`\n]*/{stem}(?:{suffix})?|{stem}{suffix})(?:\?[^\"'`\n]*)?[\"'`]")


def _there(root: Path, name: str) -> bool:
    try:
        path = Path(name)
        return not path.is_absolute() and ".." not in path.parts and (root / path).is_file()
    except (OSError, ValueError):
        return False


def tested_only(root: Path, created: Iterable[str], changed: Iterable[str]) -> list[str]:
    """Which of the new files are loaded by a test and by nothing else, though other code was changed."""
    root = Path(root)
    changed = [name for name in changed if _family(name) and not _is_test(name)]
    wanted = {}
    for name in dict.fromkeys(created):
        family = _family(name)
        if family and not _is_test(name) and _there(root, name) and any(_family(c) is family and c != name for c in changed):
            wanted[name] = _loads(name)
    if not wanted:
        return []
    tested: set[str] = set()
    used: set[str] = set()
    seen = 0
    for folder, names, files in os.walk(root):
        names[:] = sorted(n for n in names if n not in _SKIP)
        for file in sorted(files):
            path = Path(folder) / file
            if path.suffix.lower() not in _LOADS_JS | _PY:
                continue
            seen += 1
            if seen > MAX_FILES:
                return []  # too big to be sure, so nothing is claimed
            relative = path.relative_to(root).as_posix()
            try:
                if path.is_symlink() or path.stat().st_size > MAX_BYTES:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for name, loads in wanted.items():
                kind = _PY if _family(name) is _PY else _LOADS_JS
                if relative != name and path.suffix.lower() in kind and loads.search(text):
                    (tested if _is_test(relative) else used).add(name)
    return [name for name in wanted if name in tested and name not in used]


def ask(names: list[str]) -> str:
    listed = ", ".join(names[:5])
    return (
        f"Only tests load {listed}: no other code does, so those tests prove nothing about the code you changed. Make "
        "the changed code use it, or remove it and test the real code, then run the tests again. If it is meant to stand "
        "alone, say so."
    )


def warning(names: list[str]) -> str:
    listed = ", ".join(f"`{name}`" for name in names[:5])
    verb = "is loaded only by its tests" if len(names) == 1 else "are loaded only by their tests"
    return f"\n\nCheck: {listed} {verb}, so those tests do not show that the changed code works."
