"""Is there a model that can answer? Looked up, never called: nothing is loaded or spent."""
from __future__ import annotations

import json
import urllib.request
from collections.abc import Callable
from typing import Any

from . import model as model_mod

TIMEOUT_S = 1.5


def _installed(host: str) -> set[str]:
    with urllib.request.urlopen(f"{host}/api/tags", timeout=TIMEOUT_S) as response:
        payload = json.loads(response.read(2_000_000))
    return {str(row.get("name")) for row in payload.get("models") or [] if isinstance(row, dict)}


def _openai_installed(base_url: str) -> set[str]:
    with urllib.request.urlopen(f"{base_url.rstrip('/')}/models", timeout=TIMEOUT_S) as response:
        payload = json.loads(response.read(2_000_000))
    return {str(row.get("id")) for row in payload.get("data") or [] if isinstance(row, dict) and row.get("id")}


class SharedProbe:
    """One Ollama lookup per host, shared by every check in one pass; a failure is remembered too."""

    def __init__(self) -> None:
        self._seen: dict[str, tuple[set[str] | None, BaseException | None]] = {}

    def __call__(self, host: str) -> set[str]:
        if host not in self._seen:
            try:
                self._seen[host] = (_installed(host), None)
            except (OSError, ValueError, AttributeError) as exc:
                self._seen[host] = (None, exc)
        value, error = self._seen[host]
        if error is not None:
            raise error
        return value


def _problem(
    cfg: dict[str, Any],
    model: Any,
    installed: Callable[[str], set[str]],
    openai_installed: Callable[[str], set[str]] | None = None,
) -> str:
    """Why this model cannot answer yet; "" when nothing is known to be missing."""
    if isinstance(model, model_mod.OllamaModel):
        wanted = model.model if ":" in model.model.rsplit("/", 1)[-1] else f"{model.model}:latest"
        try:
            names = installed(model.host)
        except (OSError, ValueError, AttributeError):
            return f"Ollama is not answering at {model.host}. Install it from ollama.com, then start it."
        return "" if wanted in names else f"In a terminal, run: ollama pull {model.model}"
    if (
        isinstance(model, model_mod.OpenAICompatModel)
        and not model_mod._is_hosted({"provider": "openai", "base_url": model.base_url})
    ):
        probe_fn = openai_installed or _openai_installed
        try:
            names = probe_fn(model.base_url)
        except (OSError, ValueError, AttributeError):
            return f"Local inference server is not answering at {model.base_url}."
        return "" if model.model in names else f"Model {model.model!r} is not configured at {model.base_url}."
    key = getattr(model, "api_key_env", "")
    if key and not model_mod.resolve_api_key(cfg, key):
        return f"{model.model} needs a key: set {key}, or choose a local model with: faraday models suggest"
    return ""


def status(
    cfg: dict[str, Any],
    installed: Callable[[str], set[str]] | None = None,
    openai_installed: Callable[[str], set[str]] | None = None,
) -> tuple[bool, str]:
    """(ready, what to do). Any one model of the chain being ready is enough."""
    installed = installed or _installed
    try:
        chosen = model_mod.build_model(cfg)
    except model_mod.ModelError:
        return False, "No model is chosen yet. In a terminal, run: faraday models suggest"
    problems = []
    for model in getattr(chosen, "models", [chosen]):
        problem = _problem(cfg, model, installed, openai_installed)
        if not problem:
            return True, ""
        problems.append(problem)
    return False, problems[0]
