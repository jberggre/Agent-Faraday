"""Declarative configuration helpers for app_wrapper."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DEFAULT_REGISTRY_PATH = Path(__file__).resolve().parent / "registry.json"


def load_registry(path: Path | str | None = None) -> dict[str, Any]:
    """Load the declarative app registry JSON."""
    target = Path(path) if path is not None else DEFAULT_REGISTRY_PATH
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("apps"), dict):
        raise ValueError(f"Invalid app_wrapper registry structure in {target}")
    return data
