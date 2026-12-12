"""One owner-context block shared by every surface (workbench runs, Telegram).

The block holds the ground-truth authority hierarchy, the owner's
experience-level directive, bounded USER.md and MEMORY.md excerpts and, when a
non-trivial query is given, relevant knowledge.db documents and system_rules.
Every read is best effort: a missing file or database yields less context,
never an error in the caller.
"""

from __future__ import annotations

import re
from typing import Any

from . import config as config_mod
from . import memoryfiles
from . import cloud_memory

def run_trust(*args: Any, **kwargs: Any) -> str:
    return cloud_memory.run_trust(*args, **kwargs)


def cleaned_hits(*args: Any, **kwargs: Any) -> tuple[str, str]:
    return cloud_memory.cleaned_hits(*args, **kwargs)


def memory_files_for(*args: Any, **kwargs: Any) -> str | None:
    return cloud_memory.memory_files_for(*args, **kwargs)


def machine_trust(cfg: dict[str, Any]) -> str:
    """The lowest trust across every seat this machine could send memory to."""
    try:
        level = cloud_memory.machine_trust(cfg)
        if level == "full" and hosted_reachable(cfg):
            return "none"
        return level
    except Exception:  # noqa: BLE001 - fail closed
        return "none"


def hosted_reachable(cfg: dict[str, Any]) -> bool:
    """True when any seat could send memory to a hosted model."""
    try:
        return cloud_memory.machine_trust(cfg) != "full"
    except Exception:  # noqa: BLE001 - fail closed
        return True


DEFAULT_EXPERIENCE = "know_a_little"
EXPERIENCE_GUIDANCE = {
    "never_coded": "Do the coding and testing autonomously. Explain results without jargon, and do not ask the owner to use terminal steps.",
    "know_a_little": "Handle most coding and testing autonomously, then summarize simply.",
    "developer": "Work autonomously and report concise diffs and file paths.",
}
GROUND_TRUTH_DIRECTIVE = (
    "Authority Hierarchy (resolve conflicts in this order):\n"
    "1. Live tool, command, or file-read output from this session (runtime truth).\n"
    "2. Injected Faraday memory (USER.md, MEMORY.md, knowledge.db) for owner decisions and project facts.\n"
    "3. Official docs or specs fetched directly.\n"
    "4. Training knowledge — yields to 1-3; never invent unverified runtime state."
)
KB_CHAR_CAP = 800
RULE_CHAR_CAP = 400
_TRIVIAL_QUERIES = frozenset(
    {
        "ok",
        "okay",
        "k",
        "yes",
        "no",
        "yep",
        "nope",
        "sure",
        "thanks",
        "thank you",
        "thanks!",
        "thank you!",
        "thx",
        "ty",
        "got it",
        "sounds good",
        "cool",
        "nice",
        "great",
        "done",
        "continue",
        "proceed",
        "go ahead",
        "lgtm",
    }
)
_PUNCT_TRIM = re.compile(r"^[\s.,!?]+|[\s.,!?]+$")


def is_trivial_query(query: str) -> bool:
    """True for empty strings, <3 non-space chars, or social acks that need no DB lookup."""
    stripped = (query or "").strip()
    if len(stripped) < 3:
        return True
    norm = _PUNCT_TRIM.sub("", stripped).casefold()
    norm = " ".join(norm.split())
    return len(norm) < 3 or norm in _TRIVIAL_QUERIES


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


def _knowledge_hits(
    cfg: dict[str, Any],
    query: str,
    limit: int,
    *,
    persona: str = "sparky",
    seen_ids: set[str] | None = None,
    max_bm25: float | None = None,
    include_rules: bool = True,
) -> tuple[str, str]:
    if is_trivial_query(query) or limit <= 0:
        return "", ""
    try:
        path = config_mod.data_dir(cfg) / "knowledge.db"
        if not path.is_file():
            return "", ""
        from . import knowledge

        with knowledge.Knowledge(path, load_vector=False) as kb:
            doc_rows = kb.search_documents(query, persona=persona, limit=limit)
            rule_rows: list[dict[str, Any]] = []
            if include_rules and callable(getattr(kb, "search_rules", None)):
                rule_rows = kb.search_rules(query, limit=min(3, max(1, limit)))
    except Exception:  # noqa: BLE001 - missing, empty or locked DB means no hits
        return "", ""

    doc_lines: list[str] = []
    used = 0
    for row in doc_rows[: max(0, limit)]:
        score = row.get("score")
        if max_bm25 is not None and isinstance(score, int | float) and score > max_bm25:
            continue
        doc_id = str(row.get("doc_id") or "").strip()
        if seen_ids is not None and doc_id:
            if doc_id in seen_ids:
                continue
        topic = str(row.get("topic") or "").strip()
        snippet = " ".join(str(row.get("snippet") or "").split())
        line = f"- {topic}: {snippet}" if topic else f"- {snippet}"
        if not snippet or used + len(line) > KB_CHAR_CAP:
            break
        doc_lines.append(line)
        used += len(line)
        if seen_ids is not None and doc_id:
            seen_ids.add(doc_id)

    rule_lines: list[str] = []
    rule_used = 0
    for row in rule_rows:
        score = row.get("score")
        if max_bm25 is not None and isinstance(score, int | float) and score > max_bm25:
            continue
        rule_id = row.get("rule_id")
        rule_key = f"rule:{rule_id}" if rule_id is not None else ""
        if seen_ids is not None and rule_key and rule_key in seen_ids:
            continue
        cat = str(row.get("category") or "").strip()
        text = " ".join(str(row.get("rule_text") or "").split())
        line = f"- [{cat}] {text}" if cat else f"- {text}"
        if not text or rule_used + len(line) > RULE_CHAR_CAP:
            break
        rule_lines.append(line)
        rule_used += len(line)
        if seen_ids is not None and rule_key:
            seen_ids.add(rule_key)

    docs_block = "Relevant knowledge:\n" + "\n".join(doc_lines) if doc_lines else ""
    rules_block = "Relevant system rules:\n" + "\n".join(rule_lines) if rule_lines else ""
    return docs_block, rules_block


def default_persona(cfg: dict[str, Any]) -> str:
    """Configured memory persona name, falling back to 'sparky'."""
    value = config_mod.get(cfg or {}, "memory", "persona", default="sparky")
    return str(value or "sparky").strip() or "sparky"


def build_owner_context(
    cfg: dict[str, Any],
    *,
    store: Any = None,
    query: str = "",
    max_memory_chars: int = 1200,
    max_kb_hits: int = 3,
    persona: str | None = None,
    seen_ids: set[str] | None = None,
    max_bm25: float | None = None,
    include_rules: bool = True,
    hosted: bool = False,
    trust: str | None = None,
) -> str:
    effective_persona = default_persona(cfg) if persona is None else persona
    level = _experience_level(store)
    sections = [
        GROUND_TRUTH_DIRECTIVE,
        "User Profile & Experience\n"
        f"Experience level: {level}. {EXPERIENCE_GUIDANCE[level]}",
    ]
    try:
        if hosted:
            trust_level = "none"
        elif trust is not None:
            trust_level = trust
        else:
            trust_level = cloud_memory.machine_trust(cfg)
    except Exception:  # noqa: BLE001 - fail closed
        trust_level = "none"
    if trust_level == "full":
        for name in (memoryfiles.USER, memoryfiles.MEMORY):
            try:
                content = memoryfiles.read(name, max_chars=max_memory_chars)
            except Exception:  # noqa: BLE001 - unreadable memory is skipped
                content = ""
            if content.strip():
                sections.append(f"{name}:\n{content}")
        if query.strip():
            docs_block, rules_block = _knowledge_hits(
                cfg,
                query,
                max_kb_hits,
                persona=effective_persona,
                seen_ids=seen_ids,
                max_bm25=max_bm25,
                include_rules=include_rules,
            )
            if docs_block:
                sections.append(docs_block)
            if rules_block:
                sections.append(rules_block)
    elif trust_level == "cleaned":
        files = cloud_memory.memory_files_for(cfg, private=False, trust="cleaned")
        if files:
            for name in (memoryfiles.USER, memoryfiles.MEMORY):
                marker = f"# {name}\n"
                if marker in files:
                    part = files.split(marker, 1)[1]
                    next_marker = "\n\n# "
                    val = part.split(next_marker, 1)[0] if next_marker in part else part
                    val = val[:max_memory_chars]
                    if val.strip():
                        sections.append(f"{name}:\n{val}")
        if query.strip():
            docs_block, rules_block = cloud_memory.cleaned_hits(
                cfg,
                query,
                max_kb_hits,
                persona=effective_persona,
                seen_ids=seen_ids,
                max_bm25=max_bm25,
                include_rules=include_rules,
            )
            if docs_block:
                sections.append(docs_block)
            if rules_block:
                sections.append(rules_block)
    # none: directive only
    return "\n\n".join(sections)


def owner_memory_allowed(cfg: dict[str, Any], *, private: bool) -> bool:
    """May the owner's memory files enter this run? The same rule as build_owner_context.

    A private run never uses a hosted model (the runtime refuses one), so it may. Any other run
    may only when no hosted model is reachable, since a hosted fallback sees the whole history.
    """
    if private:
        return True
    try:
        return not hosted_reachable(cfg)
    except Exception:  # noqa: BLE001 - fail closed: treat as hosted if we cannot check
        return False
