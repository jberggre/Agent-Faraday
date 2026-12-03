"""Plan which quick-help helpers to try for a given kind.

The plan walks the configured (or default) order for *kind*, checks each helper's
state and provider capabilities, and returns two lists: usable names in order and
skipped (name, reason) pairs.
"""

from __future__ import annotations

KINDS = ("answer", "search", "code")
DEFAULT_ORDER = {
    "search": ["gemini", "gemini-alt", "copilot"],
    "answer": ["copilot", "gemini", "opencode-zen", "qwen"],
    "code": ["copilot", "gemini", "opencode-zen", "qwen"],
}
READ_ONLY_VARIANT = {"copilot": "copilot-review"}


def timeout_s(cfg: dict) -> float:
    """Return the quick-help timeout in seconds.

    Reads ``cfg["workbench"]["quick_help"]["timeout_s"]``; falls back to 120.0
    when the key is missing, non-numeric, or less than 1.
    """
    try:
        val = cfg.get("workbench", {}).get("quick_help", {}).get("timeout_s")
        num = float(val)
        if num < 1:
            return 120.0
        return num
    except (TypeError, ValueError):
        return 120.0


def plan(cfg: dict, kind: str) -> tuple[list[str], list[tuple[str, str]]]:
    """Return (usable_names_in_order, skipped_list).

    usable_names_in_order: provider names that are ready and read-only.
    skipped_list: [(name, reason), ...] for helpers that were skipped.
    """
    from .. import offload as offload_mod
    from .tools import ToolError

    if kind not in KINDS:
        raise ToolError(f"unknown quick_help kind {kind!r}; expected one of {KINDS}")

    # Get order from config or default
    try:
        order = cfg["workbench"]["quick_help"]["order"][kind]
    except (KeyError, TypeError):
        order = DEFAULT_ORDER[kind]

    # helper_states returns a list of dicts; build a name→row mapping
    states_rows = offload_mod.helper_states(cfg)
    states = {row["name"]: row for row in states_rows}
    providers = offload_mod.providers(cfg)

    usable: list[str] = []
    skipped: list[tuple[str, str]] = []

    for name in order:
        # Name mapping: if READ_ONLY_VARIANT has this name and the variant is
        # in providers, ALWAYS use the variant before checking state/read_only.
        actual_name = name
        provider = providers.get(name)
        if name in READ_ONLY_VARIANT:
            variant_name = READ_ONLY_VARIANT[name]
            if variant_name in providers:
                actual_name = variant_name
                provider = providers[variant_name]

        # Provider missing → skip under original order name
        if provider is None:
            skipped.append((name, "not configured"))
            continue

        # Check helper state (use actual_name for the lookup)
        entry = states.get(actual_name)
        if entry is None or entry.get("state") != "ready":
            reason = entry.get("reason", "unknown") if entry else "unknown"
            skipped.append((name, reason))
            continue

        # Check read_only capability
        if not getattr(provider, "read_only", False):
            skipped.append((name, "can write files; not used for quick help"))
            continue

        usable.append(actual_name)

    return (usable, skipped)
