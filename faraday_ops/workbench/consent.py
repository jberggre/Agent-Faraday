"""Per-project memory of which cloud helpers the owner has allowed.

Sending a prompt to a cloud helper (Copilot, OpenCode and so on) leaves the machine, so
the first delegation to each helper in each project asks. A yes is remembered for that
project and helper only. Antigravity has no read-only mode, so it asks every time.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .. import config as config_mod
from .. import memoryfiles

NEVER_REMEMBERED = frozenset({"antigravity"})


def path(cfg: dict[str, Any]) -> Path:
    return config_mod.data_dir(cfg) / "delegate_consent.json"


def _key(workspace: str) -> str:
    try:
        return str(Path(workspace).expanduser().resolve())
    except (OSError, RuntimeError):
        return str(workspace)


def _load(cfg: dict[str, Any]) -> dict[str, list[str]]:
    try:
        raw = json.loads(path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): [str(x) for x in v] for k, v in raw.items() if isinstance(v, list)}


def _name(provider: str) -> str:
    return str(provider or "").strip().lower()


def _entry(provider: str, mode: str) -> str:
    return provider if mode == "ask" else f"{mode}:{provider}"


def granted(cfg: dict[str, Any], workspace: str, provider: str, mode: str = "ask") -> bool:
    provider = _name(provider)
    if provider in NEVER_REMEMBERED or not workspace:
        return False
    return _entry(provider, mode) in _load(cfg).get(_key(workspace), [])


def grant(cfg: dict[str, Any], workspace: str, provider: str, mode: str = "ask") -> None:
    provider = _name(provider)
    if provider in NEVER_REMEMBERED or not workspace or not provider:
        return
    data = _load(cfg)
    names = data.setdefault(_key(workspace), [])
    entry = _entry(provider, mode)
    if entry not in names:
        names.append(entry)
        target = path(cfg)
        target.parent.mkdir(parents=True, exist_ok=True)
        memoryfiles.write_private(target, json.dumps(data, indent=2, sort_keys=True) + "\n")
