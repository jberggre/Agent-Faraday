"""Install the control service through the same daemon declaration as everything else."""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from .. import config as config_mod
from .. import units as units_mod


def install(
    cfg: dict[str, Any],
    *,
    dry_run: bool = False,
    socket_path: str | None = None,
    token_path: str | None = None,
) -> dict[str, Any]:
    specs = units_mod.load()
    env = {
        "FARADAY_DATA_DIR": str(config_mod.data_dir(cfg)),
    }
    if socket_path:
        env["FARADAY_CONTROL_SOCKET"] = str(socket_path)
    if token_path:
        env["FARADAY_CONTROL_TOKEN"] = str(token_path)
    spec = units_mod.parse_daemon(
        {
            "name": "control",
            "command": ["bin/faraday-control"],
            "cwd": str(config_mod.REPO_ROOT),
            "description": "Faraday control API (local UDS, owner-only)",
            "enabled": True,
            "cadence": {"tier": "continuous"},
            "approval": "smart",
            "gpu_policy": "cpu_only",
            "timeout_s": 900,
            "restart": "always",
            "env": env,
            "template_dir": "",
        }
    )
    updated = units_mod.upsert(specs, spec)
    # The site's Node process is the only browser-facing proxy. If control was
    # installed on non-default paths, the site unit must receive the same paths
    # or the proxy will keep reading the default socket and token.
    if socket_path or token_path:
        site = next((existing for existing in updated if existing.name == "site"), None)
        if site is not None:
            site_env = dict(site.env)
            if socket_path:
                site_env["FARADAY_CONTROL_SOCKET"] = str(socket_path)
            if token_path:
                site_env["FARADAY_CONTROL_TOKEN"] = str(token_path)
            updated = units_mod.upsert(updated, replace(site, env=site_env))
    result: dict[str, Any] = {
        "ok": True,
        "dry_run": bool(dry_run),
        "declaration": spec.as_dict(),
        # Render only this declaration. A broken template on another daemon
        # must not prevent installing or repairing the control unit.
        "unit": units_mod.render_service(spec),
    }
    if not dry_run:
        units_mod.save(updated)
        report = units_mod.apply(updated, run=True, reconcile=True)
        result["report"] = report.as_dict()
        result["ok"] = not report.failed
    return result
