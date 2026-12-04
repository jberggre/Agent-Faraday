"""Configured workspace roots and their read-only git state.

A coding run is only allowed inside one of these roots. The declaration is the
configuration, not a path the browser sends: `resolve()` canonicalizes the
workspace *after* symlink resolution and refuses anything outside a root.
Workspaces are never written here; git status is a read-only probe.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import agents as agents_mod
from .. import config as config_mod
from .. import paths
from . import gitsafe

Runner = Callable[[list[str]], subprocess.CompletedProcess[str]]


class WorkspaceError(ValueError):
    """A workspace is unknown, unavailable, or outside the configured roots."""


class ProjectsHomeError(WorkspaceError):
    """The configured projects_home cannot be used as a project root."""


PROJECT_FOLDERS_FILE = "project_folders.json"
MAX_EXTRA_ROOTS = 200


@dataclass(frozen=True)
class Workspace:
    id: str
    path: Path
    label: str
    branch: str = ""
    status: str = "unknown"
    changes: int = 0
    available: bool = True
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "path": str(self.path),
            "label": self.label,
            "branch": self.branch,
            "status": self.status,
            "changes": self.changes,
            "dirty": self.changes > 0,
            "available": self.available,
            "detail": self.detail,
        }


def _now() -> str:
    return datetime.now(UTC).isoformat()


def workspace_id(path: Path) -> str:
    return "ws-" + hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:12]


def configured_roots(cfg: dict[str, Any]) -> list[str] | None:
    """Configured roots, or None when this profile has not opted in.

    `workbench.workspaces.roots` is the Task 7 setting. Existing profiles that
    already name deliberate offload roots are reused rather than duplicating a
    second allowlist; a profile with neither keeps the pre-Task-7 behaviour and
    is not silently restricted by a new default.
    """
    raw = config_mod.get(cfg, "workbench", "workspaces", "roots")
    if raw is None:
        raw = config_mod.get(cfg, "offload", "cwd_roots")
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        raise WorkspaceError("workspace roots must be a list of paths")
    return [str(item) for item in raw if str(item).strip()]


def configured_projects_home(cfg: dict[str, Any]) -> str | None:
    raw = config_mod.get(cfg, "workbench", "projects_home")
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ProjectsHomeError("projects_home must be a string path")
    return raw


_UNSET = object()


def _default_runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
    # Runs on every bootstrap, on the host: never run a program the
    # repository's config names (filters, textconv, fsmonitor, hooks).
    repo = Path(argv[argv.index("-C") + 1]) if "-C" in argv else Path.cwd()
    return gitsafe.run(argv, repo, timeout=10)


class WorkspaceService:
    def __init__(
        self,
        cfg: dict[str, Any],
        *,
        roots: Iterable[str] | None = None,
        repo_root: str | os.PathLike[str] | None = None,
        runner: Runner | None = None,
        projects_home: Any = _UNSET,
        home: str | os.PathLike[str] | None = None,
        install_root: str | os.PathLike[str] | None = None,
    ) -> None:
        self.cfg = cfg
        self.repo_root = Path(repo_root or agents_mod.REPO_ROOT).expanduser().resolve()
        self.install_root = (
            Path(install_root or config_mod.REPO_ROOT).expanduser().resolve()
        )
        self.home = Path(home).expanduser().resolve() if home is not None else Path.home().resolve()
        raw = list(roots) if roots is not None else configured_roots(cfg)
        self.configured = [
            str(item).strip() for item in (raw or []) if str(item).strip()
        ]
        configured_home = (
            configured_projects_home(cfg)
            if projects_home is _UNSET
            else projects_home
        )
        self.projects_home = self._expand_projects_home(configured_home)
        self._runner = runner or _default_runner
        self._roots = self._resolve_roots(self.configured)
        self._by_id = {workspace_id(path): path for path in self._roots}
        self._internal_roots: list[Path] = []
        self.refresh_extra_roots()

    def _extra_roots_path(self) -> Path:
        return paths.state_file(PROJECT_FOLDERS_FILE)

    def _read_raw_entries(self) -> list[str]:
        try:
            entries = json.loads(self._extra_roots_path().read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return []
        if not isinstance(entries, list):
            return []
        return [
            item.strip()
            for item in entries
            if isinstance(item, str)
            and item.strip()
            and Path(item).is_absolute()
            and ".." not in Path(item).parts
        ]

    def _read_extra_roots(self) -> list[Path]:
        try:
            entries = json.loads(self._extra_roots_path().read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return []
        if not isinstance(entries, list) or len(entries) > MAX_EXTRA_ROOTS:
            return []
        roots: list[Path] = []
        for item in entries:
            if not isinstance(item, str) or not item.strip():
                continue
            candidate = Path(item)
            if not candidate.is_absolute() or ".." in candidate.parts:
                continue
            try:
                info = candidate.lstat()
                resolved = candidate.resolve(strict=True)
            except OSError:
                continue
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                continue
            if not resolved.is_relative_to(self.home):
                continue
            if resolved not in roots:
                roots.append(resolved)
        return roots

    @staticmethod
    def _write_extra_roots(entries: list[str]) -> None:
        target = paths.state_file(PROJECT_FOLDERS_FILE)
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        try:
            temporary.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")
            temporary.chmod(0o600)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)

    def add_extra_root(self, path: Path) -> None:
        resolved = Path(path).resolve(strict=True)
        if not resolved.is_relative_to(self.home):
            raise WorkspaceError("workspace is outside the configured roots")
        entries = self._read_raw_entries()
        text = str(resolved)
        if text not in entries:
            entries.append(text)
        self._write_extra_roots(entries[-MAX_EXTRA_ROOTS:])
        self.refresh_extra_roots()

    def refresh_extra_roots(self) -> list[Path]:
        self._extra_roots = self._read_extra_roots()
        base = self._resolve_roots(self.configured)
        if self.projects_home is not None:
            # It exists only because New project made it, so it stays allowed after a
            # restart; a link or a file in its place never is.
            try:
                self._validate_projects_home(self.projects_home)
                project_home = self.projects_home.resolve(strict=True)
            except (OSError, ProjectsHomeError):
                project_home = None
            if project_home is not None:
                if project_home in base:
                    base.remove(project_home)
                base.insert(0, project_home)
        for extra in self._extra_roots:
            if extra not in base:
                base.append(extra)
        self._roots = base
        self._by_id = {workspace_id(path): path for path in base}
        return list(base)

    def _resolve_roots(self, roots: Iterable[str]) -> list[Path]:
        resolved: list[Path] = []
        for raw in roots:
            candidate = Path(raw).expanduser()
            if not candidate.is_absolute():
                candidate = self.repo_root / candidate
            try:
                path = candidate.resolve(strict=True)
            except OSError:
                continue
            if not path.is_dir() or path in resolved:
                continue
            resolved.append(path)
        return resolved

    def _expand_projects_home(
        self, raw: str | os.PathLike[str] | None
    ) -> Path | None:
        if raw is None:
            return None
        text = str(raw).strip()
        if not text:
            return None
        try:
            candidate = Path(text).expanduser()
        except RuntimeError as exc:
            raise ProjectsHomeError(f"could not expand projects_home: {text}: {exc}") from exc
        if not candidate.is_absolute():
            candidate = self.repo_root / candidate
        return candidate

    def _validate_projects_home(self, path: Path) -> None:
        try:
            info = path.lstat()
        except FileNotFoundError:
            return
        except OSError as exc:
            raise ProjectsHomeError(
                f"projects_home is not available: {path}: {exc}"
            ) from exc
        if stat.S_ISLNK(info.st_mode):
            raise ProjectsHomeError(f"projects_home must not be a symlink: {path}")
        if not stat.S_ISDIR(info.st_mode):
            raise ProjectsHomeError(f"projects_home must be a directory: {path}")

    def ensure_projects_home(self) -> Path | None:
        if self.projects_home is None:
            return None
        path = self.projects_home
        self._validate_projects_home(path)
        if not path.exists():
            try:
                path.mkdir(mode=0o755, parents=True)
                path.chmod(0o755)
            except OSError as exc:
                raise ProjectsHomeError(
                    f"could not create projects_home: {path}: {exc}"
                ) from exc
        resolved = path.resolve(strict=True)
        if resolved not in self._roots:
            self._roots.insert(0, resolved)
            self._by_id[workspace_id(resolved)] = resolved
        return resolved

    def register_internal_root(self, path: Path) -> None:
        """Register a private/internal root that survives refresh_extra_roots.

        Internal roots are always allowed by ``resolve()`` but never appear in
        ``scan_roots()`` or as discovered projects.
        """
        resolved = Path(path).resolve(strict=True)
        if resolved not in self._internal_roots:
            self._internal_roots.append(resolved)

    def scan_roots(self) -> list[Path]:
        if self.projects_home is None:
            return self.roots
        self._validate_projects_home(self.projects_home)
        if not self.projects_home.is_dir():
            return self.roots
        home = self.projects_home.resolve(strict=True)
        roots = self.roots
        if home in roots:
            return roots
        return [home, *roots]

    @property
    def roots(self) -> list[Path]:
        return list(self._roots)

    def list(self) -> dict[str, Any]:
        rows = [self._row(path) for path in self._roots]
        return {
            "ok": True,
            "at": _now(),
            "roots": [str(path) for path in self._roots],
            "rows": rows,
        }

    def get(self, workspace_id_value: str) -> dict[str, Any]:
        path = self._by_id.get(str(workspace_id_value).strip())
        if path is None:
            raise WorkspaceError("workspace is not registered")
        return {"ok": True, "at": _now(), "workspace": self._row(path)}

    def resolve(self, value: str) -> Path:
        """Resolve a path or workspace id to one allowed canonical directory."""
        text = str(value or "").strip()
        if not text:
            raise WorkspaceError("workspace is required")
        if text in self._by_id:
            return self._by_id[text]
        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            candidate = self.repo_root / candidate
        try:
            path = candidate.resolve(strict=True)
        except OSError as exc:
            raise WorkspaceError(f"workspace is not available: {text}: {exc}") from exc
        if not path.is_dir():
            raise WorkspaceError("workspace must be a directory")
        for root in [*self._roots, *self._internal_roots]:
            if path == root or path.is_relative_to(root):
                return path
        raise WorkspaceError("workspace is outside the configured roots")

    def _row(self, path: Path) -> dict[str, Any]:
        branch, changes, status, detail = self._git(path)
        return Workspace(
            id=workspace_id(path),
            path=path,
            label=path.name or str(path),
            branch=branch,
            status=status,
            changes=changes,
            detail=detail,
        ).as_dict()

    def _git(self, path: Path) -> tuple[str, int, str, str]:
        try:
            result = self._runner(
                ["git", *gitsafe.SAFE_OPTIONS, "-C", str(path), "status", "--short", "--branch"]
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return "", 0, "unavailable", f"git status unavailable: {exc}"
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "not a git work tree").strip()
            return "", 0, "not_a_repo", detail[:500]
        lines = [line for line in (result.stdout or "").splitlines() if line.strip()]
        branch = ""
        if lines and lines[0].startswith("##"):
            header = lines[0][2:].strip()
            branch = header.split("...", 1)[0].split(" ", 1)[0]
            lines = lines[1:]
        changes = len(lines)
        return branch, changes, "clean" if changes == 0 else "dirty", ""
