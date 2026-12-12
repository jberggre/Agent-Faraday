"""Owner-memory trust by model seat.

Decides how much of the owner's memory may reach a model: a local seat gets the
full block, a hosted seat gets nothing unless its config names a trust level.
The lowest trust across every seat a machine (or one run) could reach decides.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from . import config as config_mod
from .workbench import model as workbench_model

TRUST_LEVELS = ("none", "cleaned", "full")


def _rank(level: str) -> int:
    return TRUST_LEVELS.index(level)


def seat_trust(cfg: dict[str, Any], spec: dict[str, Any]) -> str:
    """How much owner memory this seat may see."""
    if "memory_trust" in spec:
        declared = str(spec.get("memory_trust"))
        return declared if declared in TRUST_LEVELS else "none"
    runtime_section = config_mod.get(cfg, "workbench", "runtime", default={}) or {}
    effective = workbench_model.effective_spec(cfg, spec)
    if workbench_model._is_hosted(effective, runtime_section):
        return "none"
    return "full"


def seat_usable(cfg: dict[str, Any], spec: dict[str, Any]) -> bool:
    """Whether this seat can be reached at all (enabled and, if needed, keyed)."""
    if spec.get("enabled") is False:
        return False
    env_name = str(spec.get("api_key_env") or "").strip()
    if env_name and not workbench_model.resolve_api_key(cfg, env_name):
        return False
    return True


def _seat_is_hosted(cfg: dict[str, Any], spec: dict[str, Any]) -> bool:
    runtime_section = config_mod.get(cfg, "workbench", "runtime", default={}) or {}
    return workbench_model._is_hosted(workbench_model.effective_spec(cfg, spec), runtime_section)


def lowest(levels: Iterable[str]) -> str:
    """The lowest trust in `levels`, or "full" when there are none."""
    ranked = [level for level in levels if level in TRUST_LEVELS]
    if not ranked:
        return "full"
    return min(ranked, key=_rank)


def _runtime_fallbacks(runtime_section: dict[str, Any]) -> list[Any]:
    fallbacks = runtime_section.get("fallbacks")
    return fallbacks if isinstance(fallbacks, list) else []


def _fallback_trust(
    cfg: dict[str, Any], spec: Any, runtime_section: dict[str, Any]
) -> str | None:
    """Trust for one runtime fallback, or None when it cannot be reached."""
    if not isinstance(spec, dict) or not seat_usable(cfg, spec):
        return None
    resolved = workbench_model.effective_spec(cfg, spec)
    if workbench_model._is_hosted(resolved, runtime_section) and not runtime_section.get(
        "allow_hosted"
    ):
        return None
    return seat_trust(cfg, spec)


def _has_allow_hosted_in_seats(cfg: dict[str, Any]) -> bool:
    """Check if any seat spec has allow_hosted set."""
    seats = cfg.get("seats", {})
    if not isinstance(seats, dict):
        return False
    providers = seats.get("chat_providers", {})
    if not isinstance(providers, dict):
        return False
    for spec in providers.values():
        if isinstance(spec, dict) and spec.get("allow_hosted"):
            return True
    return False


def machine_trust(cfg: dict[str, Any]) -> str:
    """The lowest trust across every seat this machine could send memory to."""
    try:
        runtime_section = config_mod.get(cfg, "workbench", "runtime", default={}) or {}
        levels = [seat_trust(cfg, {**runtime_section, **workbench_model.effective_spec(cfg, {})})]
        providers = config_mod.get(cfg, "seats", "chat_providers", default={}) or {}
        if isinstance(providers, dict):
            for spec in providers.values():
                if isinstance(spec, dict) and seat_usable(cfg, spec):
                    levels.append(seat_trust(cfg, spec))
        for spec in _runtime_fallbacks(runtime_section):
            trust = _fallback_trust(cfg, spec, runtime_section)
            if trust is not None:
                levels.append(trust)
        result = lowest(levels)
        if _has_allow_hosted_in_seats(cfg):
            result = lowest([result, "none"])
        return result
    except Exception:  # noqa: BLE001 - trust must fail closed
        return "none"


def run_trust(
    cfg: dict[str, Any], chat_spec: dict[str, Any] | None, *, private: bool
) -> str:
    """The lowest trust across the seats a single run could use."""
    if private:
        return "full"
    try:
        spec = chat_spec if isinstance(chat_spec, dict) and chat_spec else {}
        levels = [seat_trust(cfg, spec)]
        fallbacks = spec.get("fallbacks")
        for fallback in fallbacks if isinstance(fallbacks, list) else []:
            if isinstance(fallback, dict) and seat_usable(cfg, fallback):
                levels.append(seat_trust(cfg, fallback))
        runtime_section = config_mod.get(cfg, "workbench", "runtime", default={}) or {}
        for fallback in _runtime_fallbacks(runtime_section):
            trust = _fallback_trust(cfg, fallback, runtime_section)
            if trust is not None:
                levels.append(trust)
        return lowest(levels)
    except Exception:  # noqa: BLE001 - trust must fail closed
        return "none"
