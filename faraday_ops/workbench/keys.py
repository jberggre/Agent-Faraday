"""API-key inventory for the workbench.

Every key name Faraday may use, whether it is set, and a log of changes.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import offload
from .. import paths


# ---------------------------------------------------------------------------
# Label table: raw env-name → human label
# ---------------------------------------------------------------------------
_LABEL_TABLE: dict[str, str] = {
    "DEEPSEEK_API_KEY": "DeepSeek",
    "OPENROUTER_API_KEY": "OpenRouter free models",
    "GEMINI_API_KEY": "Google Gemini",
    "ANTHROPIC_API_KEY": "Anthropic",
    "OPENAI_API_KEY": "OpenAI",
    "GROQ_API_KEY": "Groq",
    "CEREBRAS_API_KEY": "Cerebras",
    "NVIDIA_API_KEY": "NVIDIA",
    "GITHUB_TOKEN": "GitHub",
    "HA_TOKEN": "Home Assistant",
    "EXA_API_KEY": "Exa",
}

# Built-in names that are always tracked even if nothing references them.
_BUILTIN_NAMES: tuple[str, ...] = (
    "GITHUB_TOKEN",
    "OPENROUTER_API_KEY",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "HA_TOKEN",
    "EXA_API_KEY",
    "DEEPSEEK_API_KEY",
    "GROQ_API_KEY",
    "CEREBRAS_API_KEY",
    "NVIDIA_API_KEY",
)


def _label_for(env_name: str) -> str:
    """Return the human label for *env_name*, falling back to the name itself."""
    return _LABEL_TABLE.get(env_name, env_name)


# ---------------------------------------------------------------------------
# known()
# ---------------------------------------------------------------------------
def known(cfg: dict[str, Any]) -> list[dict]:
    """Every key name Faraday may use, sorted by name.

    Each row is ``{"name", "used_by": [labels], "set": bool,
    "changed_at": str|None, "last_used_ok": str|None}``.
    """
    secrets = offload.read_secrets(cfg)
    env = os.environ

    # Collect all names → used_by labels.
    name_labels: dict[str, list[str]] = {}

    def _add(name: str, label: str) -> None:
        name_labels.setdefault(name, [])
        if label not in name_labels[name]:
            name_labels[name].append(label)

    # (a) chat_providers api_key_env entries.
    seats = cfg.get("seats", {}) or {}
    chat_providers = seats.get("chat_providers") or {}
    for provider_name, spec in chat_providers.items():
        if not isinstance(spec, dict):
            continue
        key_env = spec.get("api_key_env")
        if key_env and isinstance(key_env, str) and key_env.strip():
            label = f"{_label_for(key_env)} (chat model)"
            _add(key_env.strip(), label)

    # Also check runtime api_key_env.
    runtime = cfg.get("workbench", {}).get("runtime", {}) or {}
    rt_key = runtime.get("api_key_env")
    if rt_key and isinstance(rt_key, str) and rt_key.strip():
        _add(rt_key.strip(), f"{_label_for(rt_key.strip())} (helper CLI)")

    # (b) offload helpers env_allow names ending in _KEY or _TOKEN.
    try:
        for prov_name, provider in offload.providers(cfg).items():
            for env_name in provider.env_allow:
                if env_name.endswith("_KEY") or env_name.endswith("_TOKEN"):
                    _add(env_name, f"{_label_for(env_name)} (helper CLI)")
    except offload.OffloadError:
        pass

    # (c) connectors needs.
    try:
        from .. import connectors as conn_mod

        for connector in conn_mod.load():
            for env_name in connector.needs:
                if env_name.endswith("_KEY") or env_name.endswith("_TOKEN"):
                    _add(env_name, f"{connector.name} (add-on)")
    except (conn_mod.ConnectorError, OSError):
        pass

    # (d) built-in names.
    for name in _BUILTIN_NAMES:
        if not name_labels.get(name):
            _add(name, _label_for(name))

    # Build result rows.
    result: list[dict] = []
    for name in sorted(name_labels):
        labels = name_labels[name]
        set_val = bool(secrets.get(name) or env.get(name))
        result.append({
            "name": name,
            "used_by": labels,
            "set": set_val,
            "changed_at": None,
            "last_used_ok": None,
        })

    # Enrich changed_at from the log.
    _enrich_changed(result)

    # Enrich last_used_ok from offload state.
    _enrich_last_used(result, cfg)

    return result


def _enrich_changed(rows: list[dict], log_path: str | os.PathLike[str] | None = None) -> None:
    """Read the key log and set changed_at for each row."""
    try:
        lines = recent(None, log_path=log_path)
    except OSError:
        return
    latest: dict[str, str] = {}
    for entry in lines:
        name = entry.get("name")
        at = entry.get("at")
        if name and at:
            latest[name] = at
    for row in rows:
        row["changed_at"] = latest.get(row["name"])


def _enrich_last_used(rows: list[dict], cfg: dict[str, Any]) -> None:
    """Set last_used_ok from offload state entries."""
    try:
        state = offload.load_state(cfg)
    except (OSError, json.JSONDecodeError):
        return
    try:
        providers_cfg = offload.providers(cfg)
    except offload.OffloadError:
        return
    # Build a map: env_name → provider name for helpers.
    env_to_provider: dict[str, str] = {}
    for pname, prov in providers_cfg.items():
        for env_name in prov.env_allow:
            if env_name.endswith("_KEY") or env_name.endswith("_TOKEN"):
                env_to_provider[env_name] = pname

    # Collect last_ok per env name from state.
    latest_ok: dict[str, str] = {}
    providers_state = state.get("providers", {}) or {}
    for prov_name, entry in providers_state.items():
        if not isinstance(entry, dict):
            continue
        last_ok = entry.get("last_ok")
        if not last_ok:
            continue
        # Find which env_allow names this provider has.
        prov_cfg = providers_cfg.get(prov_name)
        if not prov_cfg:
            continue
        for env_name in prov_cfg.env_allow:
            if env_name.endswith("_KEY") or env_name.endswith("_TOKEN"):
                existing = latest_ok.get(env_name)
                if existing is None or str(last_ok) > str(existing):
                    latest_ok[env_name] = last_ok

    for row in rows:
        name = row["name"]
        # Only set if some helper's env_allow contains this name.
        if name in latest_ok:
            row["last_used_ok"] = latest_ok[name]


# ---------------------------------------------------------------------------
# log_event()
# ---------------------------------------------------------------------------
def log_event(
    cfg: dict[str, Any],
    name: str,
    action: str,
    *,
    log_path: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
) -> None:
    """Append one JSON line to the key log.

    *action* must be ``"added"``, ``"replaced"`` or ``"removed"``.
    The file is created with mode 0o600 and trimmed to the last 500 lines
    after appending.
    """
    if action not in ("added", "replaced", "removed"):
        raise ValueError(f"unknown action {action!r}; must be added, replaced or removed")

    if log_path is None:
        log_path = paths.state_file("key_log.jsonl")
    log_path = Path(log_path)

    ts = (now or datetime.now(UTC)).isoformat()
    entry = json.dumps({"at": ts, "name": name, "action": action}, ensure_ascii=False)

    # Ensure parent directory exists.
    log_path.parent.mkdir(parents=True, exist_ok=True)

    # Write with restrictive permissions.
    fd = os.open(str(log_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(entry + "\n")
    except Exception:
        os.close(fd)
        raise

    # Trim to last 500 lines.
    _trim_log(log_path)


def _trim_log(path: Path) -> None:
    """Keep only the last 500 lines of *path*."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    if len(lines) > 500:
        kept = lines[-500:]
        tmp = path.with_suffix(".tmp")
        tmp.write_text("\n".join(kept) + "\n", encoding="utf-8")
        tmp.replace(path)


# ---------------------------------------------------------------------------
# recent()
# ---------------------------------------------------------------------------
def recent(cfg: dict[str, Any], limit: int = 50, *, log_path: str | os.PathLike[str] | None = None) -> list[dict]:
    """Newest-first entries from the key log.

    Bad lines are skipped; a missing file gives ``[]``.
    """
    if log_path is None:
        log_path = paths.state_file("key_log.jsonl")
    log_path = Path(log_path)

    try:
        text = log_path.read_text(encoding="utf-8")
    except OSError:
        return []

    entries: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict) and "name" in entry and "action" in entry:
            entries.append(entry)

    # Newest first.
    entries.reverse()
    return entries[:limit]
