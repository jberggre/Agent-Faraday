"""The roster: which helper does which job, as the owner set it.

A job is one of offload's task kinds (`implement`, `review`, ...). The owner can
switch any helper on or off for a job and put the ones that are on in order; the
choice lives in `routing.json` under `roles` and `router.plan` follows it. A job
the owner never touched routes exactly as before.

This module answers the questions the roster page asks: what each job is called,
whether a helper *can* do a job here (and why not), and the whole grid. Nothing
here starts or probes a helper, so the App can ask often.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from . import offload as offload_mod


@dataclass(frozen=True)
class Role:
    name: str
    label: str
    # A writing job reaches only helpers that can edit files; every other job
    # reaches only helpers that provably cannot (`read_only`), as `delegate` does.
    writes: bool


ROLES: tuple[Role, ...] = (
    Role("implement", "Builds features", True),
    Role("mechanical", "Small repetitive edits", True),
    Role("integration", "Hard, high-context work", False),
    Role("review", "Reviews code", False),
    Role("research", "Looks things up", False),
    Role("visual", "Checks how it looks", False),
)
BY_NAME = {role.name: role for role in ROLES}


def label(task: str | None) -> str:
    role = BY_NAME.get(str(task or ""))
    return role.label if role else str(task or "")


def can_review(provider: offload_mod.Provider, cfg: dict[str, Any] | None = None) -> tuple[bool, str]:
    """Whether this helper may be handed a review today.

    A review is a read-only delegation, so only a helper that provably cannot
    edit qualifies.  With *cfg* and a provider that has a ``review:`` block,
    ask ``offload_review.review_capable``: yes gives ``(True, "")``, no gives
    ``(False, <its reason>)``.  Without *cfg*, or for a provider with no
    ``review:`` block, keep today's ``(False, "can't review yet: it can edit
    files")``, so existing callers and tests are unchanged.
    """
    if provider.read_only:
        return True, ""
    if cfg is not None and provider.review is not None:
        from . import offload_review

        capable, why = offload_review.review_capable(cfg, provider)
        return capable, "" if capable else why
    return False, "can't review yet: it can edit files"


def can_fill(provider: offload_mod.Provider, role: str, cfg: dict[str, Any] | None = None) -> tuple[bool, str]:
    """(can it, why not) for one helper and one job, from config alone."""
    job = BY_NAME.get(role)
    if job is None:
        return False, f"unknown job {role!r}"
    if provider.blocked_reason:
        return False, f"blocked: {provider.blocked_reason}"
    if provider.mode != "batch":
        return False, "only works when you type in it"
    if job.writes and provider.read_only:
        return False, "can't edit files"
    if job.name == "review":
        return can_review(provider, cfg=cfg)
    if not job.writes and not provider.read_only:
        return False, "it can edit files, so it only takes building jobs"
    return True, ""


def _last_ok(cfg: dict[str, Any]) -> dict[str, str]:
    try:
        state = offload_mod.load_state(cfg).get("providers") or {}
    except Exception:  # noqa: BLE001 - an unreadable record only means nothing is known to have worked
        return {}
    if not isinstance(state, dict):
        return {}
    return {
        str(name): str(entry.get("last_ok"))
        for name, entry in state.items()
        if isinstance(entry, dict) and entry.get("last_ok")
    }


def _default_plan(cfg: dict[str, Any], routing: dict[str, Any], role: Role) -> dict[str, Any]:
    from . import router as router_mod

    without = {**routing, "roles": {k: v for k, v in (routing.get("roles") or {}).items() if k != role.name}}
    need = ["write"] if role.writes else []
    try:
        return router_mod.plan(
            cfg, need=need, task=role.name, only_read_only=not role.writes, routing=without
        )
    except (router_mod.RoutingError, offload_mod.OffloadError):
        return {"order": [], "skipped": []}


def grid(cfg: dict[str, Any], routing: dict[str, Any] | None = None) -> dict[str, Any]:
    """Every job against every helper, with an honest cell for each."""
    from . import router as router_mod

    routing = routing if routing is not None else router_mod.load_routing()
    roles = routing.get("roles") or {}
    configured = offload_mod.providers(cfg)
    states = {row["name"]: row for row in offload_mod.helper_states(cfg)}
    last_ok = _last_ok(cfg)
    disabled = set(routing.get("disabled") or [])

    helpers = []
    for name, provider in configured.items():
        row = states.get(name) or {}
        helpers.append(
            {
                "name": name,
                "family": provider.family or name,
                "state": row.get("state", ""),
                "reason": row.get("reason", ""),
                "off_everywhere": name in disabled,
                "last_ok": last_ok.get(name, ""),
                "last_ok_words": last_ok.get(name, "")[:10] or "never run here",
            }
        )

    rows = []
    warnings = []
    for role in ROLES:
        custom = role.name in roles
        if custom:
            listed = [str(name) for name in roles.get(role.name) or []]
            unknown = [name for name in listed if name not in configured]
            if unknown:
                warnings.append(
                    f"{role.label}: {', '.join(unknown)} not configured, kept in routing.json and ignored"
                )
            order = [name for name in listed if name in configured]
            skips: dict[str, str] = {}
        else:
            planned = _default_plan(cfg, routing, role)
            # What `delegate` would actually hand out: the router's order, less helpers it refuses.
            order = [
                name
                for name in planned.get("order") or []
                if name in configured and can_fill(configured[name], role.name, cfg=cfg)[0]
            ]
            skips = {
                entry["name"]: entry["reason"]
                for entry in planned.get("skipped") or []
                if entry.get("name")
            }
        cells = {}
        for name, provider in configured.items():
            able, why = can_fill(provider, role.name, cfg=cfg)
            if name in order:
                cell = {"state": "on", "place": order.index(name) + 1, "reason": ""}
                if not able:
                    cell["reason"] = f"on, but can't: {why}"
            elif not able:
                cell = {"state": "cant", "place": None, "reason": why}
            else:
                cell = {"state": "off", "place": None, "reason": skips.get(name, "")}
            cells[name] = cell
        rows.append(
            {
                "role": role.name,
                "label": role.label,
                "writes": role.writes,
                "custom": custom,
                "order": order,
                "cells": cells,
            }
        )
    return {"roles": rows, "helpers": helpers, "warnings": warnings}


def _check_role(role: str) -> Role:
    from . import router as router_mod

    job = BY_NAME.get(str(role))
    if job is None:
        raise router_mod.RoutingError(
            f"unknown job: {role} (known: {', '.join(item.name for item in ROLES)})"
        )
    return job


def set_role(
    cfg: dict[str, Any],
    role: str,
    names: Sequence[str],
    *,
    path: Any = None,
) -> dict[str, Any]:
    """Switch on exactly *names* for *role*, in that order. Returns what was saved and any warnings.

    A helper that can't do the job is still saved (the owner's choice stands),
    with a warning that says why; routing will skip it with that reason.
    """
    from . import router as router_mod

    job = _check_role(role)
    configured = offload_mod.providers(cfg)
    clean = list(dict.fromkeys(str(name).strip() for name in names if str(name).strip()))
    unknown = [name for name in clean if name not in configured]
    if unknown:
        raise router_mod.RoutingError(
            f"no helper named {', '.join(unknown)} (configured: {', '.join(configured)})"
        )
    warnings = []
    for name in clean:
        able, why = can_fill(configured[name], job.name, cfg=cfg)
        if not able:
            warnings.append(f"{name} is on for {job.label}, but can't do it: {why}")
    routing = router_mod.load_routing(path)
    roles = dict(routing.get("roles") or {})
    roles[job.name] = clean
    routing["roles"] = roles
    router_mod.save_routing(routing, path)
    if not clean:
        warnings.append(f"nobody is on for {job.label}: Faraday will refuse to hand this job out")
    return {"ok": True, "role": job.name, "label": job.label, "helpers": clean, "warnings": warnings}


def reset_role(cfg: dict[str, Any], role: str, *, path: Any = None) -> dict[str, Any]:
    """Forget the owner's list for *role*, so it routes by Faraday's default again."""
    from . import router as router_mod

    job = _check_role(role)
    routing = router_mod.load_routing(path)
    roles = dict(routing.get("roles") or {})
    removed = roles.pop(job.name, None)
    routing["roles"] = roles
    router_mod.save_routing(routing, path)
    return {"ok": True, "role": job.name, "label": job.label, "reset": removed is not None}


def describe(cfg: dict[str, Any], routing: dict[str, Any] | None = None) -> str:
    """The grid as plain text, for `faraday roster` and a terminal over SSH."""
    data = grid(cfg, routing)
    lines = []
    for row in data["roles"]:
        source = "your list" if row["custom"] else "Faraday's default"
        on = ", ".join(row["order"]) or "nobody"
        lines.append(f"{row['label']} ({row['role']}), {source}: {on}")
        for name, cell in row["cells"].items():
            if cell["state"] == "on" and cell["reason"]:
                lines.append(f"  {name}: {cell['reason']}")
    lines.append("")
    lines.append("Helpers:")
    for helper in data["helpers"]:
        extra = ", off everywhere" if helper["off_everywhere"] else ""
        lines.append(
            f"  {helper['name']} ({helper['family']}): {helper['reason'] or helper['state']}{extra}; "
            f"last worked {helper['last_ok_words']}"
        )
    for warning in data["warnings"]:
        lines.append(f"warning: {warning}")
    return "\n".join(lines)
