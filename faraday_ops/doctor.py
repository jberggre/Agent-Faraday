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
    if sys.platform.startswith("linux"):
        return False, f"no usable sandbox: {why}. Build runs refuse to start until it works; on Ubuntu 24.04 or later run: bash tools/fix_sandbox.sh"
    return False, f"no usable sandbox: {why}"


def check_ollama(cfg: dict[str, Any]) -> tuple[bool, str]:
    host = str(config_mod.get(cfg, "models", "local_ollama_host", default="http://127.0.0.1:11434")).rstrip("/")
    try:
        with urllib.request.urlopen(f"{host}/api/tags", timeout=2) as response:
            return response.status == 200, f"ollama answering at {host}"
    except (OSError, urllib.error.URLError, ValueError) as exc:
        return False, f"ollama not reachable at {host}: {exc}"


def check_llama_cpp(cfg: dict[str, Any]) -> tuple[bool, str]:
    raw = str(config_mod.get(cfg, "models", "local_llama_host", default="") or "").strip().rstrip("/")
    if not raw:
        return True, "llama_cpp not configured"
    root = raw[:-3] if raw.endswith("/v1") else raw
    last_exc: Exception | str = "unexpected HTTP status"
    for path in ("/running", "/health", "/v1/models"):
        try:
            with urllib.request.urlopen(f"{root}{path}", timeout=2) as response:
                if response.status == 200:
                    return True, f"llama_cpp answering at {root}"
                last_exc = f"HTTP {response.status} on {path}"
        except (OSError, urllib.error.URLError, ValueError) as exc:
            last_exc = exc
    return False, f"llama_cpp not reachable at {root}: {last_exc}"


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


def check_memory_export(cfg: dict[str, Any]) -> tuple[bool, str]:
    from . import memory_export

    names = config_mod.get(cfg, "memory", "export_targets", default=[])
    if not isinstance(names, list) or not names:
        return True, "memory export not configured"

    available = memory_export.targets(cfg)
    block = memory_export.render(cfg)
    stale: list[str] = []
    for name in names:
        name = str(name)
        path = available.get(name)
        if path is None:
            stale.append(f"{name}: missing")
            continue
        state = memory_export.check(path, block)
        if state != "ok":
            stale.append(f"{name}: {state}")
    if not stale:
        return True, "all memory export targets up to date"
    return False, f"stale or missing memory export: {', '.join(stale)}"


def check_connect_export(cfg: dict[str, Any]) -> tuple[bool, str]:
    from pathlib import Path

    from . import connect_export
    from . import config as config_mod

    servers = connect_export.shareable(cfg=cfg)
    if not servers:
        return True, "connect export not configured"

    home = Path.home()
    repo = config_mod.REPO_ROOT
    stale: list[str] = []
    existing = False
    for name, target in connect_export.TARGETS.items():
        path = target.path(home, repo)
        if not path.is_file() or not connect_export.in_use(target, path):
            continue
        existing = True
        state = connect_export.check(target, path, servers)
        if state != "ok":
            stale.append(f"{name}: {state}")
    if not existing:
        return True, "connect export not configured"
    if stale:
        return False, f"stale MCP export: {', '.join(stale)}"
    return True, "MCP export up to date"


PROBE_FUNCS: dict[str, Callable[[dict[str, Any]], tuple[bool, str]]] = {
    "python": check_python,
    "config": check_config,
    "data_dir": check_data_dir,
    "sandbox": check_sandbox,
    "ollama": check_ollama,
    "llama_cpp": check_llama_cpp,
    "models": check_models,
    "numpy": check_numpy,
    "plugins": check_plugins,
    "memory_export": check_memory_export,
    "connect_export": check_connect_export,
}
PROBES = tuple(PROBE_FUNCS)

FIXES: dict[str, str] = {
    "python": "Install Python 3.12+ (for example `uv python install 3.12`) and recreate the virtualenv.",
    "config": "Copy `config/config.example.yaml` to `~/.faraday/config.yaml` (or fix the syntax error in your config file).",
    "data_dir": "Create `~/.faraday/data` with write permissions (`mkdir -p ~/.faraday/data`).",
    "sandbox": "Install bubblewrap (`sudo apt install bubblewrap` on Debian/Ubuntu) and run `tools/fix_sandbox.sh` if user namespaces are restricted.",
    "ollama": "Install and start Ollama (`ollama serve`), or configure a hosted OpenAI/Anthropic provider in `config.yaml`.",
    "llama_cpp": "Start `llama-swap` (`systemctl --user start faraday-llama.service`) or clear `models.local_llama_host`.",
    "models": "Run `faraday models suggest` to pick a model for this machine or configure a hosted fallback in `config.yaml`.",
    "numpy": "Install numpy in the virtualenv (`uv pip install numpy`) to enable `faraday eye`.",
    "plugins": "Run `faraday plugins` to inspect the failing plugin entry and fix or remove it.",
    "memory_export": "Run `faraday memory --export` to refresh configured memory export targets.",
    "connect_export": "Run `faraday connect --export` to refresh MCP export target files.",
}


def run_doctor(cfg: dict[str, Any], probes: dict[str, Callable[[], tuple[bool, str]]] | None = None) -> dict[str, Any]:
    checks = []
    for name in PROBES:
        probe = (probes or {}).get(name) or (lambda n=name: PROBE_FUNCS[n](cfg))
        try:
            ok, detail = probe()
        except Exception as exc:  # noqa: BLE001 - a broken probe is a failed check
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        entry: dict[str, Any] = {"name": name, "ok": bool(ok), "required": name in REQUIRED, "detail": detail}
        if not ok:
            if name == "sandbox" and sys.platform == "darwin":
                entry["fix"] = "The macOS sandbox (sandbox-exec) did not pass its self-test. No install is needed; check the detail line above for why."
            else:
                entry["fix"] = FIXES.get(name, f"Check `{name}` configuration.")
        checks.append(entry)
    # Plugin health checks
    from . import plugin_api
    registry = plugin_api.active()
    for c in sorted(registry.checks.values(), key=lambda x: (x.plugin, x.name)):
        try:
            res = c.fn()
        except Exception as exc:  # noqa: BLE001
            res = {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}
        checks.append({
            "name": f"plugin:{c.plugin}:{c.name}",
            "ok": bool(res.get("ok", True)) if isinstance(res, dict) else bool(res),
            "required": False,
            "detail": str(res.get("detail") or "") if isinstance(res, dict) else "",
        })
    return {"ok": all(c["ok"] for c in checks if c["required"]), "checks": checks}
