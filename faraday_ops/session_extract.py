"""End-of-session durable fact and decision extraction into knowledge.db."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import context_glue, embed as embed_mod, gpu as gpu_mod, paths
from .knowledge import Knowledge, KnowledgeError, database_path

DEFAULT_MODEL = "gemma4:12b"
MAX_FACTS_PER_SESSION = 5
MAX_TRANSCRIPT_CHARS = 6000
VALID_KINDS = frozenset({"decision", "preference", "fact"})

_EXTRACTION_PROMPT = (
    "Extract up to 5 durable facts, owner preferences, or architectural decisions "
    "from this session transcript that would still matter next week. Ignore "
    "transient debugging output, file listings, or social chatter.\n"
    'Return strict JSON: {"facts": [{"topic": str, "content": str, '
    '"kind": "decision"|"preference"|"fact", "entity": str}]}. '
    'If nothing durable occurred, return {"facts": []}.\n\nTranscript:\n'
)


def is_extractable_session(messages: Sequence[dict[str, Any]]) -> bool:
    """True when the transcript has substantive user + assistant turns worth extracting."""
    user_texts = [
        str(m.get("content") or "").strip()
        for m in messages
        if str(m.get("role") or "") == "user"
    ]
    assistant_texts = [
        str(m.get("content") or "").strip()
        for m in messages
        if str(m.get("role") or "") == "assistant"
    ]
    if not any(t and not context_glue.is_trivial_query(t) for t in user_texts):
        return False
    total_assistant = sum(len(t) for t in assistant_texts)
    return total_assistant >= 40


def _format_transcript(messages: Sequence[dict[str, Any]]) -> str:
    lines: list[str] = []
    used = 0
    for msg in messages:
        role = str(msg.get("role") or "").strip().lower()
        if role not in ("user", "assistant"):
            continue
        content = " ".join(str(msg.get("content") or "").split())
        if not content:
            continue
        line = f"{role}: {content[:1200]}"
        if used + len(line) > MAX_TRANSCRIPT_CHARS:
            break
        lines.append(line)
        used += len(line)
    return "\n".join(lines)


def _parse_facts_json(raw_text: str, *, strict: bool = False) -> list[dict[str, str]] | None:
    """The facts in a model reply. With strict, a reply that is not a readable facts object is None."""
    unreadable: list[dict[str, str]] | None = None if strict else []
    text = (raw_text or "").strip()
    if not text:
        return unreadable
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return unreadable
    try:
        parsed = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return unreadable
    rows = parsed.get("facts") if isinstance(parsed, dict) else None
    if not isinstance(rows, list):
        return unreadable
    cleaned: list[dict[str, str]] = []
    for item in rows[:MAX_FACTS_PER_SESSION]:
        if not isinstance(item, dict):
            continue
        topic = " ".join(str(item.get("topic") or "").split())[:80]
        content = " ".join(str(item.get("content") or "").split())[:400]
        kind = str(item.get("kind") or "fact").strip().lower()
        if kind not in VALID_KINDS:
            kind = "fact"
        entity = re.sub(r"[^a-zA-Z0-9._:-]+", "-", str(item.get("entity") or "").strip()).strip("-")[:80]
        if topic and content:
            cleaned.append(
                {"topic": topic, "content": content, "kind": kind, "entity": entity}
            )
    return cleaned


def _ollama_generate(
    cfg: dict[str, Any],
    model: str,
    prompt: str,
    timeout: float = 60.0,
    *,
    json_mode: bool = True,
    num_predict: int = 1024,
) -> str:
    host = str(config_mod.get(cfg, "models", "local_ollama_host", default="http://127.0.0.1:11434")).rstrip("/")
    gpu_mod.prepare_provider_vram(cfg, "ollama")
    payload: dict[str, Any] = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "think": False,
        "options": {"temperature": 0.1, "num_predict": num_predict},
    }
    if json_mode:
        payload["format"] = "json"
    req = urllib.request.Request(
        f"{host}/api/generate",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return str(body.get("response") or "")


def extract_facts(
    cfg: dict[str, Any],
    messages: Sequence[dict[str, Any]],
    *,
    client: Callable[[str, str], str] | None = None,
    model: str | None = None,
    strict: bool = False,
) -> list[dict[str, str]] | None:
    """Ask the fast local model to distill durable facts/decisions from a transcript.

    With strict, a reply that could not be read returns None, so the caller can try again later.
    """
    if not is_extractable_session(messages):
        return []
    transcript = _format_transcript(messages)
    if not transcript:
        return []
    chosen_model = str(
        model
        or config_mod.get(cfg, "models", "roster", "dispatcher", "model", default=DEFAULT_MODEL)
        or DEFAULT_MODEL
    )
    prompt = _EXTRACTION_PROMPT + transcript
    raw = client(chosen_model, prompt) if client is not None else _ollama_generate(cfg, chosen_model, prompt)
    return _parse_facts_json(raw, strict=strict)


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", (text or "").strip().lower()).strip(".-_")
    return slug[:60] or "note"


def persist_facts(
    kb: Knowledge,
    facts: Sequence[dict[str, str]],
    *,
    session_id: str,
    persona_scope: str = "nebula",
    embed_fn: Callable[[str], Sequence[float]] | None = None,
) -> dict[str, Any]:
    """Write extracted durable facts into memory_docs (and decision entities)."""
    existing_norm = {
        " ".join(str(r["content"] or "").casefold().split())
        for r in kb.conn.execute("SELECT content FROM memory_fts").fetchall()
    }
    written: list[str] = []
    skipped = 0
    entities_upserted: list[str] = []

    for idx, fact in enumerate(facts):
        content = str(fact.get("content") or "").strip()
        topic = str(fact.get("topic") or "").strip()
        kind = str(fact.get("kind") or "fact").strip().lower()
        norm = " ".join(content.casefold().split())
        if not content or norm in existing_norm:
            skipped += 1
            continue
        digest = hashlib.sha256(f"{session_id}:{idx}:{norm}".encode()).hexdigest()[:12]
        doc_id = f"session-{_slug(session_id)[:24]}-{digest}"
        vec: Sequence[float] | None = None
        if embed_fn is not None:
            try:
                vec = embed_fn(f"{topic}: {content}")
            except Exception:  # noqa: BLE001 - degrade gracefully to FTS-only if embedder fails
                vec = None
        kb.add_document(
            doc_id,
            topic,
            content,
            persona_scope=persona_scope,
            source="session_extract",
            embedding=vec,
        )
        existing_norm.add(norm)
        written.append(doc_id)
        if kind == "decision":
            eid = f"decision:{_slug(fact.get('entity') or topic)}"
            try:
                kb.upsert_entity(eid, label=topic, metadata={"session_id": session_id, "doc_id": doc_id})
                entities_upserted.append(eid)
            except KnowledgeError:
                pass

    return {"written": written, "skipped": skipped, "entities": entities_upserted}


def _ensure_extracted_table(kb: Knowledge) -> None:
    kb.conn.execute(
        """
        CREATE TABLE IF NOT EXISTS extracted_sessions (
            run_id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            facts_written INTEGER NOT NULL DEFAULT 0,
            extracted_at TEXT NOT NULL
        )
        """
    )
    kb.conn.execute(
        "CREATE TABLE IF NOT EXISTS extract_attempts (run_id TEXT PRIMARY KEY, attempts INTEGER NOT NULL)"
    )


MAX_ATTEMPTS = 3  # a run whose reply cannot be read or stored is tried this many times, then given up


def _failed_attempt(kb: Knowledge, row: sqlite3.Row) -> bool:
    """Count a failed try; after MAX_ATTEMPTS record the run as done with 0 facts. True when given up."""
    run_id = str(row["id"])
    kb.conn.execute(
        "INSERT INTO extract_attempts (run_id, attempts) VALUES (?, 1) "
        "ON CONFLICT(run_id) DO UPDATE SET attempts = attempts + 1",
        (run_id,),
    )
    attempts = int(kb.conn.execute("SELECT attempts FROM extract_attempts WHERE run_id = ?", (run_id,)).fetchone()[0])
    gave_up = attempts >= MAX_ATTEMPTS
    if gave_up:
        kb.conn.execute(
            "INSERT OR REPLACE INTO extracted_sessions (run_id, session_id, facts_written, extracted_at) "
            "VALUES (?, ?, 0, ?)",
            (run_id, str(row["session_id"] or ""), datetime.now(UTC).isoformat()),
        )
    kb.conn.commit()
    return gave_up


def _messages_for_run(conn: sqlite3.Connection, row: sqlite3.Row) -> list[dict[str, str]]:
    prompt = str(row["prompt"] or "").strip()
    events = conn.execute(
        "SELECT data FROM run_events WHERE run_id = ? AND kind = 'run.done' ORDER BY seq DESC LIMIT 1",
        (row["id"],),
    ).fetchall()
    assistant = ""
    if events:
        try:
            data = json.loads(events[0]["data"] or "{}")
            assistant = str(data.get("text") or data.get("summary") or "").strip()
        except json.JSONDecodeError:
            assistant = ""
    msgs: list[dict[str, str]] = []
    if prompt:
        msgs.append({"role": "user", "content": prompt})
    if assistant:
        msgs.append({"role": "assistant", "content": assistant})
    return msgs


def _default_embed_fn(cfg: dict[str, Any]) -> Callable[[str], list[float] | None]:
    """Return a fail-safe Ollama embedding function for extracted memories."""
    model = str(
        config_mod.get(cfg, "storage", "embedding_model", default=embed_mod.DEFAULT_MODEL)
        or embed_mod.DEFAULT_MODEL
    )
    host = str(
        config_mod.get(cfg, "models", "local_ollama_host", default=embed_mod.DEFAULT_HOST)
        or embed_mod.DEFAULT_HOST
    )

    def _embed(text: str) -> list[float] | None:
        try:
            return embed_mod.embed(text, model=model, host=host)
        except embed_mod.EmbedError:
            return None

    return _embed


def extract_completed_sessions(
    cfg: dict[str, Any],
    *,
    workbench_db: str | Path | None = None,
    knowledge_db: str | Path | None = None,
    max_sessions: int = 5,
    client: Callable[[str, str], str] | None = None,
    embed_fn: Callable[[str], Sequence[float] | None] | None = None,
    use_embeddings: bool | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Scan succeeded workbench runs not yet extracted and persist durable facts."""
    wb_path = Path(workbench_db).expanduser() if workbench_db else paths.workbench_db()
    kb_path = Path(knowledge_db).expanduser() if knowledge_db else database_path()
    if not wb_path.is_file():
        return {"ok": True, "processed": 0, "written": 0, "reason": "no workbench.db"}

    should_embed = (client is None) if use_embeddings is None else bool(use_embeddings)
    effective_embed_fn = embed_fn if embed_fn is not None else (_default_embed_fn(cfg) if should_embed else None)

    processed = 0
    total_written = 0
    details: list[dict[str, Any]] = []

    with Knowledge(kb_path, load_vector=effective_embed_fn is not None) as kb:
        _ensure_extracted_table(kb)
        already = {
            str(r["run_id"])
            for r in kb.conn.execute("SELECT run_id FROM extracted_sessions").fetchall()
        }
        # Newest first, but every run not yet extracted is reachable, not only the newest few.
        with sqlite3.connect(wb_path) as wb_conn:
            wb_conn.row_factory = sqlite3.Row
            runs = wb_conn.execute(
                "SELECT id, session_id, prompt, updated_at FROM runs "
                "WHERE status = 'succeeded' ORDER BY updated_at DESC"
            ).fetchall()
            pending = [row for row in runs if str(row["id"]) not in already][: max(1, int(max_sessions))]
            candidates = [(row, _messages_for_run(wb_conn, row)) for row in pending]

        extracted_batch: list[tuple[sqlite3.Row, list[dict[str, str]]]] = []
        for row, messages in candidates:
            run_id = str(row["id"])
            facts = extract_facts(cfg, messages, client=client, strict=True)
            if dry_run:
                details.append({"run_id": run_id, "facts": facts or [], "dry_run": True})
                processed += 1
                continue
            if facts is None:
                gave_up = _failed_attempt(kb, row)
                details.append({"run_id": run_id, "error": "the model's reply could not be read", "gave_up": gave_up})
                continue
            extracted_batch.append((row, facts))

        if not dry_run:
            # Persist and embed after all LLM extraction calls finish so Ollama
            # does not oscillate between the chat model and the embedder.
            for row, facts in extracted_batch:
                run_id = str(row["id"])
                try:
                    res = persist_facts(
                        kb,
                        facts,
                        session_id=str(row["session_id"] or run_id),
                        embed_fn=effective_embed_fn if kb.vector_enabled else None,
                    )
                except KnowledgeError as exc:
                    gave_up = _failed_attempt(kb, row)
                    details.append({"run_id": run_id, "error": str(exc)[:300], "gave_up": gave_up})
                    continue
                kb.conn.execute(
                    "INSERT OR REPLACE INTO extracted_sessions (run_id, session_id, facts_written, extracted_at) "
                    "VALUES (?, ?, ?, ?)",
                    (run_id, str(row["session_id"] or ""), len(res["written"]), datetime.now(UTC).isoformat()),
                )
                kb.conn.commit()
                processed += 1
                total_written += len(res["written"])
                details.append({"run_id": run_id, **res})

    return {"ok": True, "processed": processed, "written": total_written, "details": details}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract durable facts from completed workbench sessions.")
    parser.add_argument("--max-sessions", type=int, default=5)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    cfg = config_mod.load()
    result = extract_completed_sessions(cfg, max_sessions=args.max_sessions, dry_run=args.dry_run)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
