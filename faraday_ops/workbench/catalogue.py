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
    "llama_cpp": "llama.cpp (local)",
    "openai": "OpenAI-compatible",
    "anthropic": "Claude",
}
ORDER = ("ollama", "llama_cpp", "openai", "anthropic")
PROBE_TIMEOUT = 1.0


def _section(cfg: dict[str, Any], *parts: str, default: Any = None) -> Any:
    return config_mod.get(cfg, *parts, default=default)


def _runtime(cfg: dict[str, Any]) -> dict[str, Any]:
    runtime = _section(cfg, "workbench", "runtime", default={}) or {}
    return dict(runtime) if isinstance(runtime, dict) else {}


_EMBEDDING_PREFIXES = (
    "nomic-embed",
    "mxbai-embed",
    "all-minilm",
    "snowflake-arctic-embed",
    "bge-",
    "qwen3-embedding",
    "embeddinggemma",
)
_EMBEDDING_FAMILIES = frozenset({"nomic-bert"})


def _is_embedding_name(name: str) -> bool:
    base = name.strip().lower().split(":", 1)[0].rsplit("/", 1)[-1]
    return base.startswith(_EMBEDDING_PREFIXES)


def _is_embedding_item(item: dict[str, Any], name: str) -> bool:
    raw_caps = item.get("capabilities")
    caps = [str(c).strip().lower() for c in raw_caps] if isinstance(raw_caps, list) else []
    if "completion" in caps:
        return False
    if "embedding" in caps:
        return True
    details = item.get("details") if isinstance(item.get("details"), dict) else {}
    families = [str(details.get("family") or "").strip().lower()]
    raw_families = details.get("families")
    if isinstance(raw_families, list):
        families.extend(str(f).strip().lower() for f in raw_families if f)
    if any(f in _EMBEDDING_FAMILIES for f in families):
        return True
    return _is_embedding_name(name)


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
            return sorted(name for name in installed(host) if not _is_embedding_name(name))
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
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or _is_embedding_item(item, name):
            continue
        if name not in names:
            names.append(name)
    return names


def local_sizes(
    cfg: dict[str, Any],
    fetch: Callable[[str], dict] | None = None,
) -> dict[str, float]:
    """GET <models.local_ollama_host>/api/tags; map name to size in MB.

    *fetch* is an injectable function(url) -> dict for tests; default uses
    urllib.request.urlopen with a 1 s timeout. Returns {} on any error.
    """
    host = str(
        _section(cfg, "models", "local_ollama_host", default="http://127.0.0.1:11434")
    ).rstrip("/")
    if not host.startswith(("http://", "https://")):
        return {}
    url = f"{host}/api/tags"
    if fetch is not None:
        try:
            payload = fetch(url)
        except (OSError, ValueError, KeyError, TypeError):
            return {}
    else:
        try:
            with urllib.request.urlopen(url, timeout=1.0) as response:
                payload = json.load(response)
        except (OSError, urllib.error.URLError, ValueError, json.JSONDecodeError):
            return {}
    items = payload.get("models") if isinstance(payload, dict) else None
    result: dict[str, float] = {}
    for item in items or []:
        name = str((item or {}).get("name") or "").strip()
        size = (item or {}).get("size")
        if name and size is not None:
            try:
                result[name] = float(size) / 1e6
            except (TypeError, ValueError):
                pass
    return result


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
    if provider == "llama_cpp":
        resolved = effective_spec(cfg, spec)
        base = str(resolved.get("base_url") or "").strip()
        if not base.startswith(("http://", "https://")):
            return "No base URL is configured for llama_cpp"
        if not _is_hosted(resolved, _runtime(cfg)):
            return ""
        return "" if resolve_api_key(cfg, str(spec.get("api_key_env") or "")) else "No API key is set for this provider"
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
            "hosted": name not in ("ollama", "llama_cpp"),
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
