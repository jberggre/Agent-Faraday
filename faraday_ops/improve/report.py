"""A one-page, measured improvement handoff."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .. import config as config_mod
from . import store as store_mod

MAX_REPORT_CHARS = 5_000


def _cycle_path(cfg: dict[str, Any], kind: str) -> Path:
    return config_mod.data_dir(cfg) / f"improve-{kind}-latest.json"


def _load_cycle(cfg: dict[str, Any], kind: str) -> dict[str, Any]:
    try:
        value = json.loads(_cycle_path(cfg, kind).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _candidates_suffix(evidence: dict[str, Any]) -> str:
    """Return a candidates suffix for ready/failed rows, or empty string."""
    candidates = evidence.get("candidates")
    if not isinstance(candidates, list) or len(candidates) <= 1:
        return ""
    n_total = len(candidates)
    kept = [c for c in candidates if c.get("kept") is True]
    if kept:
        k = kept[0].get("n", "?")
        return f" (kept candidate {k} of {n_total})"
    parts = []
    for entry in candidates:
        reason = str(entry.get("reason", "no reason"))[:80]
        n = entry.get("n", "?")
        parts.append(f"candidate {n}: {reason}")
    return f" ({n_total} candidates tried: " + "; ".join(parts) + ")"


def _number(value: Any) -> str:
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (int, float)):
        return f"{value:g}" if isinstance(value, float) else str(value)
    return "unknown"


def report(
    cfg: dict[str, Any],
    kind: str = "nightly",
    *,
    store: Any = None,
    unlooked: list[dict[str, Any]] | None = None,
    cost: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if kind not in {"nightly", "weekly"}:
        raise ValueError("improve report kind must be nightly or weekly")
    current = _load_cycle(cfg, kind)
    improve_store = store or store_mod.OpportunityStore(config_mod.data_dir(cfg) / "improve.db")
    rows = improve_store.list()
    improved: list[str] = []
    failed: list[str] = []
    blocked: list[str] = []
    for row in rows:
        evidence = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
        title = str(row.get("title") or row.get("id") or "opportunity")[:100]
        if row.get("state") in {"tested", "ready", "applied"}:
            before, after = evidence.get("before"), evidence.get("after")
            named = str(evidence.get("test") or "")
            if before is not None and after is not None:
                improved.append(
                    f"- {title}: measure { _number(before) } -> { _number(after) }; "
                    f"test `{named or 'trial measure'}`."
                    f"{_candidates_suffix(evidence)}"
                )
            elif evidence.get("failed_before") is True and evidence.get("passed_after") is True:
                improved.append(
                    f"- {title}: `{evidence.get('test') or 'named test'}` failed before and passed after."
                )
        if row.get("state") == "failed":
            why = str((row.get("history") or [{}])[-1].get("why") or "reason unavailable")[:180]
            test = str(evidence.get("test") or "")
            suffix = f"; named test `{test}`" if test else ""
            failed.append(f"- {title}: {why}{suffix}.{_candidates_suffix(evidence)}")
        if row.get("state") in {"blocked", "needs_owner"} or (
            row.get("kind") == "needs_owner"
            and row.get("state") not in {"declined", "never", "applied"}
        ):
            why = str((row.get("history") or [{}])[-1].get("why") or row.get("state"))[:180]
            blocked.append(f"- {title}: {why}.")

    if not improved:
        improved = ["- 0 measured improvements recorded."]
    if not failed:
        failed = ["- 0 failed opportunities recorded."]
    if not blocked:
        blocked = ["- 0 opportunities currently blocked on the owner."]
    waiting = unlooked if unlooked is not None else current.get("unlooked") or []
    not_looked = [
        f"- {str(item.get('project') or item.get('id') or 'work')[:120]}: "
        f"{str(item.get('reason') or 'reason unavailable')[:180]}."
        for item in waiting
        if isinstance(item, dict)
    ]
    if not not_looked:
        not_looked = ["- 0 items left unlooked."]
    measured_cost = cost if cost is not None else current.get("cost") or {}
    cost_line = (
        f"- { _number(measured_cost.get('seconds', 0)) } seconds; "
        f"{ _number(measured_cost.get('tokens_estimated', measured_cost.get('tokens', 0))) } "
        f"estimated tokens; { _number(measured_cost.get('gpu_seconds', 0)) } GPU seconds."
    )
    lines = [
        f"# Improvement report — {kind}",
        "",
        f"## What improved ({len(improved) if improved != ['- 0 measured improvements recorded.'] else 0})",
        *improved[:5],
        "",
        f"## What failed and why ({len(failed) if failed != ['- 0 failed opportunities recorded.'] else 0})",
        *failed[:5],
        "",
        f"## Blocked on the owner ({len(blocked) if blocked != ['- 0 opportunities currently blocked on the owner.'] else 0})",
        *blocked[:5],
        "",
        f"## Not looked at and why ({len(not_looked) if not_looked != ['- 0 items left unlooked.'] else 0})",
        *not_looked[:5],
        "",
        "## Cost",
        cost_line,
    ]
    text = "\n".join(lines)[:MAX_REPORT_CHARS]
    return {
        "ok": True,
        "kind": kind,
        "page_count": 1,
        "text": text,
        "counts": {
            "improved": sum(line.startswith("- ") for line in improved)
            if improved != ["- 0 measured improvements recorded."]
            else 0,
            "failed": len(failed) if failed != ["- 0 failed opportunities recorded."] else 0,
            "owner_blocked": len(blocked)
            if blocked != ["- 0 opportunities currently blocked on the owner."]
            else 0,
            "not_looked": len(not_looked) if not_looked != ["- 0 items left unlooked."] else 0,
        },
        "cost": measured_cost,
    }
