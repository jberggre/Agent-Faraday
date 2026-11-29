"""`faraday doctor`: does this machine have what Faraday needs, and what is missing?

Required checks (python, config) decide the exit code. Everything else is a
warning: a machine with no Ollama, no sandbox or no display is a valid place to
run `faraday check` or read the docs, and the report says exactly what it lacks.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from . import config as config_mod

REQUIRED = {"python", "config"}


def check_python(cfg: dict[str, Any]) -> tuple[bool, str]:
    ok = sys.version_info >= (3, 12)
    return ok, f"python {sys.version_info.major}.{sys.version_info.minor} (needs 3.12+)"


def check_config(cfg: dict[str, Any]) -> tuple[bool, str]:
    """Actually load the config file; `_source_path` being set proves nothing."""
    if cfg.get("_config_error"):
        return False, str(cfg["_config_error"])
    try:
        config_mod.load(cfg.get("_source_path"))
    except config_mod.ConfigError as exc:
        return False, str(exc)
    return True, "config loads"


def check_data_dir(cfg: dict[str, Any]) -> tuple[bool, str]:
    path = config_mod.data_dir(cfg)
    writable = path.is_dir() and os.access(path, os.W_OK)
    return writable, f"{path} {'is writable' if writable else 'is missing or not writable'}"


def check_sandbox(cfg: dict[str, Any]) -> tuple[bool, str]:
    from .workbench import sandbox

    ok = sandbox.available()
    if ok:
        return True, "bubblewrap sandbox usable"
    _usable, why = sandbox.diagnose()
    return False, f"no usable sandbox: {why}"


def check_ollama(cfg: dict[str, Any]) -> tuple[bool, str]:
    host = str(config_mod.get(cfg, "models", "local_ollama_host", default="http://127.0.0.1:11434")).rstrip("/")
    try:
        with urllib.request.urlopen(f"{host}/api/tags", timeout=2) as response:
            return response.status == 200, f"ollama answering at {host}"
    except (OSError, urllib.error.URLError, ValueError) as exc:
        return False, f"ollama not reachable at {host}: {exc}"


def check_models(cfg: dict[str, Any]) -> tuple[bool, str]:
    """Can this machine run a local worker model at all? A warning, never a failure."""
    from . import hardware, modelplan

    plan = modelplan.recommend(hardware.detect(), modelplan.load_catalog())
    worker = plan.picks.get("worker")
    if worker is None:
        return False, "no local model fits the worker role on this hardware; a hosted model is needed (see `faraday models suggest`)"
    return True, f"best local worker: {worker.entry.id} ({worker.fit.level}, {worker.entry.evidence['status']})"


def check_numpy(cfg: dict[str, Any]) -> tuple[bool, str]:
    ok = importlib.util.find_spec("numpy") is not None
    return ok, "numpy present (the eye)" if ok else "numpy missing: `faraday eye` will not draw"


def check_plugins(cfg: dict[str, Any]) -> tuple[bool, str]:
    from . import plugin_api
    from . import plugin_config

    registry = plugin_api.load_plugins(cfg)
    failed = [r for r in registry.report if not r["ok"]]
    _, config_errors = plugin_config.apply(cfg, registry)
    parts: list[str] = []
    if failed:
        parts.append("; ".join(f"{r['name']}: {r['error']}" for r in failed))
    if config_errors:
        parts.append("config errors: " + "; ".join(config_errors))
    if not parts:
        return True, "all plugins loaded"
    return False, "; ".join(parts)


PROBE_FUNCS: dict[str, Callable[[dict[str, Any]], tuple[bool, str]]] = {
    "python": check_python,
    "config": check_config,
    "data_dir": check_data_dir,
    "sandbox": check_sandbox,
    "ollama": check_ollama,
    "models": check_models,
    "numpy": check_numpy,
    "plugins": check_plugins,
}
PROBES = tuple(PROBE_FUNCS)


def run_doctor(cfg: dict[str, Any], probes: dict[str, Callable[[], tuple[bool, str]]] | None = None) -> dict[str, Any]:
    checks = []
    for name in PROBES:
        probe = (probes or {}).get(name) or (lambda n=name: PROBE_FUNCS[n](cfg))
        try:
            ok, detail = probe()
        except Exception as exc:  # noqa: BLE001 - a broken probe is a failed check
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        checks.append({"name": name, "ok": bool(ok), "required": name in REQUIRED, "detail": detail})
    return {"ok": all(c["ok"] for c in checks if c["required"]), "checks": checks}
