"""The two bounded Markdown memory files, and the rule that keeps them bounded.

`MEMORY.md` is what the agent has learned about this machine and these
workflows; `USER.md` is what it knows about the owner's preferences and rules.
Both are small on purpose: they are injected into every prompt, so a 5,000-word
file is a permanent tax on the context window and a way to lose the actual task.

A write that would exceed the token budget is **refused**, not silently
truncated. Silently dropping the end of a memory is worse than not writing it:
the next session reads a sentence that stops mid-thought and treats it as
complete.
"""
from __future__ import annotations

import contextlib
import os
import tempfile
from datetime import UTC, datetime
from typing import Any

from . import paths
from .compact import CHARS_PER_TOKEN, estimate_tokens

MEMORY = "MEMORY.md"
USER = "USER.md"
NAMES = (MEMORY, USER)
TOKEN_LIMIT = 800


def path_for(name: str, *, home: str | os.PathLike[str] | None = None) -> str:
    lookup = {candidate.lower(): candidate for candidate in NAMES}
    normalized = lookup.get(name.strip().lower())
    if normalized is None:
        raise ValueError(f"memory file must be one of {', '.join(NAMES)}")
    return str(paths.memories_dir(home) / normalized)


TRUNCATED_NOTE = "\n[truncated: this file exceeds the {limit}-token memory budget; shorten it]\n"


def write_private(target: str | os.PathLike[str], text: str) -> None:
    """Replace `target` atomically with a 0600 file.

    The temp file is unique (`mkstemp` in the same directory), so two writers
    never share one half-written temp, and it is 0600 before any byte lands.
    """
    directory = os.path.dirname(os.fspath(target)) or "."
    fd, temporary = tempfile.mkstemp(
        dir=directory, prefix=os.path.basename(os.fspath(target)) + ".", suffix=".tmp"
    )
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temporary, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def _read_raw(name: str, *, home: str | os.PathLike[str] | None = None) -> str:
    target = path_for(name, home=home)
    try:
        with open(target, encoding="utf-8") as handle:
            return handle.read()
    except FileNotFoundError:
        return ""


def read(
    name: str,
    *,
    home: str | os.PathLike[str] | None = None,
    limit: int = TOKEN_LIMIT,
    max_chars: int | None = None,
) -> str:
    """The file as injected into a prompt: never more than `limit` tokens.

    `write` refuses an oversized body, but a hand edit does not go through it;
    the     injected copy is cut and says so rather than taxing every prompt. `max_chars`
    applies an additional character bound to callers that need a smaller excerpt.
    """
    text = _read_raw(name, home=home)
    if text and estimate_tokens(text) > limit:
        note = TRUNCATED_NOTE.format(limit=limit)
        keep = max(0, limit * CHARS_PER_TOKEN - len(note) - CHARS_PER_TOKEN)
        text = text[:keep] + note
    if max_chars is not None:
        if max_chars < 0:
            raise ValueError("max_chars must not be negative")
        text = text[:max_chars]
    return text


def status(*, home: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"limit": TOKEN_LIMIT, "files": {}}
    for name in NAMES:
        text = _read_raw(name, home=home)
        out["files"][name] = {
            "path": path_for(name, home=home),
            "tokens": estimate_tokens(text) if text else 0,
            "bytes": len(text.encode("utf-8")),
            "exists": bool(text),
        }
    return out


def write(
    name: str,
    text: str,
    *,
    home: str | os.PathLike[str] | None = None,
    limit: int = TOKEN_LIMIT,
) -> dict[str, Any]:
    target = path_for(name, home=home)
    body = (text or "").strip()
    tokens = estimate_tokens(body) if body else 0
    if tokens > limit:
        return {
            "ok": False,
            "path": target,
            "tokens": tokens,
            "limit": limit,
            "reason": f"{tokens} tokens exceeds the {limit}-token budget; shorten it instead of truncating",
        }
    directory = os.path.dirname(target)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    write_private(target, body + ("\n" if body else ""))
    return {"ok": True, "path": target, "tokens": tokens, "limit": limit, "bytes": len(body)}


def append(
    name: str,
    text: str,
    *,
    home: str | os.PathLike[str] | None = None,
    limit: int = TOKEN_LIMIT,
) -> dict[str, Any]:
    current = _read_raw(name, home=home).rstrip()
    addition = (text or "").strip()
    if not addition:
        return {"ok": False, "reason": "nothing to append"}
    stamp = datetime.now(UTC).date().isoformat()
    merged = (current + f"\n- ({stamp}) {addition}\n").strip()
    return write(name, merged, home=home, limit=limit)
