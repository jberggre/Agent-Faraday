"""The connector catalog and its one-click install.

A connector is data. `builtin` names something Faraday already has; `mcp` and
`skill` install a local plugin pack under `~/.faraday/plugins/<id>`, which the
existing plugin registry validates and the owner enables as a second action.

Nothing here reads a credential, writes a secret, edits `config/`, or starts a
server. A connector whose `needs` are not present is reported as `needs_setup`
and the exact environment variable names are returned — the value is never part
of a response.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from . import config as config_mod
from . import paths as paths_mod

CATALOG = config_mod.REPO_ROOT / "config" / "connectors.yaml"
ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,40}$")
VERSION = "0.1.0"


@dataclass
class Connector:
    id: str
    name: str
    kind: str
    summary: str = ""
    detail: str = ""
    needs: tuple[str, ...] = ()
    mcp: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "summary": self.summary,
            "detail": self.detail,
            "needs": list(self.needs),
            "mcp": dict(self.mcp or {}),
        }


def _text(value: Any) -> str:
    return str(value or "").strip()


def load(path: str | os.PathLike[str] | None = None) -> list[Connector]:
    target = Path(path) if path else CATALOG
    try:
        raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    rows = raw.get("connectors") if isinstance(raw, dict) else None
    out: list[Connector] = []
    for item in rows or []:
        if not isinstance(item, dict):
            continue
        cid = _text(item.get("id"))
        if not ID_RE.match(cid):
            continue
        kind = _text(item.get("kind")) or "builtin"
        if kind not in {"builtin", "mcp", "skill"}:
            continue
        needs = item.get("needs") or []
        out.append(
            Connector(
                id=cid,
                name=_text(item.get("name")) or cid,
                kind=kind,
                summary=_text(item.get("summary")),
                detail=_text(item.get("detail")),
                needs=tuple(str(name) for name in needs if str(name).strip()),
                mcp=item.get("mcp") if isinstance(item.get("mcp"), dict) else None,
            )
        )
    return out


def get(connector_id: str, *, path: str | os.PathLike[str] | None = None) -> Connector | None:
    wanted = _text(connector_id).lower()
    for row in load(path):
        if row.id == wanted:
            return row
    return None


def plugins_dir() -> Path:
    return paths_mod.workbench_plugins_dir()


def install_dir(connector_id: str) -> Path:
    return plugins_dir() / connector_id


def is_installed(connector_id: str) -> bool:
    return (install_dir(connector_id) / "plugin.json").is_file()


def missing_env(connector: Connector, environ: dict[str, str] | None = None) -> list[str]:
    env = environ if environ is not None else os.environ
    return [name for name in connector.needs if not _text(env.get(name))]


def rows(
    *, path: str | os.PathLike[str] | None = None, environ: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    out = []
    for connector in load(path):
        missing = missing_env(connector, environ)
        installed = connector.kind == "builtin" or is_installed(connector.id)
        state = "ready" if installed and not missing else "installed" if installed else "available"
        if missing and connector.kind != "builtin":
            state = "needs_setup" if installed else "available"
        out.append(
            {
                **connector.as_dict(),
                "installed": installed,
                "missing_env": missing,
                "state": state,
                "can_install": connector.kind in {"mcp", "skill"},
            }
        )
    return out


def _manifest(connector: Connector) -> dict[str, Any]:
    kind = "mcp" if connector.kind == "mcp" else "skill"
    entry = "connector.json" if connector.kind == "mcp" else "connector.md"
    permissions = ["network"] if connector.kind == "mcp" else []
    return {
        "id": connector.id,
        "name": connector.name,
        "version": VERSION,
        "kind": kind,
        "entrypoint": entry,
        "description": connector.summary,
        "permissions": permissions,
    }


def install(
    connector_id: str,
    *,
    path: str | os.PathLike[str] | None = None,
    environ: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Write the plugin pack. Returns `installed_disabled`, never "enabled"."""
    connector = get(connector_id, path=path)
    if connector is None:
        return {"ok": False, "reason": f"unknown connector {connector_id!r}", "status": 404}
    if connector.kind == "builtin":
        return {
            "ok": True,
            "id": connector.id,
            "state": "ready",
            "status": "already_available",
            "detail": connector.detail,
        }
    missing = missing_env(connector, environ)
    target = install_dir(connector.id)
    target.mkdir(parents=True, exist_ok=True)
    manifest = _manifest(connector)
    (target / "plugin.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    if connector.kind == "mcp":
        (target / "connector.json").write_text(
            json.dumps(
                {
                    "id": connector.id,
                    "server": connector.mcp or {},
                    "needs": list(connector.needs),
                    "note": "Enable through the plugin registry after the credentials exist.",
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    else:
        (target / "connector.md").write_text(
            f"# {connector.name}\n\n{connector.summary}\n\n{connector.detail}\n",
            encoding="utf-8",
        )
    return {
        "ok": True,
        "id": connector.id,
        "state": "needs_setup" if missing else "installed_disabled",
        "status": "installed_disabled",
        "missing_env": missing,
        "path": str(target),
        "next": (
            "Set the listed environment variables, then enable the plugin."
            if missing
            else "Enable the plugin when you want it to run."
        ),
    }
