"""Choose an eligible external CLI assistant for a bounded workbench task."""

from __future__ import annotations

import inspect
from collections.abc import Sequence
from typing import Any

from .. import offload as offload_mod
from .. import quota_pools
from .. import router as router_mod
from .tools import ToolError


def choose(
    cfg: dict[str, Any],
    need: Sequence[str],
    provider: str | None,
    task: str | None = None,
    *,
    private: bool = False,
    importance: str | None = "normal",
) -> list[str]:
    """Return eligible providers in routed order, or refuse with skip reasons."""
    workbench = cfg.get("workbench") or {}
    runtime = workbench.get("runtime") if isinstance(workbench, dict) else {}
    if private or (isinstance(runtime, dict) and runtime.get("private")):
        raise ToolError("delegation sends the prompt off this machine; it is refused in a private run")
    configured = offload_mod.providers(cfg)
    writing = "write" in need
    plan_kwargs: dict[str, Any] = {"need": need}
    try:
        params = inspect.signature(router_mod.plan).parameters
    except (TypeError, ValueError):
        params = {}
    if task is not None and "task" in params:
        plan_kwargs["task"] = task
    if importance is not None and "importance" in params:
        plan_kwargs["importance"] = importance
    if "only_read_only" in params:
        plan_kwargs["only_read_only"] = not writing
    routed = router_mod.plan(cfg, **plan_kwargs)
    routed_order = list(routed.get("order") or [])
    routed_skips = {
        entry["name"]: entry["reason"]
        for entry in routed.get("skipped") or []
        if entry.get("name")
    }

    def ineligible(name: str) -> str:
        candidate = configured.get(name)
        if candidate is None:
            return "not configured"
        if getattr(candidate, "blocked_reason", ""):
            return f"blocked: {candidate.blocked_reason}"
        if candidate.mode != "batch":
            return f"{candidate.mode} providers cannot run unattended"
        if writing and candidate.read_only:
            return "read-only provider cannot satisfy write"
        if not writing and not candidate.read_only:
            return "write-capable provider is not eligible for read-only delegation"
        if name not in routed_order:
            return routed_skips.get(name, "not eligible in router plan")
        return ""

    if provider is not None:
        if provider not in configured:
            raise ToolError(
                f"provider {provider!r} is not configured for delegation "
                f"(configured: {', '.join(configured)})"
            )
        reason = ineligible(provider)
        if reason:
            raise ToolError(f"provider {provider!r} is ineligible: {reason}")
        return [provider]

    eligible = [name for name in routed_order if name in configured and not ineligible(name)]
    if eligible:
        if "importance" not in params and importance is not None:
            pools = quota_pools.pool_status(cfg)
            eligible.sort(
                key=lambda name: quota_pools.priority_key(
                    cfg, configured[name], task=task, importance=importance, need=need, pools=pools
                )
            )
        return eligible

    skipped = "; ".join(
        f"{name}: {ineligible(name) or 'not selected'}" for name in configured
    )
    raise ToolError(f"no eligible delegation provider; skipped: {skipped}")


def policy(session: Any, target: str) -> Any:
    """The session's verdict on a delegation: it sends the prompt out (a network call), and a build
    delegation may also change files, so it must pass the write rules as well."""
    decision = session.check("network", target)
    if decision.allowed and target.startswith("build:"):
        decision = session.check("write", target)
    return decision
