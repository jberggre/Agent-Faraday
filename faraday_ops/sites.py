"""Websites Faraday builds, hosts and watches.

`faraday site new "Name"` scaffolds a small Node site with no npm dependencies:
static pages from `public/`, a `/api/health` snapshot and a `dashboard.html`
with the same sections as the Example Shop server dashboard (server, traffic,
content, machine, health checks, recent errors). It also writes a systemd user
unit for hosting and registers the site, so the health sweep (`faraday check`)
watches every site Faraday made, not only the main site.

The registry is a small JSON file in Faraday's private home. Installing the unit
and publishing the site through a tunnel stay owner actions: Faraday writes the
files and says the commands, it does not change the system on its own.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

from . import paths as paths_mod

TEMPLATES = Path(__file__).resolve().parent / "site_templates"
REGISTRY = "sites.json"


class SiteError(RuntimeError):
    """A site could not be created or registered; the message says why."""


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not slug:
        raise SiteError("a site needs a name with letters or numbers")
    return slug[:48]


def _render(text: str, values: dict[str, str], suffix: str) -> str:
    """Fill a template, escaping each value for the file it lands in.

    The name is owner- or model-supplied, so it is HTML-escaped in pages, a
    JSON string literal in JavaScript, and has systemd's `%` specifier doubled
    in a unit file - it can never become markup or code.
    """
    name = values["SITE_NAME"]
    if suffix == ".html":
        name = html.escape(name)
    elif suffix == ".service":
        values = {key: value.replace("%", "%%") for key, value in values.items()}
        # Paths go inside double quotes in the unit, so a space survives.
        for key in ("ROOT", "NODE"):
            values[key] = values[key].replace("\\", "\\\\").replace('"', '\\"')
        name = values["SITE_NAME"]
    values = {
        **values,
        "SITE_NAME": name,
        "SITE_NAME_JS": json.dumps(values["SITE_NAME"]),
        "SITE_NAME_TEXT": re.sub(r"[^\w .,'-]", "?", values["SITE_NAME"]),
    }
    # One pass, so a value that itself contains `{{KEY}}` is never expanded again.
    return re.sub(r"\{\{(\w+)\}\}", lambda match: values.get(match.group(1), match.group(0)), text)


def scaffold(name: str, target: str | os.PathLike[str], *, port: int, template: str = "basic") -> dict[str, Any]:
    """Write a new site into `target` (which must be empty or absent)."""
    name = " ".join(str(name).split())
    slug = slugify(name)
    if not 1024 <= int(port) <= 65535:
        raise SiteError("port must be between 1024 and 65535")
    source = TEMPLATES / template
    if not source.is_dir():
        raise SiteError(f"no site template named {template!r}")
    root = Path(target).expanduser().resolve()
    if root.exists() and any(root.iterdir()):
        raise SiteError(f"{root} is not empty; choose a new directory")
    values = {
        "SITE_NAME": name,
        "SLUG": slug,
        "PORT": str(int(port)),
        "ROOT": str(root),
        "NODE": shutil.which("node") or "/usr/bin/node",
    }
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(source)
        if relative == Path("deploy/site.service"):
            relative = Path("deploy") / f"{slug}.service"
        out = root / relative
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(_render(path.read_text(encoding="utf-8"), values, path.suffix), encoding="utf-8")
    (root / "package.json").write_text(
        json.dumps(
            {
                "name": slug,
                "private": True,
                "type": "module",
                "scripts": {"start": "node server/server.mjs"},
                "engines": {"node": ">=20"},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (root / "README.md").write_text(
        f"# {name}\n\nBuilt with Faraday.\n\n"
        f"- Run: `PORT={port} node server/server.mjs`\n"
        f"- Site: http://127.0.0.1:{port}/\n"
        f"- Health dashboard (loopback only): http://127.0.0.1:{port}/dashboard\n"
        f"- Host it: see `deploy/{slug}.service`\n",
        encoding="utf-8",
    )
    (root / ".gitignore").write_text(
        "__pycache__/\n*.py[cod]\n.pytest_cache/\n.ruff_cache/\nnode_modules/\n",
        encoding="utf-8",
    )
    return {
        "name": name,
        "slug": slug,
        "path": str(root),
        "port": int(port),
        "url": f"http://127.0.0.1:{int(port)}/",
        "health_url": f"http://127.0.0.1:{int(port)}/api/health",
        "dashboard_url": f"http://127.0.0.1:{int(port)}/dashboard",
        "unit": f"{slug}.service",
    }


def _registry_path() -> Path:
    return paths_mod.state_file(REGISTRY)


def load() -> list[dict[str, Any]]:
    path = _registry_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise SiteError(f"cannot read the site registry {path}: {exc}") from exc
    rows = data.get("sites") if isinstance(data, dict) else None
    return [row for row in rows or [] if isinstance(row, dict) and row.get("slug")]


def _save(rows: list[dict[str, Any]]) -> None:
    path = _registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"version": 1, "sites": rows}, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def check_available(name: str, port: int) -> None:
    """Refuse before any file is written: a used port, or a name already taken.

    Two sites with one slug would share a systemd unit name, so installing one
    would overwrite the other's.
    """
    slug = slugify(name)
    for row in load():
        if row.get("slug") == slug:
            raise SiteError(f"a Faraday site named {slug!r} already exists, in {row.get('path')}; choose another name")
        if int(row.get("port") or 0) == int(port):
            raise SiteError(f"port {port} is already used by another Faraday site ({row.get('slug')}); choose another port")


def register(site: dict[str, Any]) -> list[dict[str, Any]]:
    rows = [row for row in load() if row.get("slug") != site["slug"]]
    if any(int(row.get("port") or 0) == int(site["port"]) for row in rows):
        raise SiteError(f"port {site['port']} is already used by another Faraday site")
    rows.append({key: site[key] for key in ("name", "slug", "path", "port", "url", "health_url", "dashboard_url", "unit")})
    _save(sorted(rows, key=lambda row: row["slug"]))
    return rows


def unregister(slug: str) -> bool:
    rows = load()
    kept = [row for row in rows if row.get("slug") != slug]
    if len(kept) == len(rows):
        return False
    _save(kept)
    return True


def health_specs() -> list[dict[str, Any]]:
    """One snapshot check per registered site, for `config.health_specs`."""
    try:
        rows = load()
    except SiteError:
        return []
    return [
        {"kind": "site", "url": row["health_url"], "label": f"site {row['slug']}"}
        for row in rows
        if row.get("health_url")
    ]
