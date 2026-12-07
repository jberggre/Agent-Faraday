"""Autonomy budget: cadence, the logic-gated break, and facet coverage.

The daemon already knows how to plan when the action list is empty. This module
owns the *rate* of that planning and the rule that a night cannot spend every
round on one shelf of the business.

Three pieces of state matter, and none of them live in the daemon's tick state:

* the 30-minute cadence (`daemon.planning_cooldown_s`);
* the break — after a run that overspent its wall clock or ran the card hot,
  planning backs off 30 min -> 1 h -> 2 h, and one clean run resets it;
* coverage — goals are tagged by facet, and the planner prefers the facet with
  the least attention instead of the single highest weight every round.

The break state is a small JSON file beside the other Faraday state, so it
survives a daemon restart and can be inspected by `faraday autonomy status`.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from collections.abc import Iterable
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any

from . import budget as budget_mod
from . import config as config_mod
from . import goals as goals_mod
from . import plugin_api

DEFAULT_CADENCE_S = 1800.0
DEFAULT_BACKOFF_S = (1800.0, 3600.0, 7200.0)
FACETS = ("code", "finance", "marketing", "infra", "general")

# A goal may name its facet. When it does not, these words are the fallback; an
# unknown goal is `general`, which is a real facet rather than "no coverage".
FACET_WORDS: dict[str, tuple[str, ...]] = {
    "code": ("code", "test", "bug", "build", "refactor", "module", "lint", "ci"),
    "finance": ("revenue", "margin", "ledger", "tax", "book", "invoice", "price", "cost"),
    "marketing": ("market", "post", "social", "lead", "brand", "content", "seo", "email"),
    "infra": ("infra", "gpu", "thermal", "daemon", "service", "disk", "backup", "network"),
}


def register_facet(name: str, words: tuple[str, ...], *, after: str | None = None) -> None:
    """Add a facet and the words that recognise it; first when `after` is None."""
    global FACETS
    if name in FACETS:
        return
    order = list(FACETS)
    order.insert(order.index(after) + 1 if after in order else 0, name)
    FACETS = tuple(order)
    present = {key: value for key, value in FACET_WORDS.items()}
    present[name] = words
    FACET_WORDS.clear()
    FACET_WORDS.update({key: present[key] for key in order if key in present})


def state_path(cfg: dict[str, Any], path: str | os.PathLike[str] | None = None) -> Path:
    if path:
        return Path(path).expanduser()
    return config_mod.data_dir(cfg) / "autonomy.json"


def settings(cfg: dict[str, Any]) -> dict[str, Any]:
    section = config_mod.get(cfg, "daemon", "autonomy", default={}) or {}
    if not isinstance(section, dict):
        section = {}
    cadence = float(
        section.get("cadence_s")
        or config_mod.get(cfg, "daemon", "planning_cooldown_s", default=DEFAULT_CADENCE_S)
        or DEFAULT_CADENCE_S
    )
    raw_backoff = section.get("backoff_s") or list(DEFAULT_BACKOFF_S)
    try:
        backoff = tuple(float(item) for item in raw_backoff if float(item) > 0)
    except (TypeError, ValueError):
        backoff = DEFAULT_BACKOFF_S
    quiet = section.get("quiet_hours") if isinstance(section.get("quiet_hours"), (list, tuple)) else []
    return {
        "cadence_s": max(60.0, cadence),
        "backoff_s": backoff or DEFAULT_BACKOFF_S,
        "max_consecutive": max(1, int(section.get("max_consecutive") or 3)),
        "quiet_hours": tuple(str(item) for item in quiet),
        "ceiling_c": float(section.get("gpu_ceiling_c") or 72.0),
    }


def load(cfg: dict[str, Any], *, path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    target = state_path(cfg, path)
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"streak": 0, "last_run": None, "next_plan_at": None, "runs": 0}
    if not isinstance(payload, dict):
        return {"streak": 0, "last_run": None, "next_plan_at": None, "runs": 0}
    payload.setdefault("streak", 0)
    payload.setdefault("last_run", None)
    payload.setdefault("next_plan_at", None)
    payload.setdefault("runs", 0)
    return payload


def save(
    cfg: dict[str, Any],
    payload: dict[str, Any],
    *,
    path: str | os.PathLike[str] | None = None,
) -> Path:
    target = state_path(cfg, path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".autonomy-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return target


def _stamp(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def pace(backoff: Iterable[float], streak: int) -> float:
    """The break after `streak` bad runs: 30 min, 1 h, 2 h, then the last step."""
    steps = [float(item) for item in backoff]
    if not steps or streak <= 0:
        return 0.0
    return steps[min(streak, len(steps)) - 1]


def record_run(
    cfg: dict[str, Any],
    *,
    duration_s: float,
    temp_c: float | None = None,
    over_budget: bool = False,
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Note one autonomous run and set the next time planning may start.

    A run is "bad" when it overran its wall clock, the card was at or above the
    ceiling afterwards, or the caller already knows it failed on a budget or
    thermal gate. One clean run clears the streak: this is a rest, not a
    punishment that accumulates forever.
    """
    _ensure_shop()
    moment = now or datetime.now(UTC)
    settings_now = settings(cfg)
    payload = load(cfg, path=path)
    hot = temp_c is not None and float(temp_c) >= settings_now["ceiling_c"]
    bad = bool(over_budget or hot)
    streak = int(payload.get("streak") or 0)
    streak = min(settings_now["max_consecutive"], streak + 1) if bad else 0
    pause = pace(settings_now["backoff_s"], streak) if bad else settings_now["cadence_s"]
    payload.update(
        {
            "streak": streak,
            "last_run": {
                "at": moment.isoformat(),
                "duration_s": round(max(0.0, float(duration_s)), 1),
                "temp_c": temp_c,
                "over_budget": bool(over_budget),
                "bad": bad,
            },
            "runs": int(payload.get("runs") or 0) + 1,
            "next_plan_at": (moment + timedelta(seconds=pause)).isoformat(),
            "cadence_s": settings_now["cadence_s"],
        }
    )
    save(cfg, payload, path=path)
    return payload


def quiet_now(cfg: dict[str, Any], now: datetime | None = None) -> str:
    """The quiet window covering now, or an empty string.

    Windows are the owner's wall clock (`system.timezone`), the same local day
    the GPU budget uses, not UTC.
    """
    _ensure_shop()
    moment = budget_mod.local_now(cfg, now or datetime.now(UTC))
    for window in settings(cfg)["quiet_hours"]:
        try:
            start_text, end_text = window.split("-", 1)
            start = time.fromisoformat(start_text.strip())
            end = time.fromisoformat(end_text.strip())
        except ValueError:
            continue
        current = moment.timetz().replace(tzinfo=None)
        inside = start <= current < end if start <= end else (current >= start or current < end)
        if inside:
            return window
    return ""


def gate(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """May planning start now? `next_plan_at` is the measured answer."""
    _ensure_shop()
    moment = now or datetime.now(UTC)
    payload = load(cfg, path=path)
    window = quiet_now(cfg, moment)
    if window:
        return {"allowed": False, "reason": f"quiet hours {window}", "next_plan_at": payload.get("next_plan_at")}
    next_at = _stamp(payload.get("next_plan_at"))
    if next_at is not None and moment < next_at:
        return {
            "allowed": False,
            "reason": "autonomy break",
            "next_plan_at": next_at.isoformat(),
            "streak": payload.get("streak", 0),
        }
    return {"allowed": True, "reason": "ready", "next_plan_at": payload.get("next_plan_at")}


def facet_of(goal: goals_mod.Goal) -> str:
    _ensure_shop()
    declared = str(getattr(goal, "facet", "") or "").strip().lower()
    if declared in FACETS:
        return declared
    haystack = f"{goal.id} {goal.title} {goal.metric} {goal.source}".lower()
    for facet, words in FACET_WORDS.items():
        if any(word in haystack for word in words):
            return facet
    return "general"


def coverage(goals: Iterable[goals_mod.Goal]) -> dict[str, dict[str, Any]]:
    """One row per facet, including the facets with no goal at all."""
    _ensure_shop()
    rows: dict[str, dict[str, Any]] = {
        facet: {"facet": facet, "goals": [], "weight": 0.0, "scorable": 0} for facet in FACETS
    }
    for goal in goals:
        facet = facet_of(goal)
        row = rows.setdefault(facet, {"facet": facet, "goals": [], "weight": 0.0, "scorable": 0})
        row["goals"].append(goal.id)
        row["weight"] = round(float(row["weight"]) + float(goal.weight), 3)
        row["scorable"] = int(row["scorable"]) + (1 if goal.scorable else 0)
    for row in rows.values():
        row["covered"] = bool(row["goals"])
    return rows


def pick_goal(
    goals: Iterable[goals_mod.Goal], *, focus: str = ""
) -> goals_mod.Goal | None:
    """The goal the next planning round works on.

    Weight still decides, but a facet that no other goal covers gets a boost, so
    an idle night rotates through the business instead of re-reading the same
    shelf. `focus` (set from the dashboard) wins outright when it names a facet.
    """
    _ensure_shop()
    items = list(goals)
    if not items:
        return None
    rows = coverage(items)
    if focus in rows:
        scoped = [goal for goal in items if facet_of(goal) == focus]
        if scoped:
            return max(scoped, key=lambda goal: (goal.weight, goal.id))
    def score(goal: goals_mod.Goal) -> tuple[float, str]:
        row = rows[facet_of(goal)]
        # A facet with one goal is the least attended shelf: it gets a real boost.
        # Dividing by the facet's total weight stops a heavy goal from drowning
        # every other facet's single light one.
        boost = 3.0 if len(row["goals"]) <= 1 else 1.0
        share = max(1.0, float(row["weight"]))
        return (float(goal.weight) * boost / share, goal.id)
    return max(items, key=score)


def status(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    _ensure_shop()
    moment = now or datetime.now(UTC)
    payload = load(cfg, path=path)
    goals_file = goals_mod.load(cfg)
    rows = coverage(goals_file.goals)
    gate_now = gate(cfg, now=moment, path=path)
    return {
        "at": moment.isoformat(),
        "cadence_s": settings(cfg)["cadence_s"],
        "backoff_s": list(settings(cfg)["backoff_s"]),
        "quiet_hours": list(settings(cfg)["quiet_hours"]),
        "streak": int(payload.get("streak") or 0),
        "runs": int(payload.get("runs") or 0),
        "last_run": payload.get("last_run"),
        "next_plan_at": payload.get("next_plan_at"),
        "allowed": gate_now["allowed"],
        "reason": gate_now["reason"],
        "goals_mode": goals_file.mode,
        "facets": list(rows.values()),
        "focus": "",
    }


_installed_registry: plugin_api.Registry | None = None


def _ensure_extensions() -> None:
    global _installed_registry
    registry = plugin_api.active()
    if registry is _installed_registry:
        return
    _installed_registry = registry
    for extension in registry.autonomy_extensions.values():
        extension(sys.modules[__name__])


_ensure_shop = _ensure_extensions
