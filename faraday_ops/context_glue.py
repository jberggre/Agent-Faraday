"""One owner-context block shared by every surface (workbench runs, Telegram).

The block holds the owner's experience-level directive, bounded USER.md and
MEMORY.md excerpts and, when a query is given, a few knowledge.db hits. Every
read is best effort: a missing file or database yields less context, never an
error in the caller.
"""

from __future__ import annotations

from typing import Any

from . import config as config_mod
from . import memoryfiles

DEFAULT_EXPERIENCE = "know_a_little"
EXPERIENCE_GUIDANCE = {
    "never_coded": "Do the coding and testing autonomously. Explain results without jargon, and do not ask the owner to use terminal steps.",
    "know_a_little": "Handle most coding and testing autonomously, then summarize simply.",
    "developer": "Work autonomously and report concise diffs and file paths.",
}
KB_CHAR_CAP = 800


def _experience_level(store: Any) -> str:
    level = DEFAULT_EXPERIENCE
    for attr in ("get_preferences", "preferences"):
        getter = getattr(store, attr, None) if store is not None else None
        if callable(getter):
            try:
                level = str((getter() or {}).get("experience_level") or DEFAULT_EXPERIENCE)
            except Exception:  # noqa: BLE001 - a broken store must not break a prompt
                level = DEFAULT_EXPERIENCE
            break
    return level if level in EXPERIENCE_GUIDANCE else DEFAULT_EXPERIENCE


def _knowledge_hits(cfg: dict[str, Any], query: str, limit: int) -> str:
    try:
        path = config_mod.data_dir(cfg) / "knowledge.db"
        if not path.is_file():
            return ""
        from . import knowledge

        # sparky: the narrower persona scope, since this text goes into a model prompt.
        with knowledge.Knowledge(path, load_vector=False) as kb:
            rows = kb.search_documents(query, persona="sparky", limit=limit)
    except Exception:  # noqa: BLE001 - missing, empty or locked DB means no hits
        return ""
    lines: list[str] = []
    used = 0
    for row in rows[: max(0, limit)]:
        topic = str(row.get("topic") or "").strip()
        snippet = " ".join(str(row.get("snippet") or "").split())
        line = f"- {topic}: {snippet}" if topic else f"- {snippet}"
        if not snippet or used + len(line) > KB_CHAR_CAP:
            break
        lines.append(line)
        used += len(line)
    return "Relevant knowledge:\n" + "\n".join(lines) if lines else ""


def build_owner_context(
    cfg: dict[str, Any],
    *,
    store: Any = None,
    query: str = "",
    max_memory_chars: int = 1200,
    max_kb_hits: int = 3,
) -> str:
    level = _experience_level(store)
    sections = [
        "User Profile & Experience",
        f"Experience level: {level}. {EXPERIENCE_GUIDANCE[level]}",
    ]
    for name in (memoryfiles.USER, memoryfiles.MEMORY):
        try:
            content = memoryfiles.read(name, max_chars=max_memory_chars)
        except Exception:  # noqa: BLE001 - unreadable memory is skipped
            content = ""
        if content.strip():
            sections.append(f"{name}:\n{content}")
    if query.strip():
        hits = _knowledge_hits(cfg, query, max_kb_hits)
        if hits:
            sections.append(hits)
    return "\n\n".join(sections)
