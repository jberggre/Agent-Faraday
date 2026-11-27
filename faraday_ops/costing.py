"""What a session spent: tokens per turn and per route, money only if priced.

Providers here are external CLIs, and most print an answer with nothing said
about tokens. So a turn is recorded with ``source: "reported"`` only when the
provider's report carries a ``usage`` object (``prompt_tokens``,
``completion_tokens``, ``total_tokens``), and with ``source: "estimated"``
otherwise, using ``compact.estimate_tokens`` — the same characters-per-token
estimate the context budget already uses. The estimate is labelled everywhere it
is shown; it is never mixed into a "reported" count.

The record is ``{"turns": [...], "total": {...}, "by_model": {...}, "counts":
{...}}`` and lives inside the session record, so a resumed or forked session
carries the accumulated totals instead of restarting them. ``turns`` is a
window (the last :data:`MAX_TURNS`); ``total`` and ``by_model`` are cumulative.

Currency appears only when ``pricing.providers.<route>`` sets
``input_per_mtok`` and ``output_per_mtok``. No table ships with this
repository: a price is the owner's data, and this module refuses to invent one.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from . import compact as compact_mod
from . import config as config_mod

MAX_TURNS = 50
TOKENS = ("prompt_tokens", "completion_tokens", "total_tokens")


def _blank() -> dict[str, int]:
    return {key: 0 for key in TOKENS}


def _count(value: Any) -> int | None:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return None


def _reported(result: dict[str, Any] | None) -> dict[str, int] | None:
    """A provider's own count, if it gave one that is actually numeric."""
    usage = (result or {}).get("usage")
    if not isinstance(usage, dict):
        return None
    prompt = _count(usage.get("prompt_tokens"))
    completion = _count(usage.get("completion_tokens"))
    if prompt is None or completion is None:
        return None
    total = _count(usage.get("total_tokens"))
    if not total:
        total = prompt + completion
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
    }


def measure(
    *,
    provider: str,
    prompt: str,
    answer: str,
    result: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """One turn's usage: the provider's numbers, or a labelled estimate."""
    moment = (now or datetime.now(UTC)).isoformat()
    reported = _reported(result)
    if reported is not None:
        counts, source = dict(reported), "reported"
    else:
        prompt_tokens = compact_mod.estimate_tokens(prompt or "")
        completion_tokens = compact_mod.estimate_tokens(answer or "")
        counts = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        }
        source = "estimated"
    return {
        "at": moment,
        "provider": provider,
        "source": source,
        **counts,
        "chars": {"prompt": len(prompt or ""), "completion": len(answer or "")},
    }


def absorb(
    usage: dict[str, Any] | None,
    *,
    provider: str,
    prompt_tokens: int,
    completion_tokens: int,
    source: str = "estimated",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Fold a turn measured somewhere else (a delegated unit) into the record.

    The numbers are the other process's own; nothing is re-estimated here, so a
    `reported` count stays reported instead of being reduced to characters.
    """
    prompt = max(0, int(prompt_tokens or 0))
    completion = max(0, int(completion_tokens or 0))
    entry = {
        "at": (now or datetime.now(UTC)).isoformat(),
        "provider": provider,
        "source": source if source in ("reported", "estimated") else "estimated",
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
        "chars": {"prompt": 0, "completion": 0},
        "via": "delegate",
    }
    return _fold(usage, entry)


def record(
    usage: dict[str, Any] | None,
    *,
    provider: str,
    prompt: str,
    answer: str,
    result: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Fold one turn into the session's record and return the new record."""
    entry = measure(provider=provider, prompt=prompt, answer=answer, result=result, now=now)
    return _fold(usage, entry)


def _fold(usage: dict[str, Any] | None, entry: dict[str, Any]) -> dict[str, Any]:
    current = usage if isinstance(usage, dict) else {}
    provider = str(entry.get("provider") or "")

    previous_total = current.get("total") if isinstance(current.get("total"), dict) else {}
    total = {key: _count(previous_total.get(key)) or 0 for key in TOKENS}
    for key in TOKENS:
        total[key] += entry[key]

    by_model: dict[str, dict[str, int]] = {}
    for name, bucket in (current.get("by_model") or {}).items():
        if isinstance(bucket, dict):
            kept = {key: _count(bucket.get(key)) or 0 for key in TOKENS}
            kept["turns"] = _count(bucket.get("turns")) or 0
            by_model[str(name)] = kept
    bucket = by_model.setdefault(str(provider), {**_blank(), "turns": 0})
    for key in TOKENS:
        bucket[key] += entry[key]
    bucket["turns"] = (_count(bucket.get("turns")) or 0) + 1

    counts = {
        key: _count(value) or 0
        for key, value in (current.get("counts") or {}).items()
        if isinstance(key, str)
    }
    counts[entry["source"]] = counts.get(entry["source"], 0) + 1

    turns = [item for item in (current.get("turns") or []) if isinstance(item, dict)]
    turns = turns[-(MAX_TURNS - 1) :]
    turns.append(entry)
    return {"turns": turns, "total": total, "by_model": by_model, "counts": counts}


def prices(cfg: dict[str, Any]) -> dict[str, dict[str, float]]:
    """Configured per-million-token prices by route; empty unless the owner set them."""
    raw = config_mod.get(cfg, "pricing", "providers", default=None)
    if not isinstance(raw, dict):
        return {}
    table: dict[str, dict[str, float]] = {}
    for name, entry in raw.items():
        if not isinstance(entry, dict):
            continue
        try:
            cost_in = float(entry["input_per_mtok"])
            cost_out = float(entry["output_per_mtok"])
        except (KeyError, TypeError, ValueError):
            continue
        if cost_in < 0 or cost_out < 0:
            continue
        table[str(name)] = {"input": cost_in, "output": cost_out}
    return table


def _cost(bucket: dict[str, Any], price: dict[str, float]) -> float:
    return round(
        bucket.get("prompt_tokens", 0) / 1_000_000 * price["input"]
        + bucket.get("completion_tokens", 0) / 1_000_000 * price["output"],
        6,
    )


def summary(usage: dict[str, Any] | None, cfg: dict[str, Any]) -> dict[str, Any]:
    """The cumulative picture: totals, per route, and cost only where priced."""
    current = usage if isinstance(usage, dict) else {}
    total = {key: _count((current.get("total") or {}).get(key)) or 0 for key in TOKENS}
    by_model = {
        str(name): dict(bucket)
        for name, bucket in (current.get("by_model") or {}).items()
        if isinstance(bucket, dict)
    }
    table = prices(cfg)
    priced = {
        name: _cost(bucket, table[name]) for name, bucket in by_model.items() if name in table
    }
    return {
        "turns": len([item for item in current.get("turns") or [] if isinstance(item, dict)]),
        "total": total,
        "by_model": by_model,
        "sources": dict(current.get("counts") or {}),
        "pricing": {
            "configured": bool(table),
            "priced_usd": priced,
            "unpriced": sorted(name for name in by_model if name not in table),
        },
    }


def text(usage: dict[str, Any] | None, cfg: dict[str, Any]) -> str:
    """`/cost`: tokens always, currency only when the owner configured a price."""
    picture = summary(usage, cfg)
    if not picture["turns"] and not picture["total"]["total_tokens"]:
        return (
            "no usage recorded in this session yet; one turn is recorded per "
            "delegated answer\npricing: "
            + (
                "configured, but nothing has been spent"
                if picture["pricing"]["configured"]
                else "not configured; tokens only"
            )
        )
    sources = picture["sources"]
    origin = " · ".join(f"{key} {value}" for key, value in sorted(sources.items())) or "none"
    total = picture["total"]
    lines = [
        (
            f"tokens: {picture['turns']} turns · prompt {total['prompt_tokens']} · "
            f"completion {total['completion_tokens']} · total {total['total_tokens']} "
            f"({origin})"
        )
    ]
    if picture["by_model"]:
        lines.append("by route:")
        for name, bucket in sorted(picture["by_model"].items()):
            turns = bucket.get("turns", 0)
            lines.append(
                f"  {name}  turns={turns} prompt={bucket.get('prompt_tokens', 0)} "
                f"completion={bucket.get('completion_tokens', 0)} "
                f"total={bucket.get('total_tokens', 0)}"
            )
    recent = [item for item in (usage or {}).get("turns") or [] if isinstance(item, dict)][-5:]
    if recent:
        lines.append("recent turns:")
        for item in recent:
            when = str(item.get("at") or "")[11:19]
            lines.append(
                f"  {when} {item.get('provider')} prompt={item.get('prompt_tokens', 0)} "
                f"completion={item.get('completion_tokens', 0)} "
                f"total={item.get('total_tokens', 0)} {item.get('source')}"
            )
    pricing = picture["pricing"]
    if not pricing["configured"]:
        lines.append(
            "pricing: not configured; token counts only (set "
            "`pricing.providers.<route>.input_per_mtok` / `output_per_mtok` to price one)"
        )
    else:
        for name, amount in sorted(pricing["priced_usd"].items()):
            lines.append(f"cost_usd: {name} {amount:.6f}")
        if pricing["unpriced"]:
            lines.append(
                "pricing: no price for " + ", ".join(pricing["unpriced"]) + " (tokens only)"
            )
    return "\n".join(lines)
