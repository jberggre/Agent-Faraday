"""Provider registry: config entry in, normalised ProviderUsage out."""

from __future__ import annotations

import re

from .adapters import antigravity, claude, codex, copilot, cursor, freebuff
from .adapters.base import ProviderError, sanitize_detail
from .model import ProviderUsage

DEFAULT_LABELS = {
    "freebuff": "Freebuff",
    "copilot": "GitHub Copilot",
    "claude": "Claude",
    "antigravity": "Antigravity",
    "codex": "Codex",
    "cursor": "Cursor",
}

TYPES = {
    "freebuff": freebuff.fetch,
    "copilot": copilot.fetch,
    "claude": claude.fetch,
    "antigravity": antigravity.fetch,
    "codex": codex.fetch,
    "cursor": cursor.fetch,
}


def provider_label(spec: dict) -> str:
    label = str(spec.get("label") or "").strip()
    if label:
        return label
    kind = str(spec.get("type") or "").strip().lower()
    return DEFAULT_LABELS.get(kind, kind.title() or "Provider")


def make_id(spec: dict, index: int, used: set[str]) -> str:
    raw = str(spec.get("id") or spec.get("type") or spec.get("label") or f"provider{index + 1}")
    slug = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-") or f"provider{index + 1}"
    candidate, suffix = slug, 2
    while candidate in used:
        candidate = f"{slug}-{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def fetch_provider(spec: dict) -> ProviderUsage:
    provider_id = str(spec.get("id") or "")
    label = provider_label(spec)
    kind = str(spec.get("type") or "").strip().lower()
    fetcher = TYPES.get(kind)
    try:
        if fetcher is None:
            raise ProviderError(
                f"Unknown provider type '{kind or '?'}'",
                "Use one of: " + ", ".join(sorted(TYPES)) + ".",
            )
        usage = fetcher(spec)
    except ProviderError as exc:
        usage = ProviderUsage(provider_id=provider_id, label=label, error=exc.message, hint=exc.hint)
    except Exception as exc:  # noqa: BLE001 - never let one provider blank the whole refresh
        detail = sanitize_detail(f"{type(exc).__name__}: {exc}") or "No detail available."
        usage = ProviderUsage(
            provider_id=provider_id,
            label=label,
            error=f"Unexpected error: {detail}",
            hint="Sign in again with the provider's own CLI, then check again.",
        )
    usage.provider_id = provider_id
    usage.label = label
    return usage
