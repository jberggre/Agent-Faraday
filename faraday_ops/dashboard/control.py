"""What the dashboard is allowed to do, kept out of the Textual app.

A terminal UI is a bad place to keep the rules. Every action here is a plain
function that takes a config, does one thing through the module that owns it, and
returns a report. The app is a view over these functions; the suite tests them
without a terminal.

Two boundaries:

* a daemon edit goes `daemons.json` -> `units.apply`, which restarts exactly the
  units whose files changed;
* `systemctl` is always `--user`. There is no code path here for the system bus.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .. import authwatch as authwatch_mod
from .. import config as config_mod
from .. import daemon as daemon_mod
from .. import offload as offload_mod
from .. import router as router_mod
from .. import units as units_mod

Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]
VERBS = {"start": "start", "stop": "stop", "restart": "restart"}
MAX_LOGS = 200


class ControlError(RuntimeError):
    """The dashboard asked for something it may not do."""


def _default_runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, capture_output=True, text=True, timeout=45, stdin=subprocess.DEVNULL, check=False
    )


def _systemctl(runner: Runner | None, *args: str) -> dict[str, Any]:
    call = runner or _default_runner
    # One manager seam, shared with `units`: a drill can point both at the same
    # stand-in instead of only one half of the dashboard honouring it.
    result = call([*units_mod.systemctl_command(), *args])
    return {
        "ok": result.returncode == 0,
        "returncode": result.returncode,
        "stdout": (result.stdout or "").strip()[:2000],
        "stderr": (result.stderr or "").strip()[:2000],
    }


def _specs() -> list[units_mod.DaemonSpec]:
    specs = units_mod.load()
    if specs:
        return specs
    return [
        units_mod.DaemonSpec(
            name="daemon",
            command=(".venv/bin/python", "-m", "faraday_ops", "daemon", "run"),
            cwd=str(config_mod.REPO_ROOT),
            description="Faraday daemon (queue tick, goals, budget, leased sprints)",
            gpu_policy="cpu_only",
        )
    ]


def current(name: str) -> dict[str, Any]:
    """One declared daemon as the editor shows it; unknown is a refusal."""
    return units_mod.find(_specs(), name).as_dict()


def _merge(
    specs: list[units_mod.DaemonSpec], name: str, changes: dict[str, Any]
) -> units_mod.DaemonSpec:
    """Apply field changes to the declaration and validate the whole result."""
    current = units_mod.find(specs, name)
    payload = current.as_dict()
    for key, value in changes.items():
        if key == "cadence" and isinstance(value, dict):
            payload["cadence"] = {**payload["cadence"], **value}
        elif key in payload:
            payload[key] = value
        else:
            raise ControlError(f"{name} has no field {key!r}")
    return units_mod.parse_daemon(payload)


def _preflight(specs: list[units_mod.DaemonSpec], updated: units_mod.DaemonSpec) -> list[units_mod.DaemonSpec]:
    """Render the prospective declaration before anything is written.

    `parse_daemon` cannot know whether a relative command has an absolute `cwd`;
    that only fails in `exec_start` while rendering. Rendering here means such a
    refusal leaves `daemons.json` exactly as it was.
    """
    saved = units_mod.upsert(specs, updated)
    units_mod.expected_files(saved)
    return saved


def validate(name: str, **changes: Any) -> dict[str, Any]:
    """What a change would become, with no write and no apply.

    The editor calls this before it closes, so a bad cadence, command or
    unrenderable unit is shown in the modal and the declaration is never
    touched.
    """
    specs = _specs()
    updated = _merge(specs, name, changes)
    _preflight(specs, updated)
    return updated.as_dict()


def edit(
    name: str,
    *,
    run: bool = True,
    runner: Runner | None = None,
    unit_dir: str | Path | None = None,
    user_dir: str | Path | None = None,
    systemctl: tuple[str, ...] | None = None,
    **changes: Any,
) -> dict[str, Any]:
    """Change one declared field, validate the whole declaration, then apply."""
    specs = _specs()
    updated = _merge(specs, name, changes)
    saved = _preflight(specs, updated)
    units_mod.save(saved)
    report = units_mod.apply(
        saved,
        run=run,
        runner=runner,
        unit_dir=unit_dir,
        user_dir=user_dir,
        systemctl=systemctl,
    )
    return {"ok": not report.failed, "daemon": name, "changes": changes, "apply": report.as_dict()}


def set_cadence(
    name: str,
    tier: str,
    *,
    at: str | None = None,
    interval: str | None = None,
    run: bool = True,
    unit_dir: str | Path | None = None,
    user_dir: str | Path | None = None,
    systemctl: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    cadence: dict[str, str] = {"tier": tier}
    if at:
        cadence["at"] = at
    if interval:
        cadence["interval"] = interval
    return edit(
        name,
        cadence=cadence,
        run=run,
        unit_dir=unit_dir,
        user_dir=user_dir,
        systemctl=systemctl,
    )


def action(name: str, verb: str, *, runner: Runner | None = None) -> dict[str, Any]:
    """Start, stop or restart one declared unit. `run-now` starts it once."""
    if verb in ("run-now", "run_now", "n"):
        verb = "start"
    if verb not in VERBS:
        raise ControlError(f"verb must be one of {', '.join(VERBS)}, run-now")
    specs = _specs()
    spec = units_mod.find(specs, name)
    drift = units_mod.drift(specs)
    if f"{spec.unit}.service" in drift["missing"]:
        applied = units_mod.apply(specs, run=False)
        rendered = [item for item in applied.written if item.startswith(spec.unit)]
        if not rendered:
            return {
                "ok": False,
                "reason": f"{spec.unit}.service is not installed; save the declaration first",
                "drift": drift,
            }
    report = _systemctl(runner, VERBS[verb], f"{spec.unit}.service")
    return {"ok": report["ok"], "unit": f"{spec.unit}.service", "verb": verb, **report}


def logs(name: str, *, lines: int = 40, runner: Runner | None = None) -> dict[str, Any]:
    specs = _specs()
    spec = units_mod.find(specs, name)
    call = runner or _default_runner
    result = call(
        ["journalctl", "--user", "-u", f"{spec.unit}.service", "-n", str(max(1, min(lines, MAX_LOGS))), "--no-pager"]
    )
    return {
        "ok": result.returncode == 0,
        "unit": f"{spec.unit}.service",
        "text": (result.stdout or result.stderr or "").strip()[-8000:],
    }


def apply_all(*, run: bool = True, runner: Runner | None = None) -> dict[str, Any]:
    specs = _specs()
    report = units_mod.apply(specs, run=run, runner=runner)
    return {"ok": not report.failed, **report.as_dict()}


def drift() -> dict[str, Any]:
    return units_mod.drift(_specs())


def ping(name: str) -> dict[str, Any]:
    return router_mod.probe(config_mod.load(), name)


def ping_cfg(cfg: dict[str, Any], name: str) -> dict[str, Any]:
    return router_mod.probe(cfg, name)


def toggle_provider(cfg: dict[str, Any], name: str) -> dict[str, Any]:
    return router_mod.toggle(cfg, name)


def move_provider(cfg: dict[str, Any], name: str, direction: int = -1) -> dict[str, Any]:
    return router_mod.reorder(cfg, name, direction=direction)


def auth(cfg: dict[str, Any]) -> dict[str, Any]:
    return authwatch_mod.status(cfg)


def providers(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        configured = offload_mod.providers(cfg)
    except offload_mod.OffloadError:
        return []
    secrets = offload_mod.read_secrets(cfg)
    health = offload_mod.provider_health(cfg)
    return [
        {
            "name": name,
            "family": provider.family,
            "mode": provider.mode,
            "installed": shutil.which(provider.binary) is not None,
            "missing_env": offload_mod.missing_env(provider, secrets),
            "health": health.get(name) or {},
            "capabilities": sorted(router_mod.capabilities(provider)),
        }
        for name, provider in configured.items()
    ]


def journal_tail(cfg: dict[str, Any], limit: int = 40) -> list[dict[str, Any]]:
    target = config_mod.data_dir(cfg) / "autonomy.jsonl"
    if not target.is_file():
        return []
    try:
        raw = target.read_text(encoding="utf-8").splitlines()[-max(1, limit) :]
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for line in raw:
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            out.append({"unparsed": line})
            continue
        if isinstance(parsed, dict):
            out.append(parsed)
    return out


def daemon_state(cfg: dict[str, Any]) -> dict[str, Any]:
    return daemon_mod.load_state(cfg)


def units_path() -> Path:
    return units_mod.paths.units_dir()
