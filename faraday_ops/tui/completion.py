"""Inline completion for the composer: `/` commands and `@path` mentions.

Textual's `Input.suggester` shows exactly one ghost completion and accepts it
with Tab or End, which is the whole surface this needs — no dropdown to keep in
sync with the transcript. A suggestion must extend the current value, so the
completer returns the *whole* line, not just the missing tail.

Paths are listed one directory level at a time from the console's cwd; nothing
here walks a tree or opens a file, so a mention cannot read anything.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from textual.suggester import Suggester

from ..repl import HELP

# Derived from the one help text the line REPL prints, so a new command cannot
# be completable without also being documented (and vice versa).
COMMANDS: tuple[str, ...] = tuple(re.findall(r"^  (/\w+)", HELP, re.MULTILINE))
# Matching entries considered per keystroke; past this the suggestion is the
# best of the first MENTION_LIMIT the directory listed, not of all of them.
MENTION_LIMIT = 500


def _command(value: str) -> str | None:
    for command in COMMANDS:
        if command.startswith(value) and len(command) > len(value):
            return command
    return None


def _mention_entries(base: Path, partial: str) -> list[tuple[str, bool]]:
    """At most MENTION_LIMIT `(name, is_dir)` matches, directories first.

    This runs on every keystroke on the UI loop. `scandir` gives the type from
    the directory entry without a stat per file, and the scan stops at the cap,
    so a 30,000-file directory costs the same as a 500-file one.
    """
    found: list[tuple[str, bool]] = []
    with os.scandir(base) as entries:
        for entry in entries:
            if not entry.name.startswith(partial):
                continue
            try:
                is_dir = entry.is_dir()
            except OSError:
                is_dir = False
            found.append((entry.name, is_dir))
            if len(found) >= MENTION_LIMIT:
                break
    found.sort(key=lambda item: (not item[1], item[0]))
    return found


def _mention(value: str, cwd: Path) -> str | None:
    if value.endswith((" ", "\t")):
        return None
    token = value.rsplit(None, 1)[-1]
    if not token.startswith("@"):
        return None
    raw = token[1:]
    prefix, _, partial = raw.rpartition("/")
    base = Path(prefix).expanduser() if prefix else Path(".")
    if not base.is_absolute():
        base = cwd / base
    try:
        entries = _mention_entries(base, partial)
    except OSError:
        return None
    for name, is_dir in entries:
        if name == partial:
            # Tab on an exact directory name steps into it; anything else is
            # already complete and must not suggest itself.
            return value + "/" if is_dir else None
        if partial.startswith(".") or not name.startswith("."):
            return value + name[len(partial) :] + ("/" if is_dir else "")
    return None


def complete_value(value: str, cwd: str | os.PathLike[str] = ".") -> str | None:
    """The line with its last token completed, or None.

    A leading `/` with no space completes a command; otherwise only a trailing
    `@path` token is completed, so ordinary prose is never rewritten.
    """
    if not value:
        return None
    if value.startswith("/") and " " not in value:
        return _command(value)
    return _mention(value, Path(cwd))


class Completer(Suggester):
    """The composer's suggester; cached results would go stale as files appear."""

    def __init__(self, cwd: str | os.PathLike[str] = ".") -> None:
        # Case-sensitive: file names are, on this filesystem.
        super().__init__(use_cache=False, case_sensitive=True)
        self.cwd = Path(cwd)

    async def get_suggestion(self, value: str) -> str | None:
        return complete_value(value, self.cwd)
