"""What needs doing next, ranked, and who is allowed to do it.

Dry-run first. This module builds the queue and journals what it saw; it does not
call a model, spend a token, or move money. The execution class is the contract,
and it comes from the job's kind rather than from a prompt:

* ``analyse`` may run unattended.
* ``prepare`` may run unattended, but must leave an item in `needs_owner`.
* ``act`` refuses without an explicit approval row. Money, customers, uploads.

Every job also carries a **tier**, a **source** and a **hygiene** reason. The tier
is applied before the score (docs/DAEMON.md section 3), so a confident estimate
cannot outrank a live vulnerability. The goal is attached from
`daemon.goals_file` when one is supplied; a job with no goal and no hygiene
reason is not eligible and the daemon will not run it.

A queue that is never written down is indistinguishable from an outage, so every
tick appends one line to ``autonomy.jsonl``.
"""
from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import budget as budget_mod
from . import config as config_mod
from . import goals as goals_mod
from . import initiative as initiative_mod
from . import journal as journal_mod
from . import needs_owner as needs_owner_mod
from .graph import Graph
from . import plugin_api

# Resolved lazily so importing this module does not load plugins. Tests may
# monkeypatch these module attrs directly.
orders_mod = None
OrderBook = None
margins_mod = None
research_mod = None
_shop_jobs = None
_shop_installed_for: plugin_api.Registry | None = None


def _sources():
    return plugin_api.active().work_sources.values()


def _orders():
    if orders_mod is not None:
        return orders_mod
    return next(iter(plugin_api.active().orders_providers.values()), None)


def _order_book():
    mod = _orders()
    return getattr(mod, "OrderBook", None) if mod is not None else None


def _margins():
    if margins_mod is not None:
        return margins_mod
    return next(iter(_sources()), None)


def _research():
    if research_mod is not None:
        return research_mod
    return next(iter(plugin_api.active().research_backends.values()), None)


def _shop():
    if _shop_jobs is not None:
        return _shop_jobs
    return next((source for source in _sources() if hasattr(source, "candidates")), None)


def _ensure_shop() -> Any:
    """Install shop job sources into this module once per active registry."""
    global _shop_installed_for
    reg = plugin_api.active()
    shop = _shop()
    if shop is None:
        return None
    if _shop_installed_for is not reg:
        # Reset plugin-owned handlers/candidates surfaces by reinstalling.
        if hasattr(shop, "install"):
            shop.install(sys.modules[__name__])
        _shop_installed_for = reg
    return shop

ANALYSE = "analyse"
PREPARE = "prepare"
ACT = "act"
CLASSES = (ANALYSE, PREPARE, ACT)
STALE_ORDER_HOURS = 24.0

# `/focus <domain>` is a tiebreak, never a tier change: a live vulnerability still
# outranks the domain the owner is thinking about.
FOCUS_SOURCES = {
    "security": ("watchman", "security", "health"),
    "cad": ("cad", "catalogue", "likeness", "research"),
    "harness": ("harness", "benchmark", "offload"),
    "revenue": ("orders", "margins", "listing", "revenue"),
    "family": ("ledger", "family", "print_queue"),
}

# Ranked before any arithmetic. Lower runs first.
TIER_SECURITY = goals_mod.TIERS["security"]
TIER_BROKEN_BUILD = goals_mod.TIERS["broken_build"]
TIER_REVENUE = goals_mod.TIERS["revenue"]
TIER_CAPABILITY = goals_mod.TIERS["capability"]
TIER_ARCHITECTURE = goals_mod.TIERS["architecture"]


def journal_path(cfg: dict[str, Any]) -> Path:
    return config_mod.data_dir(cfg) / "autonomy.jsonl"


def _age_hours(stamp: Any, now: datetime) -> float | None:
    """Hours since a stored timestamp. Unparseable is unknown, not zero."""
    text = str(stamp or "")
    if not text:
        return None
    when: datetime | None = None
    for parser in (
        lambda value: datetime.fromisoformat(value),
        lambda value: datetime.strptime(value, "%Y-%m-%d %H:%M:%S"),
    ):
        try:
            when = parser(text)
            break
        except (TypeError, ValueError):
            continue
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return round(max(0.0, (now - when).total_seconds() / 3600), 1)


def _job(
    job_id: str,
    kind: str,
    job_class: str,
    title: str,
    value: float,
    age: float | None,
    payload: dict[str, Any] | None = None,
    *,
    tier: int = TIER_CAPABILITY,
    source: str = "",
    hygiene: str = "",
    needs_model: bool = False,
    agent: str = "",
    task: str = "",
    detail: str = "",
) -> dict[str, Any]:
    return {
        "id": job_id,
        "kind": kind,
        "class": job_class,
        "title": title,
        "value": round(value, 2),
        "age_hours": age,
        "score": round(value * (1.0 + min(age or 0.0, 72.0) / 24.0), 2),
        "payload": payload or {},
        "tier": tier,
        "source": source,
        "hygiene": hygiene,
        "goal": "",
        "needs_model": needs_model,
        "agent": agent,
        "task": task,
        "detail": detail,
    }


def focus_matches(job: dict[str, Any], focus: str) -> bool:
    prefixes = FOCUS_SOURCES.get(str(focus or "").lower(), ())
    source = str(job.get("source") or "")
    return bool(prefixes) and any(source.startswith(prefix) for prefix in prefixes)


def sort_key(job: dict[str, Any], focus: str = "") -> tuple[int, int, float]:
    """Tier first, then the owner's focus, then score.

    A live security tier always outranks a proposal; focus only breaks a tie
    inside a tier, so `/focus revenue` cannot hide a vulnerability.
    """
    tier = job.get("tier")
    return (
        # `tier or default` would demote tier 0 (security) to capability: 0 is falsy.
        TIER_CAPABILITY if tier is None else int(tier),
        0 if focus_matches(job, focus) else 1,
        -float(job.get("score") or 0.0),
    )


def rank_jobs(
    jobs: list[dict[str, Any]],
    goals_file: goals_mod.GoalsFile,
    cfg: dict[str, Any],
    *,
    costs: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """Attach eligibility and the measured cost, then recompute the score.

    The score is deterministic and model-free:

        value * staleness * goal_weight / max(1, measured_gpu_minutes)

    Goal weight is 1 for hygiene work and the owner's weight for goal work. A
    job that has never been measured has no cost entry; its divisor is 1, which
    is a stated "unknown, no penalty" rather than a fabricated measurement.
    """
    annotated = goals_mod.annotate(jobs, goals_file)
    table = budget_mod.job_costs(cfg) if costs is None else dict(costs)
    ranked: list[dict[str, Any]] = []
    for job in annotated:
        age = max(0.0, min(float(job.get("age_hours") or 0.0), 72.0))
        staleness = 1.0 + age / 24.0
        base = float(job.get("value") or 0.0) * staleness
        # `annotate` gives an ineligible job weight 0; it is excluded anyway, but
        # its score must stay comparable so "highest score, still ineligible" is
        # visible rather than collapsing it to the bottom.
        weight = job.get("goal_weight")
        weight = float(weight or 0.0) if job.get("eligible") else 1.0
        key = str(job.get("id") or "")
        cost = float(table.get(key, 0.0))
        divisor = max(1.0, cost)
        ranked.append(
            {
                **job,
                "score_base": round(base, 2),
                "goal_weight": weight,
                "gpu_minutes": round(cost, 4),
                "gpu_cost_measured": key in table,
                "score_divisor": divisor,
                "score": round(base * weight / divisor, 2),
                "score_terms": {
                    "value": float(job.get("value") or 0.0),
                    "staleness": round(staleness, 2),
                    "goal_weight": weight,
                    "gpu_minutes": round(cost, 4),
                    "gpu_measured": key in table,
                    "divisor": divisor,
                },
            }
        )
    return ranked


def candidates(
    cfg: dict[str, Any],
    *,
    book: Any = None,
    graph: Graph | None = None,
    now: datetime | None = None,
    goals_file: goals_mod.GoalsFile | None = None,
) -> list[dict[str, Any]]:
    """Every job the current state implies. Read-only: nothing is changed."""
    moment = now or datetime.now(UTC)
    jobs: list[dict[str, Any]] = []

    shop = _ensure_shop()
    if shop is not None:
        jobs.extend(shop.candidates(cfg, book=book, graph=graph, moment=moment))

    for item in needs_owner_mod.open_items(cfg):
        jobs.append(
            _job(
                str(item.get("id") or ""),
                "owner_item",
                ACT,
                str(item.get("title") or "owner decision"),
                10.0,
                _age_hours(item.get("created_at"), moment),
                tier=TIER_REVENUE,
                detail="Awaiting an owner decision.",
            )
        )

    if goals_file is not None:
        # Measure against the same book and graph the rest of the queue used;
        # otherwise a test or a dry run could rank a goal from live state.
        jobs.extend(goals_mod.jobs(cfg, goals_file, now=moment, book=book, graph=graph))
        # A planning round is only useful if its result survives the next tick.
        # These are the planner's actions, not a second ranking of the queue.
        jobs.extend(initiative_mod.jobs(cfg, goals_file))

    return jobs


def queue(
    cfg: dict[str, Any],
    *,
    book: Any = None,
    graph: Graph | None = None,
    now: datetime | None = None,
    goals_file: goals_mod.GoalsFile | None = None,
    focus: str = "",
) -> dict[str, Any]:
    """The ranked queue, with a count per execution class."""
    if goals_file is None:
        # The owner's file is part of the state the queue is rebuilt from. A
        # caller that does not pass one still gets the real file, not an empty
        # one that silently drops every goal job.
        goals_file = goals_mod.load(cfg)
    jobs = candidates(cfg, book=book, graph=graph, now=now, goals_file=goals_file)
    annotated = rank_jobs(jobs, goals_file, cfg)
    annotated.sort(key=lambda job: sort_key(job, focus))
    counts = {name: 0 for name in CLASSES}
    for job in annotated:
        counts[job["class"]] = counts.get(job["class"], 0) + 1
    eligible = [job for job in annotated if job["eligible"]]
    return {
        "ok": True,
        "jobs": annotated,
        "counts": counts,
        "top": eligible[0]["id"] if eligible else None,
        "focus": str(focus or ""),
        "goals": {"mode": goals_file.mode, "path": str(goals_file.path)},
        "ineligible": [job["id"] for job in annotated if not job["eligible"]],
    }


def tick(
    cfg: dict[str, Any],
    dry_run: bool = True,
    path: str | Path | None = None,
    book: Any = None,
    graph: Graph | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """One queue tick. Dry-run by default; execution is the worker's job."""
    plan = queue(cfg, book=book, graph=graph, now=now)
    # An ineligible job is not "next": the queue's top is the first job allowed
    # to run, and the dry run journals why the rest are waiting.
    picked = next((job for job in plan["jobs"] if job["eligible"]), None)
    record = {
        "at": (now or datetime.now(UTC)).isoformat(),
        "action": "queue",
        "dry_run": bool(dry_run),
        "counts": plan["counts"],
        "picked": picked["id"] if picked else None,
        "picked_class": picked["class"] if picked else None,
        "picked_eligible": picked["eligible"] if picked else None,
        "ineligible": plan["ineligible"],
        "goals_mode": plan["goals"]["mode"],
    }
    target = Path(path) if path else journal_path(cfg)
    journal_mod.write(target, record)

    if dry_run:
        return {"ok": True, "dry_run": True, "picked": picked, "counts": plan["counts"], "journal": str(target)}
    return {
        "ok": False,
        "dry_run": False,
        "picked": picked,
        "counts": plan["counts"],
        "journal": str(target),
        "reason": "execution is not wired here: `queue --execute` runs faraday_ops.worker",
    }


# Shop sources are installed lazily via _ensure_shop() on first use.
