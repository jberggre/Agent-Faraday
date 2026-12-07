"""The worker: it does the deterministic jobs and leaves the rest for the owner.

`work_queue` ranks work; nothing executed it. This is the execution half, and it
is deliberately small. A job's class decides what may happen to it:

* ``analyse`` - runs, changes no state, writes a journal line.
* ``prepare`` - runs, and its output is an item in `needs_owner`. It may produce
  a draft; it may not send one.
* ``act`` - never executed here. Money, customers, uploads and refunds stay a
  human decision, and nothing in this module can be configured around that.

Three ways to stop it, in order of bluntness: delete the `STOP` file in the data
dir, raise the GPU ceiling past what the card is doing, or stop the timer. Every
tick writes one line per job to `autonomy.jsonl`, because work that leaves no
trace cannot be told apart from an outage.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import goals as goals_mod
from . import initiative as initiative_mod
from . import journal as journal_mod
from . import needs_owner as needs_owner_mod
from . import sensors
from . import work_queue as queue_mod
from .graph import Graph
from . import plugin_api

# Resolved lazily so importing this module does not load plugins. Tests may
# monkeypatch these module attrs directly.
catalogue_mod = None
research_mod = None
orders_mod = None
OrderBook = None
_shop_jobs = None
_shop_installed_for: plugin_api.Registry | None = None
_plugin_handler_keys: set[str] = set()


def _sources():
    return plugin_api.active().work_sources.values()


def _catalogue():
    if catalogue_mod is not None:
        return catalogue_mod
    return next((source for source in _sources() if hasattr(source, "index")), None)


def _research():
    if research_mod is not None:
        return research_mod
    return next(iter(plugin_api.active().research_backends.values()), None)


def _orders():
    if orders_mod is not None:
        return orders_mod
    return next(iter(plugin_api.active().orders_providers.values()), None)


def _order_book():
    mod = _orders()
    return getattr(mod, "OrderBook", None) if mod is not None else None


def _shop():
    if _shop_jobs is not None:
        return _shop_jobs
    return next((source for source in _sources() if hasattr(source, "candidates")), None)

DEFAULT_MAX_GPU_C = 78.0
DEFAULT_ACTIONS = 3


def kill_switch(cfg: dict[str, Any]) -> Path:
    return config_mod.data_dir(cfg) / "STOP"


def thermal_ok(cfg: dict[str, Any]) -> tuple[bool, str]:
    """Refuse to start work on a hot card. An unmeasured card is not a hot one."""
    ceiling = float(config_mod.get(cfg, "worker", "max_gpu_c", default=DEFAULT_MAX_GPU_C))
    reading = sensors.gpu_temp_c()
    if not reading.measured:
        return True, "gpu temperature unmeasured"
    if reading.value is not None and reading.value >= ceiling:
        return False, f"gpu at {reading.value:.0f}C is at or above the {ceiling:.0f}C worker ceiling"
    return True, ""


def _append(path: Path, record: dict[str, Any]) -> None:
    journal_mod.write(path, record)


def _to_owner(cfg: dict[str, Any], job: dict[str, Any], *, kind: str, title: str, detail: str) -> dict[str, Any]:
    result = needs_owner_mod.record(cfg, title=title, detail=detail, kind=kind, source=job["id"])
    item = result.get("item") or {}
    return {
        "action": "queued_for_owner",
        "ok": bool(result.get("ok")),
        "detail": str(item.get("id") or result.get("reason") or ""),
    }


def _initiative_action(cfg: dict[str, Any], job: dict[str, Any]) -> dict[str, Any]:
    """Run one durable action from the planner's list."""
    return initiative_mod.execute(cfg, initiative_mod.parse_action_id(job))


HANDLERS = {
    "initiative_action": _initiative_action,
}


def _ensure_shop() -> Any:
    """Install plugin-provided shop handlers once per active registry."""
    global _shop_installed_for, _plugin_handler_keys
    reg = plugin_api.active()
    shop = _shop()
    if _shop_installed_for is not reg:
        for name in _plugin_handler_keys:
            HANDLERS.pop(name, None)
        _plugin_handler_keys = set()
        if shop is not None:
            handlers = getattr(shop, "HANDLERS", {}) or {}
            HANDLERS.update(handlers)
            _plugin_handler_keys = set(handlers.keys())
        _shop_installed_for = reg
    return shop


def _handlers() -> dict[str, Any]:
    _ensure_shop()
    return HANDLERS


def __getattr__(name: str) -> Any:
    """The pack's handlers stay reachable under their old module-level names."""
    shop = _ensure_shop()
    aliases = getattr(shop, "ALIASES", {}) if shop is not None else {}
    handler = aliases.get(name)
    if handler is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return handler


def overnight(cfg: dict[str, Any], *, path: str | Path | None = None, since: datetime | None = None) -> dict[str, Any]:
    """What the worker did since midnight, for the morning check-in."""
    journal = Path(path) if path else queue_mod.journal_path(cfg)
    moment = since or datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    ticks = executed = errors = refusals = owner_items = 0
    last: dict[str, Any] | None = None
    if journal.is_file():
        for line in journal.read_text(encoding="utf-8").splitlines():
            try:
                record = json.loads(line)
                stamp = datetime.fromisoformat(str(record.get("at", "")))
            except (json.JSONDecodeError, ValueError):
                continue
            if stamp < moment:
                continue
            ticks += 1
            last = record
            if record.get("job") and record.get("ok") is True:
                executed += 1
            if record.get("ok") is False:
                # The guards refusing work is not the worker failing.
                if journal_mod.is_refusal(record):
                    refusals += 1
                else:
                    errors += 1
            if record.get("action") == "queued_for_owner":
                owner_items += 1
    designs = 0
    catalogue = _catalogue()
    if catalogue is not None:
        try:
            designs = len(catalogue.index(cfg))
        except (OSError, ValueError):
            designs = 0
    return {
        "since": moment.isoformat(),
        "ticks": ticks,
        "executed": executed,
        "errors": errors,
        "refusals": refusals,
        "owner_items": owner_items,
        "designs": designs,
        "last": last,
    }


def run_tick(
    cfg: dict[str, Any],
    *,
    limit: int | None = None,
    path: str | Path | None = None,
    stop: str | Path | None = None,
    book: Any = None,
    graph: Graph | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Execute the top of the queue once. Never runs an `act` job."""
    moment = now or datetime.now(UTC)
    journal = Path(path) if path else queue_mod.journal_path(cfg)
    stop_file = Path(stop) if stop else kill_switch(cfg)
    _ensure_shop()

    if stop_file.exists():
        return {"ok": False, "reason": f"kill switch present: {stop_file}", "executed": [], "skipped": []}

    warm, why = thermal_ok(cfg)
    if not warm:
        _append(
            journal,
            {
                "at": moment.isoformat(),
                "action": "thermal_skip",
                "skipped": "thermal",
                "reason": why,
            },
        )
        return {"ok": False, "reason": why, "executed": [], "skipped": []}

    cap = int(limit or config_mod.get(cfg, "worker", "max_actions_per_tick", default=DEFAULT_ACTIONS))
    # The same queue the daemon reads: the owner's goals file is loaded here, so a
    # tick cannot run a job that names no goal and no hygiene reason. A model is
    # still not consulted: only a sprint with an eligible job asks one.
    goals_file = goals_mod.load(cfg)
    plan = queue_mod.queue(cfg, book=book, graph=graph, now=moment, goals_file=goals_file)
    jobs = plan["jobs"]
    runnable = [
        job
        for job in jobs
        if job["eligible"]
        and not job.get("needs_model")
        and job["class"] in (queue_mod.ANALYSE, queue_mod.PREPARE)
    ]
    skipped: list[dict[str, Any]] = []
    for job in jobs:
        if job["class"] == queue_mod.ACT:
            # An owner item is always a human decision, even when it also lacks a
            # goal; say both so the journal does not hide the eligibility rule.
            skipped.append(
                {
                    "job": job["id"],
                    "class": job["class"],
                    "reason": "owner decision",
                    "eligible": job["eligible"],
                    "why": job["eligibility"],
                }
            )
        elif not job["eligible"]:
            skipped.append(
                {
                    "job": job["id"],
                    "class": job["class"],
                    "reason": f"not eligible: {job['eligibility']}",
                }
            )
        elif job.get("needs_model"):
            # The worker is deterministic on purpose. A job that needs the model
            # waits for a supervised sprint with a lease and a budget.
            skipped.append(
                {
                    "job": job["id"],
                    "class": job["class"],
                    "reason": "needs a model; left for a supervised sprint",
                }
            )

    executed: list[dict[str, Any]] = []
    handlers = _handlers()
    for job in runnable[:cap]:
        handler = handlers.get(job["kind"])
        if handler is None:
            outcome = {"action": "no_handler", "ok": False, "detail": job["kind"]}
        else:
            try:
                outcome = handler(cfg, job)
            except (OSError, ValueError, KeyError) as exc:
                outcome = {"action": "error", "ok": False, "detail": f"{type(exc).__name__}: {exc}"}
        record = {
            "at": moment.isoformat(),
            "job": job["id"],
            "kind": job["kind"],
            "class": job["class"],
            "tier": job.get("tier"),
            "goal": job.get("goal") or None,
            "eligibility": job.get("eligibility"),
            "score": job.get("score"),
            "score_terms": job.get("score_terms"),
            **outcome,
        }
        _append(journal, record)
        executed.append(record)

    if skipped:
        # A refusal is part of what happened; the journal is the truth, not a
        # success-only log.
        _append(journal, {"at": moment.isoformat(), "action": "skipped", "jobs": skipped})

    if not executed:
        _append(journal, {"at": moment.isoformat(), "job": None, "action": "idle", "ok": True})

    return {
        "ok": True,
        "executed": executed,
        "skipped": skipped,
        "deferred": [job["id"] for job in runnable[cap:]],
        "counts": {
            "runnable": len(runnable),
            "executed": len(executed),
            "owner_only": sum(1 for item in skipped if item["reason"] == "owner decision"),
            "ineligible": len(plan["ineligible"]),
        },
        "goals": {"mode": plan["goals"]["mode"], "path": plan["goals"]["path"]},
        "ineligible": plan["ineligible"],
        "journal": str(journal),
    }
