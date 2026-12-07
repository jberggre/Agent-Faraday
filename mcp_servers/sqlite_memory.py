#!/usr/bin/env python3
"""Faraday knowledge base — FTS5 retrieval, optional vectors, verification history.

    python mcp_servers/sqlite_memory.py          # stdio MCP server
    python mcp_servers/sqlite_memory.py --self-test

This is the server the build spec calls `sqlite_memory.py` (section 2) and the
one `skills/embedder/memory-index.md` was written against. It is a thin wrapper:
the schema, the persona filter and the fail-closed vector rules live in
`faraday_ops.knowledge`, so they are testable without the MCP SDK.

Two things this server will not do:

* **Guess an embedding.** No vector is stored unless an embedding is supplied by
  the caller. A document indexed without one is reported `embedded: false`, not
  silently given a zero vector that would rank against everything.
* **Rank without a model.** If `sqlite-vec` is not loaded, vector search refuses
  with a reason and points at keyword search, rather than returning rows that
  look similar because they were returned.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from faraday_ops.embed import EmbedError, embed
from faraday_ops.knowledge import (
    rule_categories,
    Knowledge,
    KnowledgeError,
    resolve_db_path,
)


def _knowledge() -> Knowledge:
    return Knowledge()


# --------------------------------------------------------------------------
# Tool bodies
# --------------------------------------------------------------------------
def memory_search(query: str, persona: str = "nebula", limit: int = 10) -> dict[str, Any]:
    """Keyword retrieval over indexed documents, persona-filtered before ranking."""
    try:
        with _knowledge() as knowledge:
            rows = knowledge.search_documents(query, persona=persona, limit=limit)
    except KnowledgeError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "persona": persona, "count": len(rows), "results": rows}


def memory_index(
    doc_id: str,
    topic: str,
    content: str,
    persona_scope: str = "nebula",
    source: str = "",
    embed_text: bool = True,
) -> dict[str, Any]:
    """Index one document: one FTS row and, when the embedder answers, one vector."""
    try:
        with _knowledge() as knowledge:
            vector: list[float] | None = None
            embed_error: str | None = None
            if embed_text and not knowledge.vector_enabled:
                embed_error = "sqlite-vec is not loaded; indexed for keyword search only"
            elif embed_text:
                try:
                    vector = embed(content)
                except EmbedError as exc:
                    embed_error = str(exc)
            result = knowledge.add_document(
                doc_id,
                topic,
                content,
                persona_scope=persona_scope,
                source=source,
                embedding=vector,
            )
    except KnowledgeError as exc:
        return {"ok": False, "error": str(exc)}
    if embed_error:
        result["embed_error"] = embed_error
    return {"ok": True, **result}


def memory_get(doc_id: str) -> dict[str, Any]:
    """One document by id, source included. Nothing is paraphrased."""
    try:
        with _knowledge() as knowledge:
            document = knowledge.get_document(doc_id)
    except KnowledgeError as exc:
        return {"ok": False, "error": str(exc)}
    if document is None:
        return {"ok": False, "error": f"no document with id {doc_id!r}"}
    return {"ok": True, "document": document}


def rules_search(query: str, limit: int = 10, category: str | None = None) -> dict[str, Any]:
    """Search the preventative rules written by the weekly reflection."""
    try:
        with _knowledge() as knowledge:
            rows = knowledge.search_rules(query, limit=limit, category=category)
    except KnowledgeError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "count": len(rows), "results": rows}


def rules_similar(text: str, limit: int = 5) -> dict[str, Any]:
    """Vector search over rules. Refuses when no embeddings exist on this node."""
    try:
        vector = embed(text)
    except EmbedError as exc:
        return {"ok": False, "error": f"cannot embed the query: {exc}"}
    try:
        with _knowledge() as knowledge:
            rows = knowledge.similar_rules(vector, limit=limit)
    except KnowledgeError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "count": len(rows), "results": rows}


def memory_entity(
    entity_id: str, kind: str = "", label: str = "", metadata: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Register one thing by stable id (`product:widget`, `decision:d-012`)."""
    try:
        with _knowledge() as knowledge:
            result = knowledge.upsert_entity(
                entity_id, kind=kind or None, label=label, metadata=metadata
            )
    except KnowledgeError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, **result}


def memory_link(from_id: str, relation: str, to_id: str, note: str = "") -> dict[str, Any]:
    """Connect two registered entities, e.g. a job `produced` an item."""
    try:
        with _knowledge() as knowledge:
            result = knowledge.link(from_id, relation, to_id, note=note)
    except KnowledgeError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, **result}


def memory_links(
    entity_id: str, direction: str = "both", relation: str | None = None, limit: int = 50
) -> dict[str, Any]:
    """Every edge touching one entity, with labels on both ends."""
    try:
        with _knowledge() as knowledge:
            rows = knowledge.links(
                entity_id, direction=direction, relation=relation, limit=limit
            )
    except KnowledgeError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "entity_id": entity_id, "count": len(rows), "links": rows}


def memory_entities(kind: str | None = None, limit: int = 50) -> dict[str, Any]:
    """Registered entities, newest first, optionally one kind."""
    try:
        with _knowledge() as knowledge:
            rows = knowledge.list_entities(kind=kind or None, limit=limit)
    except KnowledgeError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "count": len(rows), "entities": rows}


def memory_stats() -> dict[str, Any]:
    """What is actually in the file, including whether vectors are available."""
    try:
        with _knowledge() as knowledge:
            stats = knowledge.stats()
    except KnowledgeError as exc:
        return {"ok": False, "error": str(exc)}
    stats["categories"] = list(rule_categories())
    return {"ok": True, "stats": stats}


def verify_failures(since_hours: int = 168, limit: int = 60) -> dict[str, Any]:
    """Failed verification attempts in the window — the reflection's input."""
    from datetime import UTC, datetime, timedelta

    since = (datetime.now(UTC) - timedelta(hours=max(1, int(since_hours)))).isoformat()
    try:
        with _knowledge() as knowledge:
            rows = knowledge.recent_failures(since_iso=since, limit=limit)
    except KnowledgeError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "since": since, "count": len(rows), "failures": rows}


TOOLS = {
    "sqlite_memory.memory_search": memory_search,
    "sqlite_memory.memory_index": memory_index,
    "sqlite_memory.memory_get": memory_get,
    "sqlite_memory.memory_entity": memory_entity,
    "sqlite_memory.memory_link": memory_link,
    "sqlite_memory.memory_links": memory_links,
    "sqlite_memory.memory_entities": memory_entities,
    "sqlite_memory.rules_search": rules_search,
    "sqlite_memory.rules_similar": rules_similar,
    "sqlite_memory.memory_stats": memory_stats,
    "sqlite_memory.verify_failures": verify_failures,
}


# --------------------------------------------------------------------------
# MCP wiring
# --------------------------------------------------------------------------
def _server_class():
    try:
        from mcp.server.mcpserver import MCPServer

        return MCPServer
    except ImportError:  # mcp < 2
        from mcp.server.fastmcp import FastMCP

        return FastMCP


def build_server():  # pragma: no cover - requires the mcp SDK
    server = _server_class()("faraday-sqlite-memory")

    @server.tool()
    def memory_search_tool(query: str, persona: str = "nebula", limit: int = 10) -> str:
        """Keyword search over indexed documents, filtered to the caller's persona."""
        return json.dumps(memory_search(query, persona, limit), indent=2)

    @server.tool()
    def memory_index_tool(
        doc_id: str,
        topic: str,
        content: str,
        persona_scope: str = "nebula",
        source: str = "",
    ) -> str:
        """Index one document. Stores a vector only if the embedder answers."""
        return json.dumps(
            memory_index(doc_id, topic, content, persona_scope, source), indent=2
        )

    @server.tool()
    def memory_get_tool(doc_id: str) -> str:
        """One stored document, verbatim, with its source."""
        return json.dumps(memory_get(doc_id), indent=2)

    @server.tool()
    def memory_entity_tool(
        entity_id: str, kind: str = "", label: str = ""
    ) -> str:
        """Register a stable id so it can be linked and joined."""
        return json.dumps(memory_entity(entity_id, kind, label), indent=2)

    @server.tool()
    def memory_link_tool(from_id: str, relation: str, to_id: str, note: str = "") -> str:
        """Connect two registered entities. A typo is refused, not stored."""
        return json.dumps(memory_link(from_id, relation, to_id, note), indent=2)

    @server.tool()
    def memory_links_tool(
        entity_id: str, direction: str = "both", relation: str | None = None
    ) -> str:
        """Edges touching one entity, in/out/both, with labels."""
        return json.dumps(memory_links(entity_id, direction, relation), indent=2)

    @server.tool()
    def memory_entities_tool(kind: str | None = None, limit: int = 50) -> str:
        """Registered entities, newest first."""
        return json.dumps(memory_entities(kind, limit), indent=2)

    @server.tool()
    def rules_search_tool(query: str, limit: int = 10, category: str | None = None) -> str:
        """Search the preventative rules the weekly reflection learned."""
        return json.dumps(rules_search(query, limit, category), indent=2)

    @server.tool()
    def rules_similar_tool(text: str, limit: int = 5) -> str:
        """Vector search over rules; refuses when sqlite-vec is unavailable."""
        return json.dumps(rules_similar(text, limit), indent=2)

    @server.tool()
    def memory_stats_tool() -> str:
        """Row counts, index dimension and whether vector search is available."""
        return json.dumps(memory_stats(), indent=2)

    @server.tool()
    def verify_failures_tool(since_hours: int = 168, limit: int = 60) -> str:
        """Failed verification attempts in the window."""
        return json.dumps(verify_failures(since_hours, limit), indent=2)

    return server


def main() -> int:  # pragma: no cover - entry point
    if len(sys.argv) > 1 and sys.argv[1] == "--self-test":
        payload = {"db": str(resolve_db_path()), "stats": memory_stats()}
        print(json.dumps(payload, indent=2))
        return 0 if payload["stats"].get("ok") else 1
    build_server().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
