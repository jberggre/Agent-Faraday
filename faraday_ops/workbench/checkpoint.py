"""Pre-write file snapshots so a run can be rolled back.

Snapshots live outside the repository under a *root* directory the caller passes in
(the real one will be ``~/.faraday/rollback``)::

    root/<run_id>/<step>/manifest.json
    root/<run_id>/<step>/files/<relative path>

No git is needed, so it works in any folder. A rollback never overwrites work the owner did
after the run: a file that no longer matches what the run left is refused unless forced, and
only directories the run itself created are ever removed.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MAX_FILE_BYTES = 5_000_000  # a larger file is recorded as skipped, not copied
MAX_RUN_BYTES = 200_000_000  # per-run snapshot budget
_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
ABSENT = "absent"


class CheckpointError(RuntimeError):
    """A checkpoint operation cannot proceed (bad path or run id, budget spent)."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _current_sha(path: Path) -> str:
    return _sha256(path) if path.is_file() else ABSENT


def _diff(snapshot: Path | None, current: Path, limit: int = 4000) -> str:
    """Unified diff of the snapshot against what is on disk now; '' for binary or missing files."""
    if snapshot is None or not current.is_file():
        return ""
    try:
        before = snapshot.read_bytes().decode("utf-8")
        after = current.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return ""
    lines = difflib.unified_diff(
        before.splitlines(keepends=True), after.splitlines(keepends=True), fromfile="snapshot", tofile="current"
    )
    return "".join(lines)[:limit]


def _write_manifest(path: Path, data: dict[str, Any]) -> None:
    """Replace the manifest atomically (a temp file in the same directory, then os.replace)."""
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
        os.replace(temporary, path)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise


def _check_run_id(run_id: str) -> None:
    if not _RUN_ID.fullmatch(run_id or "") or ".." in run_id:
        raise CheckpointError(f"invalid run id: {run_id!r}")


def _safe_relative(workspace: Path, rel: str) -> Path:
    """The absolute path for `rel`, or CheckpointError if it could leave the workspace."""
    path = Path(rel)
    if path.is_absolute():
        raise CheckpointError(f"absolute path refused: {rel}")
    if ".." in path.parts:
        raise CheckpointError(f"path traversal refused: {rel}")
    resolved = (workspace / path).resolve()
    try:
        resolved.relative_to(workspace)
    except ValueError:
        raise CheckpointError(f"path resolves outside the workspace: {rel}") from None
    return resolved  # write only where the check looked, never through a path that could be swapped


class CheckpointStore:
    """Snapshots taken before approved writes, and the rollback that uses them."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)

    def _run_dir(self, run_id: str) -> Path:
        _check_run_id(run_id)
        return self._root / run_id

    @staticmethod
    def _step_numbers(run_dir: Path) -> list[int]:
        if not run_dir.is_dir():
            return []
        return sorted(int(d.name) for d in run_dir.iterdir() if d.is_dir() and d.name.isdigit())

    @staticmethod
    def _bytes_stored(run_dir: Path) -> int:
        return sum(f.stat().st_size for f in run_dir.rglob("*") if f.is_file()) if run_dir.is_dir() else 0

    def begin(self, run_id: str, workspace: Path, rel_paths: Sequence[str]) -> int:
        """Snapshot `rel_paths` before the run writes them; returns the step number (1, 2, 3...).

        Nothing is recorded if any path is refused or the run's budget would be exceeded.
        """
        run_dir = self._run_dir(run_id)
        ws = Path(workspace).resolve()
        targets = [(rel, _safe_relative(ws, rel)) for rel in rel_paths]

        needed = sum(
            target.stat().st_size for _, target in targets if target.is_file() and target.stat().st_size <= MAX_FILE_BYTES
        )
        if self._bytes_stored(run_dir) + needed > MAX_RUN_BYTES:
            raise CheckpointError("run snapshot budget spent")

        step = (self._step_numbers(run_dir) or [0])[-1] + 1
        step_dir = run_dir / str(step)
        files_dir = step_dir / "files"
        files_dir.mkdir(parents=True)

        entries: list[dict[str, Any]] = []
        skipped: list[str] = []
        for rel, target in targets:
            if target.is_file():
                if target.stat().st_size > MAX_FILE_BYTES:
                    skipped.append(rel)
                    entries.append({"path": rel, "status": "skipped", "reason": "too large"})
                    continue
                destination = files_dir / rel
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, destination)
                entries.append({"path": rel, "status": "saved"})
            else:
                # The run will create this file; remember which of its parent directories do not exist yet,
                # because those (and only those) are the run's to remove on rollback.
                new_dirs = [
                    str(parent.relative_to(ws))
                    for parent in target.parents
                    if parent != ws and ws in parent.parents and not parent.exists()
                ]
                entries.append({"path": rel, "status": "absent", "new_dirs": new_dirs})

        _write_manifest(
            step_dir / "manifest.json",
            {
                "run_id": run_id,
                "step": step,
                "workspace": str(ws),
                "at": datetime.now(UTC).isoformat(),
                "paths": entries,
                "skipped": skipped,
                "restored": False,
            },
        )
        return step

    def finish(self, run_id: str, step: int, workspace: Path) -> None:
        """After the write, record what each path in `step` now holds, so a later edit is noticed."""
        ws = Path(workspace).resolve()
        manifest_path = self._run_dir(run_id) / str(step) / "manifest.json"
        if not manifest_path.is_file():
            return
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        for entry in data["paths"]:
            entry["sha256"] = _current_sha(ws / entry["path"])
        _write_manifest(manifest_path, data)

    def steps(self, run_id: str) -> list[dict[str, Any]]:
        """The run's steps, oldest first."""
        run_dir = self._run_dir(run_id)
        found: list[dict[str, Any]] = []
        for number in self._step_numbers(run_dir):
            manifest_path = run_dir / str(number) / "manifest.json"
            if not manifest_path.is_file():
                continue
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            found.append(
                {
                    "step": data["step"],
                    "paths": [entry["path"] for entry in data["paths"]],
                    "at": data.get("at", ""),
                    "skipped": data.get("skipped", []),
                    "restored": data.get("restored", False),
                }
            )
        return found

    def workspace_of(self, run_id: str) -> Path | None:
        """The directory this run's snapshots were taken in, or None when none was recorded."""
        run_dir = self._run_dir(run_id)
        for number in self._step_numbers(run_dir):
            manifest_path = run_dir / str(number) / "manifest.json"
            if manifest_path.is_file():
                recorded = json.loads(manifest_path.read_text(encoding="utf-8")).get("workspace")
                if recorded:
                    return Path(recorded)
        return None

    def restore(
        self, run_id: str, workspace: Path, *, step: int | None = None, force: bool = False
    ) -> dict[str, Any]:
        """Undo steps from the newest down to `step` (default: all of them).

        A file the owner changed since the run left it is refused (with a diff) unless `force`.
        Returns {"restored": [...], "refused": [{"path", "reason", "diff"}], "skipped": [...]}.
        """
        run_dir = self._run_dir(run_id)
        ws = Path(workspace).resolve()
        recorded = self.workspace_of(run_id)
        if recorded is not None and recorded.resolve() != ws and not force:
            raise CheckpointError(
                f"this run's snapshots were taken in {recorded}, not {ws}; restore there, or pass force to override"
            )
        numbers = self._step_numbers(run_dir)
        floor = numbers[0] if step is None and numbers else (step or 0)
        restored: list[str] = []
        refused: list[dict[str, str]] = []
        skipped: list[str] = []

        for number in sorted((n for n in numbers if n >= floor), reverse=True):
            manifest_path = run_dir / str(number) / "manifest.json"
            if not manifest_path.is_file():
                continue
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            if data.get("restored"):
                continue
            refused_here = 0
            for entry in data["paths"]:
                rel = entry["path"]
                target = _safe_relative(ws, rel)
                if entry["status"] == "skipped":
                    skipped.append(rel)
                    continue
                snapshot = run_dir / str(number) / "files" / rel if entry["status"] == "saved" else None
                if snapshot is not None and not snapshot.is_file():
                    # The backup is gone. Removing the file would destroy what the owner had; refuse instead.
                    refused_here += 1
                    refused.append({"path": rel, "reason": "snapshot missing: cannot restore this file", "diff": ""})
                    continue
                goal = _sha256(snapshot) if snapshot is not None else ABSENT
                current = _current_sha(target)
                if current == goal:
                    continue  # already back where it was
                left = entry.get("sha256")
                if not force and (left is None or current != left):
                    refused_here += 1
                    if left is None:
                        reason = "the run did not finish recording this write, so later edits cannot be told apart"
                    else:
                        reason = "deleted since the run" if current == ABSENT else "modified since the run"
                    refused.append({"path": rel, "reason": reason, "diff": _diff(snapshot, target)})
                    continue
                if snapshot is None:
                    target.unlink(missing_ok=True)
                    for new_dir in entry.get("new_dirs", []):  # deepest first; only directories the run created
                        directory = ws / new_dir
                        if directory.is_dir() and not any(directory.iterdir()):
                            directory.rmdir()
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(snapshot, target)
                restored.append(rel)
            if refused_here == 0:
                data["restored"] = True
                _write_manifest(manifest_path, data)
        return {"restored": restored, "refused": refused, "skipped": skipped}

    def prune(self, *, older_than_days: float = 14.0, now: datetime | None = None) -> int:
        """Delete runs whose newest step is older than `older_than_days`; returns how many."""
        cutoff = (now or datetime.now(UTC)).timestamp() - older_than_days * 86400
        removed = 0
        if not self._root.is_dir():
            return 0
        for run_dir in sorted(self._root.iterdir()):
            if not run_dir.is_dir():
                continue
            newest = max(
                (
                    (run_dir / str(n) / "manifest.json").stat().st_mtime
                    for n in self._step_numbers(run_dir)
                    if (run_dir / str(n) / "manifest.json").is_file()
                ),
                default=0.0,
            )
            if newest < cutoff:
                shutil.rmtree(run_dir)
                removed += 1
        return removed
