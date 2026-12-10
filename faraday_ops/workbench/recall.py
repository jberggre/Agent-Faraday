"""Find earlier conversations about the same workspace.

Reads the canonical session files rather than the search index: the index keeps
only the first few thousand characters and is written before the answer is.

A run may be answered by a hosted model, so what it can recall is narrow: the
same workspace, never the current conversation, and never one that was private
or that mentions the owner's private words.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .. import paths, seats, session

MAX_FILES = 400
MAX_HITS = 5
SNIPPET_CHARS = 400
MAX_SNIPPETS = 2


def _terms(query: str) -> list[str]:
    return [t for t in re.findall(r"\w+", query.casefold()) if t]


def _snippet(text: str, terms: list[str]) -> str:
    flat = " ".join(text.split())
    folded = flat.casefold()
    found = [at for at in (folded.find(t) for t in terms) if at >= 0]
    start = max(0, min(found, default=0) - SNIPPET_CHARS // 4)
    cut = flat[start : start + SNIPPET_CHARS]
    return ("…" if start else "") + cut + ("…" if start + SNIPPET_CHARS < len(flat) else "")


def _excluded(cfg: dict[str, Any], store: Any, session_id: str, messages: list[dict[str, Any]]) -> bool:
    if any(seats.sensitive(cfg, str(m.get("content") or "")) for m in messages):
        return True
    if store is None:
        return False
    return any(
        (row.get("budget") or {}).get("private")
        or seats.sensitive(cfg, str(row.get("prompt") or ""))
        for row in store.runs_for_session(session_id)
    )


def search(
    cfg: dict[str, Any], store: Any, workspace: Path, query: str, *, current_session: str = ""
) -> list[dict[str, Any]]:
    terms = _terms(query)
    if not terms:
        return []
    home = Path(workspace).resolve()
    files = sorted(
        paths.sessions_dir().glob("fs-*.json"), key=lambda p: p.stat().st_mtime, reverse=True
    )[:MAX_FILES]
    hits: list[tuple[int, str, dict[str, Any]]] = []
    for path in files:
        if path.stem == current_session:
            continue
        try:
            record = session.load_session(path.stem, directory=path.parent)
        except session.SessionError:
            continue
        cwd = str(record.get("cwd") or "")
        if not cwd or Path(cwd).resolve() != home:
            continue
        messages = [
            m
            for m in record.get("transcript") or []
            if isinstance(m, dict) and m.get("role") in ("user", "assistant")
        ]
        texts = [str(m.get("content") or "").casefold() for m in messages]
        matched = sum(any(t in text for text in texts) for t in terms)
        if not matched or _excluded(cfg, store, path.stem, messages):
            continue
        best = max(range(len(texts)), key=lambda i: sum(t in texts[i] for t in terms))
        snippets = [
            {"role": str(m["role"]), "text": _snippet(str(m.get("content") or ""), terms)}
            for m in messages[best : best + MAX_SNIPPETS]
        ]
        updated = str(record.get("updated_at") or "")
        hits.append((matched, updated, {"session_id": path.stem, "updated_at": updated, "snippets": snippets}))
    hits.sort(key=lambda h: (h[0], h[1]), reverse=True)
    return [h[2] for h in hits[:MAX_HITS]]


def session_search_gated(ctx, args):
    """Refuse session_search when a hosted model can see the run's history."""
    from ..context_glue import owner_memory_allowed
    from .tools import _session_search
    from .tools_base import ToolResult

    if not owner_memory_allowed(ctx.cfg, private=ctx.private):
        return ToolResult(
            ok=False,
            error="session history stays out of runs a hosted model can see (a hosted seat is enabled)",
        )
    return _session_search(ctx, args)
