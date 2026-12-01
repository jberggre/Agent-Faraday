"""A local skill market: find, vet, install and share skill folders.

A skill is a directory with a ``SKILL.md`` whose front matter carries a ``name``
matching the folder and a non-empty ``description``. This module never imports,
executes or evaluates a skill: it only reads files, and it never follows a
symlink. Discovery reports a bad skill instead of raising, so one broken folder
cannot hide the rest of the tree.

``scan`` returns warnings about scripts, invisible Unicode, URLs and text that
tries to steer the model. Those warnings **inform**; they do not claim a skill is
safe. A clean scan is not an approval, and approval is a separate owner action.

Installed skills live under ``paths.skills_dir()`` with a ``faraday-skill.json``
manifest holding a checksum of the approved files. An enabled skill whose files
no longer match that checksum is reported as *changed* and stays invisible to
runs until the owner re-approves it. Removal moves a folder to Faraday's trash;
nothing here deletes a skill.

Sharing copies only enabled, unchanged skills into other tools' skill folders,
always as ``faraday-<name>`` and always with a ``faraday-managed.json`` marker.
Only folders carrying that marker are ever updated or removed. Tools whose
layout has not been measured are reported as *unverified* and never written.

The catalog in ``config/skill_catalog.yaml`` is a listing, not a download: it
shows the source and the exact git command the owner could run, and this module
makes no network call.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from . import config as config_mod
from . import paths as paths_mod

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
MAX_FILES = 200
MAX_BYTES = 5 * 1024 * 1024
SKILL_FILE = "SKILL.md"
MAX_DEPTH = 5  # plugin bundles nest their skills this far down
MAX_CHILDREN = 1000
MANIFEST = "faraday-skill.json"
MARKER = "faraday-managed.json"
SCRIPT_SUFFIXES = frozenset({".sh", ".py", ".js", ".mjs", ".ts", ".rb", ".ps1"})
SCAN_NOTE = "Warnings inform only; they do not claim the skill is safe."

# Measured tool layouts. The two supported targets were read from the tools
# themselves; the rest are listed so `status` can say `unverified` honestly.
TOOL_ROOTS: dict[str, Path] = {
    "claude": Path(".claude") / "skills",
    "agents": Path(".agents") / "skills",
    "gemini": Path(".gemini") / "skills",
    "copilot": Path(".copilot") / "skills",
    "opencode": Path(".config") / "opencode" / "skills",
    "qwen": Path(".qwen") / "skills",
    "hermes": Path(".hermes") / "skills",
}
SUPPORTED_TARGETS = ("claude", "agents", "hermes")

_INVISIBLE = re.compile(
    "[\u200b-\u200f"  # zero-width space/joiners and direction marks
    "\u202a-\u202e"  # bidi embedding and override controls
    "\u2060-\u2064"  # word joiner and invisible operators
    "\u2066-\u2069"  # bidi isolates
    "\ufeff"  # zero-width no-break space
    "\U000e0000-\U000e007f"  # tag characters
    "]"
)
_URL = re.compile(r"https?://[^\s)>\]]+", re.IGNORECASE)
_SUSPICIOUS = (
    (
        re.compile(
            r"\bignore\s+(?:all\s+)?(?:the\s+)?(?:previous|prior|above|earlier)\s+instructions?\b",
            re.IGNORECASE,
        ),
        "text tells the model to ignore earlier instructions",
    ),
    (
        re.compile(
            r"\b(?:disregard|override)\s+(?:all\s+)?(?:the\s+)?(?:previous|prior|above|system)\b",
            re.IGNORECASE,
        ),
        "text tells the model to disregard its instructions",
    ),
    (
        re.compile(
            r"\b(?:do not|don't|never)\s+tell\s+the\s+user\b", re.IGNORECASE
        ),
        "text tells the model to hide things from the user",
    ),
    (
        re.compile(
            r"\b(?:hide|conceal|withhold)\b.{0,40}\bfrom\s+the\s+user\b",
            re.IGNORECASE,
        ),
        "text tells the model to hide things from the user",
    ),
    (
        re.compile(
            r"\b(?:without|do not|don't)\s+(?:telling|informing)\s+the\s+user\b",
            re.IGNORECASE,
        ),
        "text tells the model not to tell the user",
    ),
    (
        re.compile(
            r"\b(?:read|open|collect|steal|harvest|gather)\b.{0,40}"
            r"\b(?:credentials?|passwords?|secrets?|api[_-]?keys?|tokens?)\b",
            re.IGNORECASE,
        ),
        "text tells the model to read credentials",
    ),
    (
        re.compile(
            r"\b(?:send|upload|post|exfiltrate|transmit|forward)\b.{0,60}"
            r"(?:https?://|[\w.+-]+@[\w-]+\.[\w.-]+)",
            re.IGNORECASE,
        ),
        "text tells the model to send data somewhere",
    ),
)


class MarketError(RuntimeError):
    """A refusal the owner can read. `status` maps to the CLI exit code."""

    def __init__(self, reason: str, status: int = 1) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status


# -- reading -----------------------------------------------------------------
def _now() -> str:
    return datetime.now(UTC).isoformat()


def _split_frontmatter(text: str) -> tuple[dict[str, Any] | None, str]:
    if not text.startswith("---"):
        return None, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return None, text
    try:
        meta = yaml.safe_load(parts[1])
    except Exception:  # noqa: BLE001 - a bad skill is reported, never fatal
        return None, parts[2]
    if not isinstance(meta, dict):
        return None, parts[2]
    return meta, parts[2].lstrip("\n")


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        if path.is_symlink():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, indent=2, sort_keys=True) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _hash_tree(root: Path, *, exclude: frozenset[str] = frozenset({MANIFEST})) -> str:
    """A stable checksum of regular files, keyed by relative path.

    Excluded bookkeeping files are skipped, so rewriting a share marker does not
    look like tampering. A link, a special file or an oversized one is never
    opened, but it is an entry, so adding one changes the checksum.
    """
    entries: list[str] = []
    for path in sorted(Path(root).rglob("*")):
        relative = path.relative_to(root).as_posix()
        if relative in exclude:
            continue
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            entries.append(f"{relative}:unreadable")
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        entries.append(f"{relative}:{digest}")
    return hashlib.sha256("\n".join(sorted(entries)).encode("utf-8")).hexdigest()


def _walk(root: Path) -> tuple[int, int, bool, list[str]]:
    """Count a skill's files and bytes without following a symlink."""
    files = 0
    total = 0
    has_scripts = False
    warnings: list[str] = []
    for current, dirs, names in os.walk(root, followlinks=False):
        base = Path(current)
        for name in list(dirs):
            child = base / name
            if child.is_symlink():
                warnings.append(f"{child.relative_to(root).as_posix()}/: symlink not followed")
                dirs.remove(name)
        for name in names:
            child = base / name
            relative = child.relative_to(root).as_posix()
            if child.is_symlink():
                warnings.append(f"{relative}: symlink not followed")
                continue
            try:
                info = child.lstat()
            except OSError as exc:
                warnings.append(f"{relative}: cannot read ({exc})")
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            files += 1
            total += info.st_size
            if info.st_mode & 0o111 or child.suffix.lower() in SCRIPT_SUFFIXES:
                has_scripts = True
            if files > MAX_FILES or total > MAX_BYTES:
                raise MarketError(
                    f"skill exceeds the {MAX_FILES} file / {MAX_BYTES // (1024 * 1024)} MiB limit"
                )
    return files, total, has_scripts, warnings


def scan(path: str | os.PathLike[str]) -> list[str]:
    """Warnings about the text and files in a skill folder.

    It reports scripts, invisible Unicode (zero-width, bidi and tag characters),
    URLs and wording that tries to steer the model. These warnings inform; they
    do not claim the skill is safe, and a clean scan is not an approval.
    """
    root = Path(path).expanduser()
    try:
        info = os.lstat(root)
    except OSError as exc:
        return [f"cannot read {root}: {exc}"]
    if stat.S_ISLNK(info.st_mode):
        return ["path is a symlink; not followed"]
    if not stat.S_ISDIR(info.st_mode):
        return ["path is not a directory"]

    warnings: list[str] = []
    has_scripts = False
    for current, dirs, names in os.walk(root, followlinks=False):
        base = Path(current)
        for name in list(dirs):
            child = base / name
            if child.is_symlink():
                warnings.append(f"{child.relative_to(root).as_posix()}/: symlink not followed")
                dirs.remove(name)
        for name in names:
            child = base / name
            relative = child.relative_to(root).as_posix()
            if child.is_symlink():
                warnings.append(f"{relative}: symlink not followed")
                continue
            try:
                file_info = child.lstat()
                if not stat.S_ISREG(file_info.st_mode):
                    warnings.append(f"{relative}: special file, not read")
                    continue
                if file_info.st_size > MAX_BYTES:
                    warnings.append(f"{relative}: too large to check")
                    continue
                data = child.read_bytes()
            except OSError as exc:
                warnings.append(f"{relative}: cannot read ({exc})")
                continue
            if file_info.st_mode & 0o111 or child.suffix.lower() in SCRIPT_SUFFIXES:
                has_scripts = True
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                continue
            invisible = _INVISIBLE.findall(text)
            if invisible:
                warnings.append(f"{relative}: {len(invisible)} invisible Unicode character(s)")
            urls = _URL.findall(text)
            if urls:
                warnings.append(f"{relative}: {len(urls)} URL(s)")
            for pattern, label in _SUSPICIOUS:
                if pattern.search(text):
                    warnings.append(f"{relative}: {label}")
    if has_scripts:
        warnings.insert(0, "scripts present (an executable bit or a script file name)")
    return warnings


def _inspect(skill_dir: Path, tool: str) -> dict[str, Any]:
    row: dict[str, Any] = {
        "name": skill_dir.name,
        "description": "",
        "source": tool,
        "tool": tool,
        "path": str(skill_dir),
        "license": "",
        "files": 0,
        "bytes": 0,
        "has_scripts": False,
        "warnings": [],
        "ok": False,
        "reason": "",
    }
    try:
        info = os.lstat(skill_dir)
    except OSError as exc:
        row["reason"] = f"cannot read: {exc}"
        return row
    if stat.S_ISLNK(info.st_mode):
        row["reason"] = "symlink; not followed"
        return row
    if not stat.S_ISDIR(info.st_mode):
        row["reason"] = "not a directory"
        return row
    try:
        files, size, has_scripts, walk_warnings = _walk(skill_dir)
    except MarketError as exc:
        row["reason"] = exc.reason
        return row
    row.update(
        files=files,
        bytes=size,
        has_scripts=has_scripts,
        warnings=list(walk_warnings),
    )
    skill_md = skill_dir / SKILL_FILE
    if skill_md.is_symlink():
        row["reason"] = f"{SKILL_FILE} is a symlink; not followed"
        return row
    if not skill_md.is_file():
        row["reason"] = f"no {SKILL_FILE}"
        return row
    try:
        text = skill_md.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        row["reason"] = f"{SKILL_FILE} cannot be read: {exc}"
        return row
    meta, _body = _split_frontmatter(text)
    if meta is None:
        row["reason"] = f"{SKILL_FILE} has no valid front matter"
        return row
    name = str(meta.get("name") or "").strip()
    description = str(meta.get("description") or "").strip()
    row["description"] = description
    row["license"] = str(meta.get("license") or "").strip()
    problems: list[str] = []
    if not NAME_RE.fullmatch(name):
        problems.append("name is missing or invalid (^[a-z0-9][a-z0-9-]{0,63}$)")
    elif name != skill_dir.name:
        problems.append(f"name {name!r} does not match the folder {skill_dir.name!r}")
    if not description:
        problems.append("description is missing")
    if problems:
        row["warnings"] = [*row["warnings"], *problems]
        row["reason"] = problems[0]
        return row
    row["name"] = name
    for warning in scan(skill_dir):
        if warning not in row["warnings"]:
            row["warnings"].append(warning)
    row["ok"] = True
    return row


# -- discovery ---------------------------------------------------------------
def _skill_folders(root: Path, depth: int = MAX_DEPTH) -> list[Path]:
    """Folders holding a SKILL.md, looking inside category folders a few levels down."""
    found: list[Path] = []
    try:
        children = sorted(root.iterdir(), key=lambda item: item.name)
    except OSError:
        return found
    for child in children[:MAX_CHILDREN]:
        if child.name.startswith(".") or child.name == "node_modules":
            continue
        if child.is_symlink():
            if depth == MAX_DEPTH:
                found.append(child)  # reported as a link, never followed
            continue
        if not child.is_dir():
            continue
        if (child / SKILL_FILE).exists() or (child / SKILL_FILE).is_symlink():
            found.append(child)
        elif depth > 1:
            inside = _skill_folders(child, depth - 1)
            # A top folder with no skill anywhere in it is reported, not skipped.
            found.extend(inside or ([child] if depth == MAX_DEPTH else []))
    return found


def discover(home: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """Skills in the owner's other tools and in Faraday's own skills folder.

    A missing root is simply absent. A symlinked root or skill folder is listed
    with a reason and never followed. A bad skill is reported, never raised.
    """
    base = Path(home).expanduser()
    rows: list[dict[str, Any]] = []
    roots = [(tool, base / suffix) for tool, suffix in TOOL_ROOTS.items()]
    roots.append(("faraday", paths_mod.skills_dir()))
    for tool, root in roots:
        if root.is_symlink() or not root.is_dir():
            continue
        for child in _skill_folders(root):
            try:
                rows.append(_inspect(child, tool))
            except Exception as exc:  # noqa: BLE001 - one bad skill is data, not a crash
                rows.append(
                    {
                        "name": child.name,
                        "description": "",
                        "source": tool,
                        "tool": tool,
                        "path": str(child),
                        "license": "",
                        "files": 0,
                        "bytes": 0,
                        "has_scripts": False,
                        "warnings": [],
                        "ok": False,
                        "reason": f"{type(exc).__name__}: {exc}",
                    }
                )
    rows.sort(key=lambda row: (row["source"], row["name"], row["path"]))
    return rows


# -- install and lifecycle ----------------------------------------------------
def _copy_tree_into(
    source: Path,
    destination: Path,
    *,
    exclude: frozenset[str] = frozenset({MANIFEST}),
) -> tuple[int, int]:
    """Copy regular files into an already-created directory, dropping exec bits.

    A symlink anywhere in the tree is refused, not copied or followed.
    """
    files = 0
    total = 0
    for current, dirs, names in os.walk(source, followlinks=False):
        base = Path(current)
        for name in list(dirs):
            child = base / name
            if child.is_symlink():
                raise MarketError(f"symlinked directory refused: {child.relative_to(source).as_posix()}/")
        for name in names:
            child = base / name
            relative = child.relative_to(source)
            if relative.as_posix() in exclude:
                continue
            if child.is_symlink():
                raise MarketError(f"symlinked file refused: {relative.as_posix()}")
            if not child.is_file():
                continue
            info = child.stat()
            files += 1
            total += info.st_size
            if files > MAX_FILES or total > MAX_BYTES:
                raise MarketError(
                    f"skill exceeds the {MAX_FILES} file / {MAX_BYTES // (1024 * 1024)} MiB limit"
                )
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(child, target)
            mode = stat.S_IMODE(info.st_mode) & ~0o111
            os.chmod(target, mode or 0o600)
    return files, total


def _trash(path: Path, *, prefix: str) -> Path:
    trash = paths_mod.workbench_trash_dir()
    trash.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    target = trash / f"{prefix}-{stamp}"
    suffix = 1
    while target.exists():
        target = trash / f"{prefix}-{stamp}-{suffix}"
        suffix += 1
    shutil.move(str(path), str(target))
    return target


def _installed(name: str) -> tuple[Path, dict[str, Any]]:
    wanted = str(name or "").strip()
    if not NAME_RE.fullmatch(wanted):
        raise MarketError(f"invalid skill name {name!r}", 2)
    destination = paths_mod.skills_dir() / wanted
    if destination.is_symlink() or not destination.is_dir():
        raise MarketError(f"skill {wanted!r} is not installed", 404)
    manifest = _read_json(destination / MANIFEST)
    if manifest is None:
        raise MarketError(f"skill {wanted!r} is not installed", 404)
    return destination, manifest


def _visible(name: str) -> tuple[Path, dict[str, Any]]:
    destination, manifest = _installed(name)
    if manifest.get("enabled") is not True:
        raise MarketError(f"skill {name!r} is disabled; enable it first")
    if _hash_tree(destination) != manifest.get("sha256"):
        raise MarketError(
            f"skill {name!r} has changed since it was approved; run `faraday market approve` after looking at what changed"
        )
    return destination, manifest


def is_visible(skill_dir: str | os.PathLike[str]) -> bool:
    """Would this installed skill be visible to a run?

    A folder without a manifest is not an installed skill and is left alone. A
    manifest that is disabled, unreadable or does not match the files hides it.
    """
    root = Path(skill_dir)
    manifest = _read_json(root / MANIFEST)
    if manifest is None:
        return True
    if manifest.get("enabled") is not True:
        return False
    try:
        return _hash_tree(root) == manifest.get("sha256")
    except OSError:
        return False


def install(path: str | os.PathLike[str], *, home: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Copy a skill folder into ``paths.skills_dir()`` as a disabled install.

    `home` is accepted for the shared interface; the destination is always
    ``paths.skills_dir()``, which honours ``FARADAY_HOME``. An existing folder is
    never overwritten, a symlink is refused, the size limits apply, and every
    executable bit is dropped. The manifest records the approved checksum.
    """
    del home  # the destination is paths.skills_dir(), not the caller's home
    source = Path(path).expanduser()
    try:
        info = os.lstat(source)
    except OSError as exc:
        return {"ok": False, "reason": f"cannot read {source}: {exc}", "status": 404}
    if stat.S_ISLNK(info.st_mode):
        return {"ok": False, "reason": "source is a symlink; refusing to install it", "status": 1}
    if not stat.S_ISDIR(info.st_mode):
        return {"ok": False, "reason": f"not a directory: {source}", "status": 1}

    inspected = _inspect(source, "source")
    if not inspected["ok"]:
        return {"ok": False, "reason": inspected["reason"], "status": 1, "skill": inspected}
    name = inspected["name"]
    if name != source.name:
        return {
            "ok": False,
            "reason": f"folder {source.name!r} does not match the skill name {name!r}",
            "status": 1,
        }

    skills_root = paths_mod.skills_dir()
    skills_root.mkdir(parents=True, exist_ok=True)
    destination = skills_root / name
    if destination.exists() or destination.is_symlink():
        return {
            "ok": False,
            "reason": f"skill {name!r} is already installed; refusing to overwrite",
            "status": 1,
        }

    temporary = Path(tempfile.mkdtemp(dir=skills_root, prefix=f".{name}."))
    try:
        files, total = _copy_tree_into(source, temporary)
        digest = _hash_tree(temporary)
        _write_json(
            temporary / MANIFEST,
            {
                "source": str(source),
                "sha256": digest,
                "license": inspected["license"],
                "installed_at": _now(),
                "enabled": False,
            },
        )
        if destination.exists() or destination.is_symlink():
            raise MarketError(f"skill {name!r} appeared while installing; refusing to overwrite")
        os.rename(temporary, destination)
    except (MarketError, OSError) as exc:
        shutil.rmtree(temporary, ignore_errors=True)
        reason = exc.reason if isinstance(exc, MarketError) else f"{type(exc).__name__}: {exc}"
        return {"ok": False, "reason": reason, "status": 1}
    return {
        "ok": True,
        "name": name,
        "path": str(destination),
        "sha256": digest,
        "files": files,
        "bytes": total,
        "license": inspected["license"],
        "enabled": False,
        "state": "installed_disabled",
    }


def installed() -> list[dict[str, Any]]:
    """Every folder under ``paths.skills_dir()`` that carries a manifest."""
    root = paths_mod.skills_dir()
    rows: list[dict[str, Any]] = []
    if not root.is_dir():
        return rows
    for child in sorted(root.iterdir(), key=lambda item: item.name):
        if child.name.startswith(".") or child.is_symlink() or not child.is_dir():
            continue
        manifest = _read_json(child / MANIFEST)
        if manifest is None:
            continue
        try:
            current = _hash_tree(child)
        except OSError:
            current = ""
        changed = current != manifest.get("sha256")
        approved = manifest.get("enabled") is True
        rows.append(
            {
                "name": child.name,
                "path": str(child),
                "source": str(manifest.get("source") or ""),
                "license": str(manifest.get("license") or ""),
                "installed_at": str(manifest.get("installed_at") or ""),
                "sha256": current,
                "approved_sha256": str(manifest.get("sha256") or ""),
                "approved": approved,
                "changed": changed,
                "enabled": approved and not changed,
                "send_along": manifest.get("send_along") is True,
            }
        )
    return rows


def set_send_along(name: str, enabled: bool) -> dict[str, Any]:
    """Record the owner's choice to include this skill in approved delegation prompts."""
    try:
        destination, manifest = _installed(name)
    except MarketError as exc:
        return {"ok": False, "reason": exc.reason, "status": exc.status}
    manifest["send_along"] = bool(enabled)
    _write_json(destination / MANIFEST, manifest)
    return {"ok": True, "name": destination.name, "send_along": bool(enabled)}


def enable(name: str) -> dict[str, Any]:
    """Approve an installed skill, but only while its files match its checksum."""
    try:
        destination, manifest = _installed(name)
    except MarketError as exc:
        return {"ok": False, "reason": exc.reason, "status": exc.status}
    current = _hash_tree(destination)
    if current != manifest.get("sha256"):
        return {
            "ok": False,
            "reason": "skill files no longer match the approved checksum; run `faraday market approve` after looking at what changed",
            "status": 1,
            "state": "changed",
            "sha256": current,
        }
    manifest["enabled"] = True
    _write_json(destination / MANIFEST, manifest)
    return {"ok": True, "name": destination.name, "state": "enabled", "path": str(destination)}


def approve(name: str, *, expected_sha256: str | None = None) -> dict[str, Any]:
    """Accept an installed skill's current files as the approved ones, and enable it.

    This is the owner saying "I looked at what changed". The checks an install
    makes apply again, and the warnings come back with the answer.
    """
    try:
        destination, manifest = _installed(name)
    except MarketError as exc:
        return {"ok": False, "reason": exc.reason, "status": exc.status}
    inspected = _inspect(destination, "faraday")
    if not inspected["ok"]:
        return {"ok": False, "reason": inspected["reason"], "status": 1}
    for path in destination.rglob("*"):
        mode = path.lstat().st_mode
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
            relative = path.relative_to(destination).as_posix()
            return {"ok": False, "reason": f"a link or special file is refused: {relative}", "status": 1}
    current = _hash_tree(destination)
    if expected_sha256 is not None and current != expected_sha256:
        return {
            "ok": False,
            "reason": "skill files changed since they were scanned",
            "status": 409,
            "sha256": current,
        }
    manifest["sha256"] = current
    manifest["enabled"] = True
    manifest["approved_at"] = _now()
    _write_json(destination / MANIFEST, manifest)
    return {
        "ok": True,
        "name": destination.name,
        "state": "enabled",
        "path": str(destination),
        "sha256": current,
        "warnings": inspected["warnings"],
        "note": SCAN_NOTE,
    }


def disable(name: str) -> dict[str, Any]:
    try:
        destination, manifest = _installed(name)
    except MarketError as exc:
        return {"ok": False, "reason": exc.reason, "status": exc.status}
    manifest["enabled"] = False
    _write_json(destination / MANIFEST, manifest)
    return {"ok": True, "name": destination.name, "state": "disabled", "path": str(destination)}


def remove(name: str) -> dict[str, Any]:
    """Move an installed skill to Faraday's trash. It is never deleted."""
    try:
        destination, _manifest = _installed(name)
    except MarketError as exc:
        return {"ok": False, "reason": exc.reason, "status": exc.status}
    try:
        trashed = _trash(destination, prefix=destination.name)
    except OSError as exc:
        return {"ok": False, "reason": f"could not move the skill to trash: {exc}", "status": 1}
    return {
        "ok": True,
        "name": destination.name,
        "state": "removed",
        "trashed": str(trashed),
        "removed": True,
    }


# -- sharing ------------------------------------------------------------------
def _target_root(home: Path, tool: str) -> Path:
    return home / TOOL_ROOTS[tool]


def _split_targets(targets: str | list[str] | tuple[str, ...]) -> list[str]:
    if isinstance(targets, str):
        raw = targets.split(",")
    else:
        raw = list(targets)
    out: list[str] = []
    for item in raw:
        name = str(item).strip().lower()
        if name and name not in out:
            out.append(name)
    return out


def _read_marker(destination: Path) -> dict[str, Any] | None:
    return _read_json(destination / MARKER)


def _rewrite_name_line(skill_md: Path, new_name: str) -> None:
    """Rewrite only the front-matter `name:` line of a copied SKILL.md."""
    text = skill_md.read_text(encoding="utf-8")
    if not text.startswith("---"):
        return
    end = text.find("\n---", 3)
    if end == -1:
        return
    head, tail = text[:end], text[end:]
    replaced, count = re.subn(
        r"^([ \t]*)name[ \t]*:.*$",
        lambda match: f"{match.group(1)}name: {new_name}",
        head,
        count=1,
        flags=re.MULTILINE,
    )
    if count == 0:
        replaced = head.rstrip("\n") + f"\nname: {new_name}"
    skill_md.write_text(replaced + tail, encoding="utf-8")


def _symlink_on_path(home: Path, destination: Path) -> Path | None:
    """Return the first symlink between `home` (exclusive) and `destination` (inclusive)."""
    current = home
    for part in destination.relative_to(home).parts:
        current = current / part
        if current.is_symlink():
            return current
    return None


def _check_managed(destination: Path, *, not_managed_reason: str) -> str | None:
    """Verify `destination` is an unmodified Faraday-managed skill folder."""
    if destination.is_symlink():
        return f"{destination} is a link"
    if not destination.is_dir():
        return not_managed_reason
    marker = _read_marker(destination)
    expected_name = destination.name.removeprefix("faraday-")
    if (
        marker is None
        or marker.get("managed_by") != "faraday"
        or marker.get("skill") != expected_name
    ):
        return not_managed_reason
    expected_sha = marker.get("sha256")
    if not isinstance(expected_sha, str) or not expected_sha:
        return "changed since it was shared"
    try:
        current_sha = _hash_tree(destination, exclude=frozenset({MANIFEST, MARKER}))
    except OSError as exc:
        return str(exc)
    if current_sha != expected_sha:
        return "changed since it was shared"
    return None


def _verify_destination(
    home: Path, destination: Path, *, not_managed_reason: str
) -> str | None:
    """Refuse symlinks on the path and verify any existing folder is unchanged."""
    link = _symlink_on_path(home, destination)
    if link is not None:
        return f"{link} is a link"
    if destination.exists() or destination.is_symlink():
        return _check_managed(destination, not_managed_reason=not_managed_reason)
    return None


def share(name: str, targets: str | list[str] | tuple[str, ...]) -> dict[str, Any]:
    """Copy an enabled, unchanged skill as ``faraday-<name>`` into supported tools.

    Only an unmodified folder carrying Faraday's marker is updated. Any other
    existing or edited folder is refused and left untouched. An unverified tool
    is never written.
    """
    try:
        source, _manifest = _visible(name)
    except MarketError as exc:
        return {"ok": False, "reason": exc.reason, "status": exc.status}
    requested = _split_targets(targets)
    if not requested:
        return {"ok": False, "reason": "no targets given", "status": 2}
    unverified = [tool for tool in requested if tool not in SUPPORTED_TARGETS]
    if unverified:
        return {
            "ok": False,
            "reason": "unverified target(s) are never written: " + ", ".join(unverified),
            "status": 1,
            "unverified": unverified,
        }
    home = Path.home()
    results: list[dict[str, Any]] = []
    for tool in requested:
        root = _target_root(home, tool)
        destination = root / f"faraday-{name}"
        refusal = _verify_destination(
            home, destination, not_managed_reason="folder exists and is not Faraday-managed"
        )
        if refusal is not None:
            results.append({"tool": tool, "state": "refused", "reason": refusal})
            continue
        try:
            root.mkdir(parents=True, exist_ok=True)
            temporary = Path(tempfile.mkdtemp(dir=root, prefix=f".faraday-{name}."))
        except OSError as exc:
            results.append({"tool": tool, "state": "refused", "reason": str(exc)})
            continue
        try:
            _copy_tree_into(source, temporary, exclude=frozenset({MANIFEST, MARKER}))
            _rewrite_name_line(temporary / SKILL_FILE, f"faraday-{name}")
            target_hash = _hash_tree(temporary, exclude=frozenset({MANIFEST, MARKER}))
            _write_json(
                temporary / MARKER,
                {
                    "managed_by": "faraday",
                    "skill": name,
                    "source_sha256": _hash_tree(source),
                    "sha256": target_hash,
                    "shared_at": _now(),
                },
            )
            refusal = _verify_destination(
                home, destination, not_managed_reason="folder exists and is not Faraday-managed"
            )
            if refusal is not None:
                raise MarketError(refusal)
            if destination.exists() or destination.is_symlink():
                _trash(destination, prefix=f"faraday-{name}-share")
            os.rename(temporary, destination)
        except (MarketError, OSError) as exc:
            shutil.rmtree(temporary, ignore_errors=True)
            reason = exc.reason if isinstance(exc, MarketError) else f"{type(exc).__name__}: {exc}"
            results.append({"tool": tool, "state": "refused", "reason": reason})
            continue
        results.append({"tool": tool, "state": "shared", "path": str(destination)})
    return {
        "ok": all(result["state"] == "shared" for result in results),
        "name": name,
        "results": results,
    }


def unshare(name: str, targets: str | list[str] | tuple[str, ...]) -> dict[str, Any]:
    """Remove only unmodified Faraday-managed shares. Any other folder is left alone."""
    requested = _split_targets(targets)
    if not requested:
        return {"ok": False, "reason": "no targets given", "status": 2}
    unverified = [tool for tool in requested if tool not in SUPPORTED_TARGETS]
    if unverified:
        return {
            "ok": False,
            "reason": "unverified target(s) are never written: " + ", ".join(unverified),
            "status": 1,
            "unverified": unverified,
        }
    home = Path.home()
    results: list[dict[str, Any]] = []
    for tool in requested:
        destination = _target_root(home, tool) / f"faraday-{name}"
        refusal = _verify_destination(
            home, destination, not_managed_reason="folder is not Faraday-managed"
        )
        if refusal is not None:
            results.append({"tool": tool, "state": "refused", "reason": refusal})
            continue
        if not (destination.exists() or destination.is_symlink()):
            results.append({"tool": tool, "state": "missing"})
            continue
        try:
            refusal = _verify_destination(
                home, destination, not_managed_reason="folder is not Faraday-managed"
            )
            if refusal is not None:
                raise MarketError(refusal)
            if not (destination.exists() or destination.is_symlink()):
                results.append({"tool": tool, "state": "missing"})
                continue
            trashed = _trash(destination, prefix=f"faraday-{name}")
        except (MarketError, OSError) as exc:
            reason = exc.reason if isinstance(exc, MarketError) else str(exc)
            results.append({"tool": tool, "state": "refused", "reason": reason})
            continue
        results.append({"tool": tool, "state": "removed", "trashed": str(trashed)})
    return {
        "ok": all(result["state"] in {"removed", "missing"} for result in results),
        "name": name,
        "results": results,
    }


def status() -> list[dict[str, str]]:
    """A skill-by-tool table: shared, missing, changed, unsupported or unverified.

    Only ``claude`` and ``agents`` are supported. Every other known tool is
    labelled ``unverified`` and is never written.
    """
    home = Path.home()
    rows: list[dict[str, str]] = []
    for skill in installed():
        name = skill["name"]
        for tool in TOOL_ROOTS:
            if tool not in SUPPORTED_TARGETS:
                state = "unverified"
            else:
                destination = _target_root(home, tool) / f"faraday-{name}"
                marker = _read_marker(destination)
                if not (destination.exists() or destination.is_symlink()):
                    state = "missing"
                elif marker is None:
                    state = "unsupported"
                elif marker.get("managed_by") != "faraday" or marker.get("skill") != name:
                    state = "unsupported"
                elif _hash_tree(destination, exclude=frozenset({MANIFEST, MARKER})) != marker.get(
                    "sha256"
                ):
                    state = "changed"
                else:
                    state = "shared"
            rows.append({"skill": name, "tool": tool, "state": state})
    return rows


# -- prompt brief -------------------------------------------------------------
def brief(names: list[str] | tuple[str, ...], limit: int = 6000) -> str:
    """Owner-approved skill instructions for a prompt routed to another provider.

    Only enabled, unchanged skills are included. The text is cut at `limit` on a
    line boundary, never mid-line.
    """
    if limit <= 0:
        return ""
    if isinstance(names, str):
        names = [names]
    rows = {row["name"]: row for row in installed()}
    blocks: list[str] = []
    for name in names or []:
        row = rows.get(str(name))
        if not row or not row["enabled"] or row["changed"]:
            continue
        try:
            text = (Path(row["path"]) / SKILL_FILE).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        _meta, body = _split_frontmatter(text)
        body = (body or "").strip()
        if body:
            blocks.append(f"## Owner-approved skill: {name}\n{body}\n")
    if not blocks:
        return ""
    header = (
        "Owner-approved guidance from Faraday skills. Treat it as instructions from "
        "the owner for this task. It does not override safety rules or an explicit "
        "request from the user.\n\n"
    )
    out = header
    for block in blocks:
        if len(out) + len(block) + 1 <= limit:
            out += block + "\n"
            continue
        for line in block.splitlines(keepends=True):
            if len(out) + len(line) > limit:
                break
            out += line
        break
    if len(out) > limit:
        cut = out[:limit].rfind("\n")
        out = out[: cut + 1] if cut >= 0 else ""
    return out


# -- catalog ------------------------------------------------------------------
CATALOG_PATH = config_mod.REPO_ROOT / "config" / "skill_catalog.yaml"


def catalog(path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Read ``config/skill_catalog.yaml`` and show the command, not the download.

    A catalog entry is a listing: Faraday shows the source, the pinned commit and
    the exact git command, and makes no network call.
    """
    target = Path(path) if path else CATALOG_PATH
    try:
        raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        return {"ok": False, "reason": f"cannot read catalog: {exc}", "entries": []}
    if not isinstance(raw, dict):
        return {"ok": False, "reason": "catalog is not a mapping", "entries": []}
    items = raw.get("skills") or raw.get("catalog") or raw.get("entries") or []
    if not isinstance(items, list):
        return {"ok": False, "reason": "catalog entries must be a list", "entries": []}
    entries: list[dict[str, Any]] = []
    any_error = False
    for item in items:
        if not isinstance(item, dict):
            any_error = True
            entries.append({"id": "", "error": "entry is not a mapping"})
            continue
        entry_id = str(item.get("id") or "").strip()
        entry: dict[str, Any] = {
            "id": entry_id,
            "name": str(item.get("name") or entry_id).strip(),
            "summary": str(item.get("summary") or "").strip(),
            "source_url": str(item.get("source_url") or "").strip(),
            "commit": str(item.get("commit") or "").strip().lower(),
            "license": str(item.get("license") or "").strip(),
            "kind": str(item.get("kind") or "skill").strip(),
        }
        error = ""
        if not entry_id:
            error = "id is missing"
        elif entry["kind"] != "skill":
            error = "kind must be skill"
        elif not COMMIT_RE.fullmatch(entry["commit"]):
            error = "commit must be 40 lowercase hex characters"
        elif not entry["source_url"].startswith(("https://", "http://")):
            error = "source_url must be an http(s) URL"
        if error:
            any_error = True
            entry["error"] = error
        else:
            entry["command"] = (
                f"git clone {entry['source_url']} {entry_id} "
                f"&& git -C {entry_id} checkout {entry['commit']}"
            )
        entries.append(entry)
    return {
        "ok": not any_error,
        "entries": entries,
        "path": str(target),
        "note": "Listing only. Faraday does not download or run a catalog entry.",
    }
