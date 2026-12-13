"""Persistent Box verdict index and workspace scanner.

Caches deterministic file verdicts keyed by (realpath, size, mtime_ns, sha256_64k)
so Tier C background/manual scans and later Tier A shims skip unchanged files quickly.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from faraday_ops import paths
from faraday_ops.box.classify import classify_file
from faraday_ops.box.policy import Verdict

INDEX_VERSION = 1
SKIP_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache"})


def index_path(home: Path | None = None) -> Path:
    """Return the path to the persistent Box verdict index."""
    return paths.home(home) / "box" / "index.json"


def file_fingerprint(path: Path) -> dict[str, Any]:
    """Compute a fingerprint for a file: realpath, size, mtime_ns, sha256 of first 64KB."""
    realpath = os.path.realpath(path)
    st = os.stat(realpath)
    with open(realpath, "rb") as f:
        data = f.read(65536)
    digest = hashlib.sha256(data).hexdigest()
    return {
        "realpath": realpath,
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "sha256_64k": digest,
    }


class BoxIndex:
    """Persistent cache of file verdicts keyed by fingerprint."""

    @classmethod
    def load(cls, home: Path | None = None) -> BoxIndex:
        """Load the index from disk, recovering gracefully on any error."""
        idx = cls()
        idx._entries = {}
        idx._home = home
        try:
            path = index_path(home)
            if not path.is_file():
                return idx
            with path.open("r", encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                return idx
            if raw.get("version") != INDEX_VERSION:
                return idx
            entries = raw.get("entries")
            if not isinstance(entries, dict):
                return idx
            idx._entries = entries
        except (OSError, json.JSONDecodeError, KeyError, TypeError):
            pass
        return idx

    def get(self, path: Path) -> Verdict | None:
        """Return a cached Verdict if the file fingerprint matches, else None."""
        try:
            fp = file_fingerprint(path)
        except OSError:
            return None
        realpath = fp["realpath"]
        entry = self._entries.get(realpath)
        if not isinstance(entry, dict):
            return None
        if entry.get("size") != fp["size"]:
            return None
        if entry.get("mtime_ns") != fp["mtime_ns"]:
            return None
        if entry.get("sha256_64k") != fp["sha256_64k"]:
            return None
        try:
            return Verdict(
                boxed=entry["boxed"],
                confidence=entry["confidence"],
                reason=entry["reason"],
                pattern=entry.get("pattern"),
            )
        except (KeyError, TypeError):
            return None

    def put(self, path: Path, verdict: Verdict) -> None:
        """Store a verdict for a file."""
        try:
            fp = file_fingerprint(path)
        except OSError:
            return
        realpath = fp["realpath"]
        self._entries[realpath] = {
            "size": fp["size"],
            "mtime_ns": fp["mtime_ns"],
            "sha256_64k": fp["sha256_64k"],
            "boxed": verdict.boxed,
            "confidence": verdict.confidence,
            "reason": verdict.reason,
            "pattern": verdict.pattern,
            "updated_at": time.time(),
        }

    def prune(self, max_entries: int = 10_000) -> int:
        """Drop oldest entries beyond max_entries, return count removed."""
        if len(self._entries) <= max_entries:
            return 0
        sorted_keys = sorted(self._entries.keys(), key=lambda k: self._entries[k].get("updated_at", 0))
        drop_count = len(sorted_keys) if max_entries <= 0 else len(sorted_keys) - max_entries
        to_remove = sorted_keys[:drop_count]
        for k in to_remove:
            del self._entries[k]
        return len(to_remove)

    def save(self) -> Path:
        """Atomically save the index to disk."""
        path = index_path(self._home)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            path.parent.chmod(0o700)
        except OSError:
            pass
        tmp = path.with_suffix(".tmp")
        data = {"version": INDEX_VERSION, "entries": self._entries}
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(data, f)
        tmp.chmod(0o600)
        os.replace(tmp, path)
        return path


@dataclass(frozen=True)
class ScanReport:
    """Result of a workspace scan."""
    workspace: str
    scanned: int
    cached: int
    boxed_high: int
    boxed_medium: int
    not_boxed: int
    skipped: int
    took_s: float
    items: list[dict[str, Any]]


def scan_workspace(
    workspace: Path,
    *,
    cfg: dict[str, Any] | None = None,
    home: Path | None = None,
    refresh: bool = False,
    max_files: int = 2000,
) -> ScanReport:
    """Walk workspace, classify files, cache verdicts, return report."""
    start = time.monotonic()
    scanned = 0
    cached = 0
    boxed_high = 0
    boxed_medium = 0
    not_boxed = 0
    skipped = 0
    items: list[dict[str, Any]] = []
    idx = BoxIndex.load(home)
    workspace_resolved = Path(os.path.realpath(workspace))
    file_count = 0

    for root, dirs, files in os.walk(workspace_resolved, followlinks=False):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fname in files:
            if file_count >= max_files:
                break
            fpath = Path(root) / fname
            try:
                rel = fpath.relative_to(workspace_resolved)
            except ValueError:
                skipped += 1
                continue
            try:
                fp = file_fingerprint(fpath)
            except OSError:
                skipped += 1
                continue
            realpath = fp["realpath"]
            if not realpath.startswith(str(workspace_resolved) + os.sep) and realpath != str(workspace_resolved):
                skipped += 1
                continue
            file_count += 1
            if not refresh:
                v = idx.get(fpath)
                if v is not None:
                    cached += 1
                    if v.boxed:
                        if v.confidence == "high":
                            boxed_high += 1
                        elif v.confidence == "medium":
                            boxed_medium += 1
                    else:
                        not_boxed += 1
                    items.append({"path": str(rel), "confidence": v.confidence, "reason": v.reason, "pattern": v.pattern})
                    continue
            v = classify_file(fpath, workspace=workspace_resolved, cfg=cfg, home=home)
            idx.put(fpath, v)
            scanned += 1
            if v.boxed:
                if v.confidence == "high":
                    boxed_high += 1
                elif v.confidence == "medium":
                    boxed_medium += 1
            else:
                not_boxed += 1
            items.append({"path": str(rel), "confidence": v.confidence, "reason": v.reason, "pattern": v.pattern})

    idx.save()
    took = time.monotonic() - start
    return ScanReport(
        workspace=str(workspace_resolved),
        scanned=scanned,
        cached=cached,
        boxed_high=boxed_high,
        boxed_medium=boxed_medium,
        not_boxed=not_boxed,
        skipped=skipped,
        took_s=took,
        items=items,
    )