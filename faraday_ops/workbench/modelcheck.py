"""Is there a model that can answer? Looked up, never called: nothing is loaded or spent."""
from __future__ import annotations

import json
import urllib.request
from typing import Any

from . import model as model_mod

TIMEOUT_S = 1.5


def _installed(host: str) -> set[str]:
    with urllib.request.urlopen(f"{host}/api/tags", timeout=TIMEOUT_S) as response:
        payload = json.loads(response.read(2_000_000))
    return {str(row.get("name")) for row in payload.get("models") or [] if isinstance(row, dict)}


def _problem(cfg: dict[str, Any], model: Any) -> str:
    """Why this model cannot answer yet; "" when nothing is known to be missing."""
    if isinstance(model, model_mod.OllamaModel):
        wanted = model.model if ":" in model.model.rsplit("/", 1)[-1] else f"{model.model}:latest"
        try:
            names = _installed(model.host)
        except (OSError, ValueError, AttributeError):
            return f"Ollama is not answering at {model.host}. Install it from ollama.com, then start it."
        return "" if wanted in names else f"In a terminal, run: ollama pull {model.model}"
    key = getattr(model, "api_key_env", "")
    if key and not model_mod.resolve_api_key(cfg, key):
        return f"{model.model} needs a key: set {key}, or choose a local model with: faraday models suggest"
    return ""


def status(cfg: dict[str, Any]) -> tuple[bool, str]:
    """(ready, what to do). Any one model of the chain being ready is enough."""
    try:
        chosen = model_mod.build_model(cfg)
    except model_mod.ModelError:
        return False, "No model is chosen yet. In a terminal, run: faraday models suggest"
    problems = []
    for model in getattr(chosen, "models", [chosen]):
        problem = _problem(cfg, model)
        if not problem:
            return True, ""
        problems.append(problem)
    return False, problems[0]
