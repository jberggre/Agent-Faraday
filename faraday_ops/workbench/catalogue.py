"""What this install can answer with, grouped by provider.

The catalogue is built from the runtime spec and the configured seats; the
local Ollama tags are added when that server answers. Nothing here starts a
model: availability is a probe plus the same checks a run makes before it
uses a spec.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Callable

from .. import config as config_mod
from .model import _is_hosted, effective_spec, resolve_api_key

PROVIDERS = {
    "ollama": "This computer",
    "openai": "OpenAI-compatible",
    "anthropic": "Claude",
}
ORDER = ("ollama", "openai", "anthropic")
PROBE_TIMEOUT = 1.0


def _section(cfg: dict[str, Any], *parts: str, default: Any = None) -> Any:
    return config_mod.get(cfg, *parts, default=default)


def _runtime(cfg: dict[str, Any]) -> dict[str, Any]:
    runtime = _section(cfg, "workbench", "runtime", default={}) or {}
    return dict(runtime) if isinstance(runtime, dict) else {}


def local_tags(
    cfg: dict[str, Any],
    timeout: float = PROBE_TIMEOUT,
    *,
    installed: Callable[[str], set[str]] | None = None,
) -> list[str]:
    """The model names Ollama reports, or [] when it is not answering."""
    host = str(
        _section(cfg, "models", "local_ollama_host", default="http://127.0.0.1:11434")
    ).rstrip("/")
    if not host.startswith(("http://", "https://")):
        return []
    if installed is not None:
        try:
            return sorted(installed(host))
        except (OSError, ValueError, AttributeError):
            return []
    try:
        with urllib.request.urlopen(f"{host}/api/tags", timeout=timeout) as response:
            payload = json.load(response)
    except (OSError, urllib.error.URLError, ValueError, json.JSONDecodeError):
        return []
    items = payload.get("models") if isinstance(payload, dict) else None
    names: list[str] = []
    for item in items or []:
        name = str((item or {}).get("name") or "").strip()
        if name and name not in names:
            names.append(name)
    return names


def _specs(cfg: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Every chat spec this install knows, with the seat it belongs to."""
    runtime = _runtime(cfg)
    found: list[tuple[str, dict[str, Any]]] = []
    if runtime.get("model"):
        found.append(("Front desk", dict(runtime)))
    seats = _section(cfg, "seats", "seats", default={}) or {}
    providers = _section(cfg, "seats", "chat_providers", default={}) or {}
    if isinstance(seats, dict) and isinstance(providers, dict):
        for name, seat in seats.items():
            members = (seat or {}).get("chat") if isinstance(seat, dict) else None
            for member in members or []:
                key = str(member)[5:] if str(member).startswith("chat:") else ""
                spec = providers.get(key)
                if isinstance(spec, dict):
                    found.append((str(name), {**runtime, **spec}))
    return found


def _provider(spec: dict[str, Any]) -> str:
    return str(spec.get("provider") or "ollama").strip().lower()


def _why(cfg: dict[str, Any], spec: dict[str, Any], local_up: bool) -> str:
    """Why this entry cannot be used right now, or "" when it can."""
    provider = _provider(spec)
    if provider not in PROVIDERS:
        return f"unknown provider {provider!r}"
    if provider == "ollama":
        host = str(effective_spec(cfg, spec).get("host") or "").rstrip("/")
        if host and host not in ("http://127.0.0.1:11434", "http://localhost:11434"):
            return "" # a remote Ollama server is not this machine to probe
        return "" if local_up else "Ollama is not answering on this computer"
    if not resolve_api_key(cfg, str(spec.get("api_key_env") or "")):
        return "No API key is set for this provider"
    return ""


def catalogue(cfg: dict[str, Any], *, probe: bool = True) -> dict[str, Any]:
    """Providers with their models, what is usable, and why not."""
    tags = local_tags(cfg) if probe else []
    local_up = bool(tags)
    runtime = _runtime(cfg)
    groups: dict[str, list[dict[str, Any]]] = {name: [] for name in ORDER}
    seen: set[str] = set()
    for seat, raw in _specs(cfg):
        spec = effective_spec(cfg, raw)
        provider = _provider(spec)
        model = str(spec.get("model") or "").strip()
        if provider not in groups or not model:
            continue
        model_id = f"{provider}:{model}"
        if model_id in seen:
            continue
        seen.add(model_id)
        why = _why(cfg, spec, local_up)
        groups[provider].append({
            "id": model_id,
            "provider": provider,
            "model": model,
            "label": model,
            "seat": seat,
            "hosted": _is_hosted(spec, runtime),
            "available": not why,
            "reason": why,
        })
    for tag in tags:
        model_id = f"ollama:{tag}"
        if model_id in seen:
            continue
        seen.add(model_id)
        groups["ollama"].append({
            "id": model_id,
            "provider": "ollama",
            "model": tag,
            "label": tag,
            "seat": "",
            "hosted": False,
            "available": True,
            "reason": "",
        })
    providers = []
    for name in ORDER:
        models = sorted(groups[name], key=lambda item: item["model"].lower())
        reasons = [item["reason"] for item in models if item["reason"]]
        providers.append({
            "id": name,
            "label": PROVIDERS[name],
            "hosted": name != "ollama",
            "available": any(item["available"] for item in models),
            "reason": "" if any(item["available"] for item in models)
            else (reasons[0] if reasons else "No model is configured"),
            "models": models,
        })
    return {"ok": True, "providers": providers}


def pin(cfg: dict[str, Any], model_id: str) -> dict[str, Any] | None:
    """The spec for a catalogue id, keeping the provider's own settings."""
    provider, _, model = str(model_id or "").partition(":")
    provider = provider.strip().lower()
    model = model.strip()
    if provider not in PROVIDERS or not model:
        return None
    base: dict[str, Any] | None = None
    for _seat, raw in _specs(cfg):
        spec = effective_spec(cfg, raw)
        if _provider(spec) == provider:
            base = spec
            break
    if base is None:
        base = {"provider": provider}
    spec = dict(base)
    spec["provider"] = provider
    spec["model"] = model
    spec.pop("fallbacks", None)
    return spec


def provider_of(cfg: dict[str, Any], spec: dict[str, Any]) -> str:
    return _provider(effective_spec(cfg, spec))
