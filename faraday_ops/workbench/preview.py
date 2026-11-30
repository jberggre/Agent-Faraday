"""A self-contained preview of a project's static page, for a sandboxed iframe in the App.

The page is found in the project (index.html at the root, or in dist/, build/, public/, docs/),
and its local stylesheets, scripts and images are inlined so one document shows the whole page.
Nothing outside the project is ever read: every path is resolved and must stay inside the project
folder, symlinks that leave it are refused, and the total size is capped. The App shows the
result in an iframe with `sandbox="allow-scripts"` and no `allow-same-origin`, so the page runs
with an opaque origin and cannot reach the App, its token or its cookies.
"""

from __future__ import annotations

import base64
import json
import mimetypes
import re
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

CANDIDATES = ("index.html", "dist/index.html", "build/index.html", "public/index.html", "docs/index.html")
MAX_TOTAL_BYTES = 3_000_000
MAX_FILE_BYTES = 1_000_000
_LINK = re.compile(r"<link\b[^>]*>", re.IGNORECASE)
_SCRIPT = re.compile(r"<script\b([^>]*)>\s*</script>", re.IGNORECASE)
_IMG = re.compile(r"(<img\b[^>]*?\bsrc\s*=\s*)([\"'])(.*?)\2", re.IGNORECASE | re.DOTALL)
_ATTR = re.compile(r"""\b(href|src)\s*=\s*(["'])(.*?)\2""", re.IGNORECASE | re.DOTALL)


def detect_dev_server(workspace: Path) -> dict[str, Any] | None:
    """Detect a conventional Node or Python web dev-server entrypoint."""
    package = workspace / "package.json"
    try:
        data = json.loads(package.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = None
    if isinstance(data, dict):
        scripts = data.get("scripts")
        if isinstance(scripts, dict):
            for script_name in ("dev", "start"):
                script = scripts.get(script_name)
                if isinstance(script, str) and script.strip():
                    return {
                        "kind": "node",
                        "command": f"npm run {script_name}",
                        "entry": "package.json",
                    }

    for entry in ("app.py", "server.py", "manage.py"):
        if (workspace / entry).is_file():
            command = "python manage.py runserver" if entry == "manage.py" else f"python {entry}"
            return {"kind": "python", "command": command, "entry": entry}
    return None


def find_entry(project: Path) -> Path | None:
    """The first page found, as a resolved path that stays inside the project (a symlink out is skipped)."""
    root = project.resolve()
    for name in CANDIDATES:
        candidate = project / name
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            continue
        if resolved.is_file() and resolved.is_relative_to(root):
            return resolved
    return None


def _local(project: Path, base: Path, reference: str) -> Path | None:
    """The file `reference` names, if it is a plain relative path that stays inside the project."""
    parts = urlsplit(reference.strip())
    if parts.scheme or parts.netloc or not parts.path or parts.path.startswith("//"):
        return None
    relative = unquote(parts.path)
    target = (project / relative.lstrip("/")) if relative.startswith("/") else (base / relative)
    try:
        resolved = target.resolve(strict=True)
    except OSError:
        return None
    root = project.resolve()
    if not resolved.is_file() or not (resolved == root or resolved.is_relative_to(root)):
        return None
    return resolved


class _Budget:
    def __init__(self) -> None:
        self.left = MAX_TOTAL_BYTES
        self.inlined: list[str] = []
        self.skipped: list[str] = []

    def take(self, project: Path, path: Path, reference: str) -> bytes | None:
        size = path.stat().st_size
        if size > MAX_FILE_BYTES or size > self.left:
            self.skipped.append(f"{reference} (too large)")
            return None
        self.left -= size
        self.inlined.append(path.relative_to(project.resolve()).as_posix())
        return path.read_bytes()


def build(project: Path) -> dict[str, Any]:
    """The project's static page and any conventional live dev-server entrypoint."""
    dev_server = detect_dev_server(project)
    entry = find_entry(project)
    if entry is None:
        result: dict[str, Any] = {
            "ok": True,
            "found": False,
            "entry": "",
            "html": "",
            "inlined": [],
            "skipped": [],
            "dev_server": dev_server,
        }
        if dev_server:
            if dev_server["kind"] == "node":
                result["note"] = (
                    "Detected a Node dev server in package.json. "
                    f"Run `{dev_server['command']}` to start it, or ask Faraday to build a static preview."
                )
            else:
                result["note"] = (
                    f"Detected a Python web entrypoint (`{dev_server['entry']}`). "
                    f"Run `{dev_server['command']}` to start it, or ask Faraday to build a static preview."
                )
        return result
    html = entry.read_text(encoding="utf-8", errors="replace")
    base = entry.parent
    budget = _Budget()

    def link(match: re.Match[str]) -> str:
        tag = match.group(0)
        if "stylesheet" not in tag.lower():
            return tag
        ref = _ATTR.search(tag)
        path = _local(project, base, ref.group(3)) if ref and ref.group(1).lower() == "href" else None
        data = budget.take(project, path, ref.group(3)) if path else None
        return f"<style>{data.decode('utf-8', 'replace')}</style>" if data is not None else tag

    def script(match: re.Match[str]) -> str:
        ref = re.search(r"""\bsrc\s*=\s*(["'])(.*?)\1""", match.group(1), re.IGNORECASE | re.DOTALL)
        path = _local(project, base, ref.group(2)) if ref else None
        data = budget.take(project, path, ref.group(2)) if path else None
        if data is None:
            return match.group(0)
        body = data.decode("utf-8", "replace").replace("</script", "<\\/script")
        kind = re.search(r"""\btype\s*=\s*(["'])(.*?)\1""", match.group(1), re.IGNORECASE)
        return f'<script{f" type={kind.group(1)}{kind.group(2)}{kind.group(1)}" if kind else ""}>{body}</script>'

    def image(match: re.Match[str]) -> str:
        path = _local(project, base, match.group(3))
        data = budget.take(project, path, match.group(3)) if path else None
        if data is None:
            return match.group(0)
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return f"{match.group(1)}{match.group(2)}data:{mime};base64,{base64.b64encode(data).decode('ascii')}{match.group(2)}"

    html = _LINK.sub(link, html)
    html = _SCRIPT.sub(script, html)
    html = _IMG.sub(image, html)
    return {
        "ok": True,
        "found": True,
        "entry": entry.relative_to(project.resolve()).as_posix(),
        "html": html,
        "inlined": budget.inlined,
        "skipped": budget.skipped,
        "dev_server": dev_server,
    }
