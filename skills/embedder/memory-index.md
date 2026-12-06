---
skill: memory-index
agent: embedder
tasks: [index_batch, retrieve_context]
tools: [sqlite_memory.memory_index, sqlite_memory.memory_search]
max_steps: 3
stop_when: "the batch is indexed, or each failure is reported per document"
escalate: architect
requires:
  - "mcp_servers/sqlite_memory.py"
---

# Index and retrieve

The embedder is a utility, not a chat agent. It converts text to vectors and
returns rows. It never interprets.

## Procedure — indexing

1. Take input only from the queue written by the daily refresh, after the
   `knowledge.db` snapshot (`faraday_ops.backup.snapshot`).
2. One document → one row in `memory_fts` and one vector, keyed by the same
   document id and carrying `persona_scope` (`nebula`, `sparky`, or both).
   `sqlite_memory.memory_index` does both writes; it reports `embedded: false`
   when the embedding service is down, and that is a result, not a success.
3. Set `persona_scope` conservatively. Anything containing infrastructure
   detail, shell output or ledger writes is `nebula` only.
4. Dimension must match the index. On mismatch, stop the whole batch and report;
   never pad, truncate or re-embed with another model.

## Procedure — retrieval

1. Return the stored row plus its source path, timestamp and score.
2. Filter by the caller's persona before ranking. Sparky never receives a
   `nebula`-scoped row, however well it matches.
3. Do not summarise, merge or paraphrase results. The caller does that.

## Refusals

* No embedding of photos, uploaded customer files, or anything under the media
  airlock (SOUL).
* No writing `verification_logs`; that table belongs to the verifier gate.
* No semantic conclusion of any kind — "this means" is not a retrieval output.
