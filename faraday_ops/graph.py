"""Best-effort writes to the entity/link graph.

The graph is connective tissue, not a dependency. If `knowledge.db` is missing,
locked, or was never created, an order sync must still finish and say what did not
connect - so every call here records its failure in `report.errors` and returns
`None`/`False` instead of raising. Callers surface that report rather than
pretending the graph kept up.
"""
from __future__ import annotations

import contextlib
import logging
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Self

from .knowledge import Knowledge, KnowledgeError
from .knowledge import entity_id as make_entity_id

log = logging.getLogger(__name__)

PRICE_RE = re.compile(r"\$\s*(\d+(?:\.\d{1,2})?)")
BARE_PRICE_RE = re.compile(r"\s*(\d+(?:\.\d{1,2})?)\s*")


def slugify(text: str, *, fallback: str = "unknown") -> str:
    """`Duck Soap Dish (v2)` -> `duck-soap-dish-v2`; never empty."""
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return slug[:120] or fallback


def price_cents(text: str | None) -> int | None:
    """`$45`, `$1,250.00`, `45.50` -> cents. None when there is no price.

    The shop's `estimate` column is free text a human typed, so this is a
    best-effort read, not a parser: a value it cannot find stays unknown.
    """
    cleaned = (text or "").replace(",", "")
    # A `$` amount wins; a bare number counts only when it is the whole text, so
    # "Ready in 3 days, $45" is $45 and "ready in 3 days" has no price.
    match = PRICE_RE.search(cleaned) or BARE_PRICE_RE.fullmatch(cleaned)
    if not match:
        return None
    return round(float(match.group(1)) * 100)


@dataclass
class GraphReport:
    """What was written, and what refused to be."""

    entities: int = 0
    links: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"entities": self.entities, "links": self.links, "errors": self.errors}

    def __str__(self) -> str:
        if self.errors:
            return f"{self.entities} entities, {self.links} links, {len(self.errors)} errors"
        return f"{self.entities} entities, {self.links} links"


class Graph:
    """A knowledge connection whose failures are reported, never raised."""

    def __init__(self, path: str | Path | None = None) -> None:
        self._kb: Knowledge | None = None
        self.report = GraphReport()
        try:
            self._kb = Knowledge(path)
        except (KnowledgeError, sqlite3.Error, OSError) as exc:
            self.report.errors.append(f"graph unavailable: {exc}")
            log.warning("graph unavailable: %s", exc)

    @property
    def available(self) -> bool:
        return self._kb is not None

    @property
    def knowledge(self) -> Knowledge | None:
        return self._kb

    def close(self) -> None:
        if self._kb is not None:
            self._kb.close()
            self._kb = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _fail(self, what: str, exc: Exception) -> None:
        self.report.errors.append(f"{what}: {exc}")
        log.warning("graph write failed (%s): %s", what, exc)

    def entity(
        self,
        kind: str,
        local_id: str | int,
        *,
        label: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> str | None:
        """Register one thing; returns its id, or None if it could not be written."""
        if self._kb is None:
            return None
        try:
            eid = make_entity_id(kind, local_id)
            self._kb.upsert_entity(eid, label=label, metadata=metadata)
        except (KnowledgeError, sqlite3.Error) as exc:
            self._fail(f"entity {kind}:{local_id}", exc)
            return None
        self.report.entities += 1
        return eid

    def link(self, from_id: str, relation: str, to_id: str, *, note: str = "") -> bool:
        if self._kb is None:
            return False
        try:
            self._kb.link(from_id, relation, to_id, note=note)
        except (KnowledgeError, sqlite3.Error) as exc:
            self._fail(f"link {from_id} {relation} {to_id}", exc)
            return False
        self.report.links += 1
        return True

    def get(self, entity_id: str) -> dict[str, Any] | None:
        if self._kb is None:
            return None
        try:
            return self._kb.get_entity(entity_id)
        except (KnowledgeError, sqlite3.Error) as exc:
            self._fail(f"read {entity_id}", exc)
            return None

    def list(self, kind: str | None = None, *, limit: int = 500) -> list[dict[str, Any]]:
        if self._kb is None:
            return []
        try:
            return self._kb.list_entities(kind=kind, limit=limit)
        except (KnowledgeError, sqlite3.Error) as exc:
            self._fail(f"list {kind or 'all'}", exc)
            return []

    def links(self, entity_id: str, *, direction: str = "both", limit: int = 200) -> list[dict]:
        if self._kb is None:
            return []
        with contextlib.suppress(KnowledgeError, sqlite3.Error):
            return self._kb.links(entity_id, direction=direction, limit=limit)
        return []

    def links_by_relation(self, relation: str, *, limit: int = 5000) -> list[dict[str, Any]]:
        if self._kb is None:
            return []
        try:
            return self._kb.links_by_relation(relation, limit=limit)
        except (KnowledgeError, sqlite3.Error) as exc:
            self._fail(f"links {relation}", exc)
            return []
