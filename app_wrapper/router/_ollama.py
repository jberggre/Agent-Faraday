"""Shared Ollama model resolution and generation helpers for app_wrapper."""
from __future__ import annotations

from typing import Any

import httpx

_EMBED_MARKERS = ("embed", "bge-", "minilm", "mxbai")
_FAST_PREFERENCE = ("gemma4:12b", "deepseek-r1:14b", "gemma4:26b-a4b", "qwen4:35b-a3b")


def is_embedding_model(name: str) -> bool:
    """Return True if *name* looks like a text embedding model unsuitable for chat."""
    lowered = str(name or "").strip().lower()
    return any(tok in lowered for tok in _EMBED_MARKERS)


async def fetch_ollama_models(
    endpoint: str,
    *,
    http_client: httpx.AsyncClient | None = None,
    timeout_s: float = 2.0,
) -> list[str]:
    """Return available non-embedding model names from Ollama `/api/tags`."""
    url = f"{endpoint.rstrip('/')}/api/tags"
    try:
        if http_client is not None:
            resp = await http_client.get(url, timeout=timeout_s)
        else:
            async with httpx.AsyncClient(timeout=timeout_s) as client:
                resp = await client.get(url)
        if resp.status_code != 200:
            return []
        raw = resp.json().get("models", [])
        return [
            str(m.get("name") or "").strip()
            for m in raw
            if isinstance(m, dict) and m.get("name") and not is_embedding_model(str(m.get("name")))
        ]
    except Exception:  # noqa: BLE001 - optional probe falls back cleanly
        return []


def pick_best_model(preferred: str, available: list[str]) -> str:
    """Pick exact match -> prefix match -> fast preference -> first non-embedding model -> *preferred*."""
    pref = str(preferred or "").strip()
    if not available:
        return pref or "gemma4:12b"
    pref_l = pref.lower()
    for name in available:
        if name.lower() == pref_l:
            return name
    if pref_l:
        for name in available:
            if name.lower().startswith(f"{pref_l}:") or name.lower().startswith(pref_l):
                return name
    for cand in _FAST_PREFERENCE:
        for name in available:
            if name.lower() == cand:
                return name
    return available[0]


async def resolve_ollama_model(
    endpoint: str,
    preferred: str,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> str:
    """Query Ollama `/api/tags` and resolve the best non-embedding model."""
    available = await fetch_ollama_models(endpoint, http_client=http_client)
    return pick_best_model(preferred, available)


async def post_ollama_generate(
    endpoint: str,
    payload: dict[str, Any],
    *,
    http_client: httpx.AsyncClient | None = None,
    timeout_s: float = 30.0,
) -> httpx.Response:
    """POST to `/api/generate` with `think=False`, retrying once without `think` on HTTP 400."""
    url = f"{endpoint.rstrip('/')}/api/generate"
    with_think = {"think": False, **payload}

    async def _post(body: dict[str, Any]) -> httpx.Response:
        if http_client is not None:
            return await http_client.post(url, json=body, timeout=timeout_s)
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            return await client.post(url, json=body)

    resp = await _post(with_think)
    if resp.status_code == 400 and "think" in with_think:
        resp = await _post(dict(payload))
    return resp
