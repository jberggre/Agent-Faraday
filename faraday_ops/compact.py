"""Context compaction with a protected head and tail.

A long session dies in the same way every time: a few tool outputs grow past the
window, the model's own goal disappears from the top, and the reply starts
answering a question nobody asked. Trimming the oldest messages first is what
turns a goal into a mystery.

The order here is deliberate:

1. drop bulky **tool output** before any conversation, largest first;
2. protect the first `keep_head` messages (system and goal) and the last
   `keep_tail` turns unchanged, always;
3. summarise the remaining middle into one lineage message when a summariser is
   available, and drop the oldest middle messages when it is not;
4. record one row in `knowledge.db` so `/memory` can find the summary later.

Local thresholds are the roster's own measurements, not a guess: 16k for the
14B architect (91 % GPU there, 39 % at 64k) and 64k for the 12B and the MoE
builder. `budget_for(agent)` reads those numbers from `config.yaml`.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from . import config as config_mod
from . import journal as journal_mod
from . import knowledge as knowledge_mod
from . import paths

CHARS_PER_TOKEN = 4
DEFAULT_BUDGET = 16_384
MIN_SUMMARY_CHARS = 80
LINEAGE_LOG = "compaction.jsonl"


IMAGE_TOKENS = 1000


def estimate_tokens(text: str) -> int:
    """A deliberately cheap estimate: four characters per token.

    It over-estimates code and under-estimates CJK, so the budget keeps a margin
    rather than pretending to be a tokenizer.
    """
    return max(1, (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN)


def message_tokens(message: dict[str, Any]) -> int:
    content = message.get("content")
    text = content if isinstance(content, str) else json.dumps(content, default=str)
    tokens = estimate_tokens(str(message.get("role") or "")) + estimate_tokens(text)
    # An image costs a fixed amount of context whatever its bytes; its base64
    # must not be counted as text (or the fitter would drop it for its size).
    tokens += IMAGE_TOKENS * len(message.get("images") or [])
    calls = message.get("tool_calls")
    if calls:
        # A write's whole file rides in the call's arguments; it is context too.
        tokens += estimate_tokens(json.dumps(calls, default=str))
    return tokens


def total_tokens(messages: Sequence[dict[str, Any]]) -> int:
    return sum(message_tokens(message) for message in messages)


def budget_for(cfg: dict[str, Any], agent: str) -> int:
    """The agent's configured context window, in tokens."""
    value = config_mod.get(cfg, "models", "roster", agent, "context_tokens", default=DEFAULT_BUDGET)
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return DEFAULT_BUDGET
    return parsed if parsed > 0 else DEFAULT_BUDGET


def _is_tool(message: dict[str, Any]) -> bool:
    kind = str(message.get("kind") or "").lower()
    if kind in ("tool", "tool_result", "tool-output"):
        return True
    return str(message.get("role") or "").lower() in ("tool", "function")


def plan(
    messages: Sequence[dict[str, Any]],
    budget: int,
    *,
    keep_head: int = 2,
    keep_tail: int = 4,
) -> dict[str, Any]:
    """What would be dropped, what kept, and whether the goal survives."""
    if budget <= 0:
        raise ValueError("budget must be positive")
    if keep_head < 1:
        raise ValueError("keep_head must keep at least the goal message")
    head = list(messages[:keep_head])
    tail = list(messages[-keep_tail:]) if len(messages) > keep_head else []
    middle = list(messages[keep_head : len(messages) - len(tail)]) if tail else []
    used = total_tokens(head) + total_tokens(tail)
    if total_tokens(messages) <= budget:
        return {
            "ok": True,
            "needed": False,
            "head": len(head),
            "middle": len(middle),
            "tail": len(tail),
            "tokens": total_tokens(messages),
            "budget": budget,
        }
    tool_indexes = sorted(
        (index for index, message in enumerate(middle) if _is_tool(message)),
        key=lambda index: message_tokens(middle[index]),
        reverse=True,
    )
    remaining = {index: message for index, message in enumerate(middle)}
    droppable: list[int] = []
    for index in tool_indexes:
        if used + total_tokens(list(remaining.values())) <= budget:
            break
        remaining.pop(index, None)
        droppable.append(index)
    return {
        "ok": True,
        "needed": True,
        "head": len(head),
        "middle": len(middle),
        "tail": len(tail),
        "tokens": total_tokens(messages),
        "budget": budget,
        "droppable_tools": [middle[index] for index in sorted(droppable)],
        "over_budget": used + total_tokens(list(remaining.values())) > budget,
    }


def _prune_tool(message: dict[str, Any], limit: int = 240) -> tuple[dict[str, Any], bool]:
    content = message.get("content")
    body = content if isinstance(content, str) else json.dumps(content, default=str)
    if len(body) <= limit:
        return message, False
    stub = dict(message)
    stub["content"] = f"[tool output pruned: {len(body)} chars; re-run the command if you need it]"
    stub.setdefault("kind", "tool")
    return stub, True


def compact(
    messages: Sequence[dict[str, Any]],
    budget: int,
    *,
    summarise: Callable[[list[dict[str, Any]]], str] | None = None,
    keep_head: int = 2,
    keep_tail: int = 4,
) -> dict[str, Any]:
    """Return the compacted conversation plus what happened to it.

    Tool output is pruned before any message is dropped, and the head is never a
    candidate: the goal statement has to survive every compaction.
    """
    if budget <= 0:
        raise ValueError("budget must be positive")
    original = total_tokens(messages)
    if original <= budget:
        return {
            "ok": True,
            "compacted": False,
            "messages": list(messages),
            "tokens_before": original,
            "tokens_after": original,
            "pruned": 0,
            "dropped": 0,
            "summary": "",
            "goal_preserved": True,
        }
    if keep_head < 1 or len(messages) <= keep_head:
        raise ValueError("not enough messages to compact with a protected head")
    head = list(messages[:keep_head])
    tail_count = min(keep_tail, max(0, len(messages) - keep_head))
    tail = list(messages[len(messages) - tail_count :]) if tail_count else []
    middle = list(messages[keep_head : len(messages) - tail_count]) if tail_count else []

    pruned = 0
    movable = middle + tail
    order = sorted(
        (index for index, message in enumerate(movable) if _is_tool(message)),
        key=lambda index: message_tokens(movable[index]),
        reverse=True,
    )
    for index in order:
        if total_tokens(head + movable) <= budget:
            break
        replacement, changed = _prune_tool(movable[index])
        if changed:
            movable[index] = replacement
            pruned += 1
    middle, tail = movable[: len(middle)], movable[len(middle) :]

    summary = ""
    kept = list(middle)
    if total_tokens(head + kept + tail) > budget:
        if summarise is not None and kept:
            try:
                summary = str(summarise(kept) or "").strip()
            except Exception:  # noqa: BLE001 - a failed summary is a dropped middle
                summary = ""
        if summary and len(summary) >= MIN_SUMMARY_CHARS:
            kept = [
                {
                    "role": "user",
                    "kind": "summary",
                    "content": "Summary of earlier turns (the full text is in knowledge.db):\n"
                    + summary,
                }
            ]
        else:
            summary = ""
            while kept and total_tokens(head + kept + tail) > budget:
                kept.pop(0)

    compacted = head + kept + tail
    tokens_after = total_tokens(compacted)
    return {
        "ok": True,
        "compacted": tokens_after < original,
        "messages": compacted,
        "tokens_before": original,
        "tokens_after": tokens_after,
        "pruned": pruned,
        "dropped": pruned + (len(middle) - len(kept)),
        "summary": summary,
        "goal_preserved": bool(compacted) and compacted[0] == head[0],
        "budget": budget,
    }

def summariser_route(cfg: dict[str, Any]) -> str:
    """The first eligible provider allowed to read a raw transcript, or "".

    The middle of a session holds file contents, tool output and anything the
    owner pasted, and it embeds untrusted text. It goes to a local provider by
    default. `compaction.allow_cloud: true` also admits read-only cloud
    providers. A provider that can write files never summarises: the prompt is
    a prompt-injection path to edits.
    """
    from . import offload as offload_mod
    from . import router as router_mod

    allow_cloud = bool(config_mod.get(cfg, "compaction", "allow_cloud", default=False))
    configured = offload_mod.providers(cfg)
    for name in router_mod.plan(cfg, need=("text",))["order"]:
        candidate = configured.get(name)
        if candidate is None or not candidate.read_only:
            continue
        if "local" in router_mod.capabilities(candidate) or allow_cloud:
            return name
    return ""


def summarise_with(
    cfg: dict[str, Any],
    *,
    provider: str | None = None,
    runner: Callable[[str], dict[str, Any]] | None = None,
) -> Callable[[list[dict[str, Any]]], str]:
    """A summariser on a local (or opted-in read-only) route, or an injected one."""
    from . import offload as offload_mod

    def call(messages: list[dict[str, Any]]) -> str:
        body = "\n\n".join(
            f"[{message.get('role')}] {message.get('content')}" for message in messages
        )
        prompt = (
            "Summarise the middle of this agent session for another agent that must "
            "continue the work. Keep decisions, file paths, measured numbers and open "
            "questions. Drop pleasantries and repeated tool output.\n\n" + body
        )
        name = provider or summariser_route(cfg)
        if not name:
            return ""
        if runner is not None:
            reply = runner(prompt)
        else:
            reply = offload_mod.run(cfg, name, prompt)
        if not reply.get("ok"):
            return ""
        return str(reply.get("stdout") or reply.get("text") or "")[:4000]

    return call


def lineage(cfg: dict[str, Any], record: dict[str, Any], *, persona: str = "nebula") -> dict[str, Any]:
    """Persist one compaction so `/memory` can find what was pruned."""
    moment = datetime.now(UTC)
    body = (
        f"compacted at {moment.isoformat()}\n"
        f"tokens {record.get('tokens_before')} -> {record.get('tokens_after')}\n"
        f"dropped messages: {record.get('dropped')}\n\n"
        f"{record.get('summary') or '(no summary: the middle was dropped oldest-first)'}"
    )
    doc_id = f"compaction:{moment.strftime('%Y%m%dT%H%M%S')}"
    result: dict[str, Any] = {"ok": False, "doc_id": doc_id}
    try:
        store = knowledge_mod.Knowledge()
        try:
            result = {
                "ok": True,
                **store.add_document(
                    doc_id,
                    "context compaction",
                    body,
                    persona_scope=persona,
                    source="faraday_ops.compact",
                ),
            }
        finally:
            store.close()
    except Exception as exc:  # noqa: BLE001 - knowledge.db missing must not lose the record
        result = {"ok": False, "doc_id": doc_id, "reason": f"{type(exc).__name__}: {exc}"}
    log = paths.subdir("logs") / LINEAGE_LOG
    try:
        # Private and rotated: the lines hold conversation summaries.
        journal_mod.append_line(log, json.dumps({"doc_id": doc_id, **record}, default=str) + "\n")
        result["jsonl"] = str(log)
    except OSError as exc:
        result["log_error"] = str(exc)
    return result
