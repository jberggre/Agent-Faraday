"""Find projects under workspace roots and create new ones from a display name."""

from __future__ import annotations

import os
import stat
import subprocess
import time
import unicodedata
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import config as config_mod
from .errors import WorkbenchError

MAX_RESULTS = 50
MAX_DIRECTORIES = 5000
MAX_SECONDS = 2.0
MAX_DEPTH = 3
MAX_SLUG_LENGTH = 60
SKIP_NAMES = frozenset(
    {"node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".worktrees"}
)
MARKER_NAMES = frozenset(
    {".git", "package.json", "pyproject.toml", "requirements.txt", "index.html"}
)
ALLOWED_SLUG_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789")
COMMON_FOLDER_NAMES = (
    "Desktop",
    "Documents",
    "Projects",
    "projects",
    "code",
    "Code",
    "dev",
    "src",
    "repos",
    "workspace",
    "GitHub",
    "github",
)
SYSTEM_ROOT_NAMES = frozenset(
    {
        "Applications",
        "Library",
        "Program Files",
        "Program Files (x86)",
        "System",
        "System32",
        "Windows",
        "bin",
        "boot",
        "dev",
        "etc",
        "lib",
        "lib64",
        "opt",
        "proc",
        "root",
        "run",
        "sbin",
        "srv",
        "sys",
        "usr",
        "var",
    }
)


def common_folders(home: Path) -> list[Path]:
    """The ordinary project folders directly under a person's home."""
    base = Path(home).expanduser().resolve()
    # Match against the real listing: on a filesystem that ignores case (macOS, Windows),
    # `projects` would otherwise find `Projects` a second time.
    try:
        present = {entry.name for entry in os.scandir(base)}
    except OSError:
        return []
    found: list[Path] = []
    for name in COMMON_FOLDER_NAMES:
        if name not in present:
            continue
        candidate = base / name
        try:
            info = candidate.lstat()
            resolved = candidate.resolve(strict=True)
        except OSError:
            continue
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            continue
        if not resolved.is_relative_to(base):
            continue
        found.append(candidate)
    return found


def _forbidden(path: Path, install_root: Path) -> bool:
    try:
        resolved = path.resolve(strict=False)
    except (OSError, RuntimeError):
        return True
    if resolved == install_root or resolved.is_relative_to(install_root):
        return True
    parts = resolved.parts
    if any(part.startswith(".") or part in SKIP_NAMES for part in parts):
        return True
    if resolved.is_absolute() and len(parts) > 1 and parts[1] in SYSTEM_ROOT_NAMES:
        return True
    return False


def slugify(name: str) -> str:
    normalized = unicodedata.normalize("NFKD", name)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii").lower()
    replaced = "".join(
        char if char in ALLOWED_SLUG_CHARS else "-" for char in ascii_text
    )
    collapsed = "-".join(part for part in replaced.split("-") if part)
    return collapsed[:MAX_SLUG_LENGTH].rstrip("-")


def _scan_directory(directory: Path) -> tuple[list[Path], set[str]]:
    children: list[Path] = []
    markers: set[str] = set()
    try:
        with os.scandir(directory) as entries:
            listed = list(entries)
    except OSError:
        return children, markers
    for entry in listed:
        try:
            is_dir = entry.is_dir(follow_symlinks=False)
            is_file = entry.is_file(follow_symlinks=False)
        except OSError:
            continue
        if entry.is_symlink() or not (is_dir or is_file):
            continue
        if entry.name in MARKER_NAMES:
            markers.add(entry.name)
        if (
            is_dir
            and entry.name not in SKIP_NAMES
            and not entry.name.startswith(".")
        ):
            children.append(Path(entry.path))
    return children, markers


def _modified(path: Path) -> str:
    try:
        moment = os.stat(path, follow_symlinks=False).st_mtime
    except OSError:
        return ""
    return datetime.fromtimestamp(moment, UTC).isoformat()


def _kind(markers: set[str]) -> str:
    if ".git" in markers:
        return "git"
    if "package.json" in markers:
        return "node"
    if "pyproject.toml" in markers or "requirements.txt" in markers:
        return "python"
    if "index.html" in markers:
        return "web"
    return "other"


def discover_projects(
    roots: Iterable[Path],
    stored: Iterable[str],
    *,
    home: Path | None = None,
    install_root: Path | None = None,
) -> dict[str, Any]:
    known = set(stored)
    base = Path(home or Path.home()).expanduser().resolve()
    install = Path(install_root or config_mod.REPO_ROOT).expanduser().resolve()
    scanned: list[str] = []
    seen_roots: set[str] = set()
    for candidate in [*common_folders(base), *(Path(root) for root in roots)]:
        if _forbidden(candidate, install):
            continue
        key = str(candidate.resolve(strict=False))
        if key in seen_roots:
            continue
        seen_roots.add(key)
        scanned.append(str(candidate))
    stack = [(Path(root), 0) for root in scanned]
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    examined = 0
    truncated = False
    deadline = time.monotonic() + MAX_SECONDS

    while stack:
        if examined >= MAX_DIRECTORIES or time.monotonic() >= deadline:
            truncated = True
            break
        directory, depth = stack.pop()
        examined += 1
        children, markers = _scan_directory(directory)
        if examined >= MAX_DIRECTORIES:
            truncated = True
        path = str(directory)
        if depth > 0 and markers:
            if path not in known and path not in seen:
                found.append(
                    {
                        "path": path,
                        "name": directory.name or path,
                        "kind": _kind(markers),
                        "modified": _modified(directory),
                    }
                )
                seen.add(path)
            continue
        if depth < MAX_DEPTH:
            stack.extend(
                (child, depth + 1)
                for child in children
                if str(child) not in known and not _forbidden(child, install)
            )

    found.sort(key=lambda item: (item["modified"], item["path"]), reverse=True)
    return {
        "ok": True,
        "found": found[:MAX_RESULTS],
        "scanned": scanned,
        "truncated": truncated or len(found) > MAX_RESULTS,
    }


def git_init(path: Path) -> bool:
    try:
        result = subprocess.run(
            ["git", "init"],
            cwd=path,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


TEMPLATES: dict[str, dict[str, str]] = {
    "website": {
        "index.html": (
            '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            "<title>{title}</title>\n"
            '<link rel="stylesheet" href="style.css">\n</head>\n<body>\n'
            "<main>\n<h1>{title}</h1>\n<p>This page is ready for Faraday to build on.</p>\n</main>\n</body>\n</html>\n"
        ),
        "style.css": (
            "body { font-family: system-ui, sans-serif; margin: 0; display: grid; place-items: center; "
            "min-height: 100vh; background: #f6f7f9; color: #1c2230; }\nmain { max-width: 40rem; padding: 2rem; }\n"
        ),
        "README.md": "# {title}\n\nA small website. Open `index.html` to see it.\n",
    },
    "webapp": {
        "index.html": (
            '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            "<title>{title}</title>\n"
            '<link rel="stylesheet" href="style.css">\n</head>\n<body>\n'
            '<main id="app"></main>\n<script src="app.js"></script>\n</body>\n</html>\n'
        ),
        "style.css": "body { font-family: system-ui, sans-serif; margin: 2rem; }\n",
        "app.js": (
            'document.getElementById("app").innerHTML = "<h1>" + document.title + "</h1><p>Your app starts here.</p>";\n'
        ),
        "README.md": "# {title}\n\nA small web app in plain HTML, CSS and JavaScript. Open `index.html`.\n",
    },
    "python": {
        "main.py": 'def main() -> None:\n    print("Hello from " + {title_literal})\n\n\nif __name__ == "__main__":\n    main()\n',
        "README.md": "# {title}\n\nA small Python program. Run it with `python3 main.py`.\n",
    },
}


def _seed_template(target: Path, template: str, title: str) -> None:
    """Write the template's fixed files into the new, empty folder; the name is escaped for each file type."""
    import html

    plain = " ".join(title.split())
    for name, text in TEMPLATES[template].items():
        if name.endswith(".html"):
            body = text.replace("{title}", html.escape(plain, quote=True))
        elif name.endswith(".py"):
            body = text.replace("{title_literal}", repr(plain))
        else:
            body = text.replace("{title}", plain)
        (target / name).write_text(body, encoding="utf-8")


def create_project(root: Path, name: Any, template: Any = None) -> dict[str, Any]:
    if not isinstance(name, str):
        raise WorkbenchError(400, "invalid_project_name", "name must be a string")
    slug = slugify(name)
    if not slug:
        raise WorkbenchError(
            400, "invalid_project_name", "name must contain letters or digits"
        )
    if template not in (None, "") and template not in TEMPLATES:
        raise WorkbenchError(400, "invalid_template", f"template must be one of {', '.join(TEMPLATES)}")
    base = Path(root).resolve()
    target = base / slug
    resolved = target.resolve()
    if resolved.parent != base:
        raise WorkbenchError(
            400, "invalid_project_name", "name resolves outside the workspace root"
        )
    if target.is_symlink():
        raise WorkbenchError(
            409, "project_exists", "a project already exists at that path"
        )
    if target.exists():
        if not target.is_dir() or any(target.iterdir()):
            raise WorkbenchError(
                409, "project_exists", "a project already exists at that path"
            )
    else:
        try:
            target.mkdir()
        except FileExistsError as exc:
            raise WorkbenchError(
                409, "project_exists", "a project already exists at that path"
            ) from exc
    result: dict[str, Any] = {"path": str(target), "name": name}
    if template:
        _seed_template(target, str(template), name.strip())
        result["template"] = str(template)
    result["git"] = git_init(target)
    return result
