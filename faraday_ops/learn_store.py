"""Store, rebuild and forget learned facts.

The sidecar ``learned.json`` is the source of truth.  ``save()`` merges
incoming facts (by lowercased text), writes the sidecar, rebuilds the
``USER.md`` marked block (bounded by ``TOKEN_LIMIT``), and persists each
fact into the Knowledge store with source ``learn:<provider>``.

``forget(provider)`` removes that provider from every fact's sources, drops
facts that end up with no sources, calls ``Knowledge.delete_documents_by_source``,
and rebuilds the block.

``load()`` reads the sidecar back into a list of ``Fact`` objects.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path

from . import memoryfiles
from .compact import estimate_tokens
from .knowledge import Knowledge
from .learn_clean import CATEGORIES, Fact

TOKEN_LIMIT = memoryfiles.TOKEN_LIMIT

START = "<!-- learned:start -->"
END = "<!-- learned:end -->"


def _sidecar_path(home: Path) -> Path:
    return home / "learned.json"


def _load_sidecar(home: Path) -> dict:
    path = _sidecar_path(home)
    if not path.exists():
        return {"facts": []}
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _save_sidecar(home: Path, data: dict) -> None:
    path = _sidecar_path(home)
    memoryfiles.write_private(path, json.dumps(data, indent=2, ensure_ascii=False))


# ------------------------------------------------------------------ #
#  load / save                                                         #
# ------------------------------------------------------------------ #

def load(home: Path) -> list[Fact]:
    """Read the sidecar and return a list of ``Fact`` objects."""
    data = _load_sidecar(home)
    facts: list[Fact] = []
    for entry in data.get("facts", []):
        facts.append(
            Fact(
                text=entry["text"],
                category=entry["category"],
                sources=tuple(entry["sources"]),
            )
        )
    return facts


def save(
    facts: Sequence[Fact], *, home: Path, kb: Knowledge
) -> dict:
    """Merge *facts* into the sidecar, rebuild USER.md, and persist to KB.

    Returns ``{"in_user_md": int, "overflow": int}``.
    """
    # Load existing sidecar so we merge across calls.
    data = _load_sidecar(home)
    merged: dict[str, Fact] = {}
    for entry in data.get("facts", []):
        merged[entry["text"].lower()] = Fact(
            text=entry["text"],
            category=entry["category"],
            sources=tuple(entry["sources"]),
        )

    # Merge incoming facts (union of sources, keep first-seen text casing).
    for fact in facts:
        key = fact.text.lower()
        if key in merged:
            existing = merged[key]
            merged[key] = Fact(
                text=existing.text,
                category=existing.category,
                sources=tuple(sorted(set(existing.sources) | set(fact.sources))),
            )
        else:
            merged[key] = Fact(
                text=fact.text,
                category=fact.category,
                sources=tuple(fact.sources),
            )

    # Write sidecar.
    _save_sidecar(home, {"facts": [f.__dict__ for f in merged.values()]})

    # Persist each fact to the Knowledge store once per source.
    for fact in merged.values():
        for provider in fact.sources:
            # One document per (provider, fact): forgetting a provider then deletes exactly its own.
            doc_id = f"learn:{provider}:" + hashlib.sha1(fact.text.encode()).hexdigest()[:12]
            kb.add_document(
                doc_id=doc_id,
                topic=fact.category,
                content=fact.text,
                persona_scope="both",
                source=f"learn:{provider}",
            )

    # Rebuild the USER.md block.
    return _rebuild_block(home, merged.values())


def forget(provider: str, *, home: Path, kb: Knowledge) -> dict:
    """Remove *provider* from every fact's sources; drop empty-source facts.

    Returns ``{"removed": int, "relabelled": int}``.
    """
    data = _load_sidecar(home)
    removed = 0
    relabelled = 0
    new_facts: list[dict] = []
    for entry in data.get("facts", []):
        sources = [s for s in entry["sources"] if s != provider]
        if not sources:
            removed += 1
        else:
            relabelled += 1
            new_facts.append({**entry, "sources": sources})

    # Persist the trimmed sidecar.
    _save_sidecar(home, {"facts": new_facts})

    # Delete from Knowledge store.
    kb.delete_documents_by_source(f"learn:{provider}")

    # Rebuild USER.md block from remaining facts.
    rebuilt = []
    for entry in new_facts:
        rebuilt.append(Fact(text=entry["text"], category=entry["category"], sources=tuple(entry["sources"])))
    _rebuild_block(home, rebuilt)

    return {"removed": removed, "relabelled": relabelled}


# ------------------------------------------------------------------ #
#  block rebuild                                                       #
# ------------------------------------------------------------------ #

def _rebuild_block(home: Path, facts: Sequence[Fact]) -> dict:
    """Rebuild the ``USER.md`` marked block from *facts*.

    Priority order: rules > avoid > workflow > tools > style.
    Ties keep insertion (review) order.  Facts are added one by one
    until the next would exceed ``TOKEN_LIMIT`` minus hand-written tokens.
    """
    user_path = Path(memoryfiles.path_for("USER.md", home=home))  # the file the agent reads
    try:
        existing = user_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        existing = ""

    # Measure hand-written text (outside the markers).
    start_idx = existing.find(START)
    end_idx = existing.find(END) + len(END)

    if start_idx != -1 and end_idx != 0:
        before = existing[:start_idx]
        after = existing[end_idx:]
        hand_tokens = estimate_tokens(before + after) if (before + after).strip() else 0
    else:
        before = existing
        after = ""
        hand_tokens = estimate_tokens(existing) if existing.strip() else 0  # estimate_tokens('') is 1

    # Sort by category priority, then insertion order.
    cat_order = {cat: i for i, cat in enumerate(CATEGORIES)}
    sorted_facts = sorted(
        facts,
        key=lambda f: cat_order.get(f.category, 99),  # sorted() is stable: ties keep review order
    )

    hand_tokens += estimate_tokens(START + "\n" + END) + 1  # the markers count too
    lines: list[str] = []
    overflow = 0
    for fact in sorted_facts:
        candidate = f"- {fact.text}"
        candidate_tokens = estimate_tokens(candidate) + 1  # newline
        if hand_tokens + candidate_tokens > TOKEN_LIMIT:
            overflow += 1
            continue
        lines.append(candidate)
        hand_tokens += candidate_tokens

    block_lines = [START] + lines + [END]
    block_text = "\n".join(block_lines) + "\n"

    if start_idx != -1 and end_idx != 0:
        new_body = before + block_text + after
    else:
        # Append the block at the end.
        if existing and not existing.endswith("\n"):
            existing += "\n"
        new_body = existing + block_text

    user_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    memoryfiles.write_private(user_path, new_body)

    return {"in_user_md": len(lines), "overflow": overflow}
