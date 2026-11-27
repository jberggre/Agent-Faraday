"""Text embeddings from the local Ollama daemon.

`nomic-embed-text` is the configured model (`config/config.yaml`,
`storage.embedding_model`). Two endpoints have to be supported because Ollama
renamed the route: `/api/embed` (0.4+) takes `input` and returns `embeddings`,
`/api/embeddings` takes `prompt` and returns one `embedding`.

Nothing here retries silently or pads a short vector. A failed embed raises, and
the caller decides whether the rule is stored without a vector.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

DEFAULT_MODEL = "nomic-embed-text"
DEFAULT_HOST = "http://127.0.0.1:11434"
HOST_ENV = "FARADAY_OLLAMA_HOST"


class EmbedError(RuntimeError):
    """The embedding service is unreachable, or answered with something unusable."""


def _host(host: str | None) -> str:
    return (host or os.environ.get(HOST_ENV) or DEFAULT_HOST).rstrip("/")


def _post(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise EmbedError(f"{url} returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise EmbedError(f"embedding service unreachable at {url}: {exc}") from exc
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError as exc:
        raise EmbedError(f"{url} returned a non-JSON body: {exc}") from exc
    if not isinstance(parsed, dict):
        raise EmbedError(f"{url} returned {type(parsed).__name__}, expected an object")
    return parsed


def _coerce(value: Any) -> list[float]:
    if not isinstance(value, list) or not value:
        raise EmbedError("the embedding service returned no vector")
    try:
        vector = [float(item) for item in value]
    except (TypeError, ValueError) as exc:
        raise EmbedError(f"the embedding vector is not numeric: {exc}") from exc
    return vector


def embed(
    text: str,
    *,
    model: str = DEFAULT_MODEL,
    host: str | None = None,
    timeout: float = 30.0,
) -> list[float]:
    """One text, one vector. Raises EmbedError rather than returning a guess."""
    if not (text or "").strip():
        raise EmbedError("cannot embed empty text")
    base = _host(host)

    try:
        parsed = _post(f"{base}/api/embed", {"model": model, "input": text}, timeout)
    except EmbedError:
        parsed = {}
    embeddings = parsed.get("embeddings")
    if isinstance(embeddings, list) and embeddings:
        return _coerce(embeddings[0])

    # Ollama < 0.4 route.
    parsed = _post(f"{base}/api/embeddings", {"model": model, "prompt": text}, timeout)
    return _coerce(parsed.get("embedding"))
