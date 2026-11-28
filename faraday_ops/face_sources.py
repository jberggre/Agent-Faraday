"""Satellite names for the eye, read from worktree files and the workbench store."""
from __future__ import annotations

import contextlib
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path

from . import config as config_mod
from . import paths
from .face_satellites import MAX_SATELLITES

_PROJECTS_QUERY = (
    "SELECT name FROM projects ORDER BY pinned DESC, "
    "CASE WHEN last_opened_at IS NULL THEN 1 ELSE 0 END, "
    "last_opened_at DESC, name, path"
)


def worktree_names(repo_root: Path) -> list[str]:
    """Names of the checkout folders of the repo's open linked worktrees."""
    names: set[str] = set()
    with contextlib.suppress(Exception):
        git_dir = Path(repo_root) / ".git"
        if not git_dir.is_dir():
            return []
        for entry in (git_dir / "worktrees").iterdir():
            with contextlib.suppress(Exception):  # one stale entry must not hide the rest
                raw = (entry / "gitdir").read_text(encoding="utf-8").strip()
                if not raw:
                    continue
                gitdir = Path(raw)
                if not gitdir.is_absolute():
                    gitdir = entry / gitdir
                checkout = gitdir.parent if gitdir.name == ".git" else gitdir
                if checkout.is_dir():
                    names.add(checkout.name)
    return sorted(names)


def project_names(db_path: Path | None = None) -> list[str]:
    """Registered project names, read from the workbench database without writing it."""
    names: list[str] = []
    with contextlib.suppress(Exception):
        path = Path(db_path) if db_path is not None else paths.workbench_db()
        uri = f"{path.resolve().as_uri()}?mode=ro"
        with contextlib.closing(
            sqlite3.connect(uri, uri=True, timeout=0.2)
        ) as connection:
            rows = connection.execute(_PROJECTS_QUERY).fetchall()
        names = [row[0] for row in rows if isinstance(row[0], str) and row[0]]
    return names


class SatelliteSource:
    """A cached, bounded list of worktree and project names for the face."""

    def __init__(
        self,
        repo_root: Path | None = None,
        db_path: Path | None = None,
        ttl_s: float = 10.0,
        clock: Callable[[], float] = time.monotonic,
        limit: int = MAX_SATELLITES,
    ) -> None:
        self.repo_root = config_mod.REPO_ROOT if repo_root is None else Path(repo_root)
        self.db_path = db_path
        self.ttl_s = ttl_s
        self.clock = clock
        self.limit = limit
        self._names: list[str] | None = None
        self._refreshed_at: float | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._closed = False

    def names(self, background: bool = True) -> list[str]:
        """Return cached names at once; refresh stale names off the frame thread."""
        with self._lock:
            cached = list(self._names) if self._names is not None else []
            now = self.clock()
            stale = (
                self._names is None
                or self._refreshed_at is None
                or now - self._refreshed_at >= self.ttl_s
            )
            if not stale or self._closed:
                return cached
        if not background:
            self._refresh()
            with self._lock:
                return list(self._names) if self._names is not None else []
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._refresh, daemon=True)
                self._thread.start()
        return cached

    def _refresh(self) -> None:
        """Read the sources and publish a new snapshot; never raise to the thread."""
        with contextlib.suppress(Exception):  # a bad source must not kill the eye
            worktrees = worktree_names(self.repo_root)
            projects = project_names(self.db_path)
            seen: set[str] = set()
            combined: list[str] = []
            for name in [*worktrees, *projects]:
                if isinstance(name, str) and name and name not in seen:
                    seen.add(name)
                    combined.append(name)
            with self._lock:
                self._names = combined[: max(0, self.limit)]
                self._refreshed_at = self.clock()

    def close(self) -> None:
        """Stop and join any background refresh."""
        with self._lock:
            self._closed = True
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
