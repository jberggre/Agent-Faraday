"""Per-worker worktrees, scoped commits, boss merge, and autopilot hourly cap."""
from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class WorkerWorktree:
    ident: str
    branch: str
    path: Path
    base_branch: str
    base_commit: str


@dataclass(frozen=True)
class MergeResult:
    merged: bool
    reason: str
    commit: str = ""
    detail: str = ""
    conflict: bool = False
    needs_owner_id: str = ""


class DismissBlockedError(RuntimeError):
    """Raised when a worker worktree cannot be dismissed (dirty or unmerged)."""


def dismiss_worker_worktree(
    repo: Path,
    worker: WorkerWorktree,
    *,
    trash_dir: Path | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Dismiss a worker worktree after safety checks.

    * Dirty working tree → raises ``DismissBlockedError``.
    * Unmerged commits on the branch → raises ``DismissBlockedError``.
    * Clean merge → records in Trash, removes worktree and branch (never -D),
      returns success dict.
    """
    # 1. Check for uncommitted changes.
    dirty = snapshot_dirty_paths(worker.path)
    if dirty is None:
        raise DismissBlockedError(
            "git status failed on worktree; cannot verify clean state."
        )
    if dirty:
        raise DismissBlockedError(
            "Worker worktree has uncommitted changes; commit or merge before dismissing."
        )

    # 2. Check that the branch is merged into base.
    merge_check = _git(repo, "merge-base", "--is-ancestor", worker.branch, worker.base_branch)
    if merge_check.returncode != 0:
        raise DismissBlockedError(
            "Worker branch has unmerged commits; merge into base branch before dismissing."
        )

    # 3. Create Trash record.
    data_dir = _data_dir_for(cfg or {})
    tdir = Path(trash_dir) if trash_dir is not None else (data_dir / "worker_trash")
    tdir.mkdir(parents=True, exist_ok=True)

    now_ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    slug = re.sub(r"[^a-z0-9]+", "-", worker.ident.lower()).strip("-")
    record_name = f"{slug}-{now_ts}.json"
    record_path = tdir / record_name

    record = {
        "ident": worker.ident,
        "branch": worker.branch,
        "base_branch": worker.base_branch,
        "dismissed_at": datetime.now(UTC).isoformat(),
    }
    handle, tmp_path = tempfile.mkstemp(
        prefix=record_name + ".", suffix=".tmp", dir=str(tdir)
    )
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as f:
            json.dump(record, f, sort_keys=True)
        os.replace(tmp_path, str(record_path))
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)
        raise

    # 4. Remove worktree and branch (NEVER -D).
    wt_res = _git(repo, "worktree", "remove", str(worker.path))
    if wt_res.returncode != 0:
        raise DismissBlockedError(
            f"git worktree remove failed: {wt_res.stderr.strip()}"
        )
    br_res = _git(repo, "branch", "-d", worker.branch)
    if br_res.returncode != 0:
        raise DismissBlockedError(
            f"git branch -d failed: {br_res.stderr.strip()}"
        )

    return {
        "dismissed": True,
        "branch": worker.branch,
        "trash_path": str(record_path),
    }


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        timeout=120,
    )


def snapshot_dirty_paths(workspace: Path) -> set[str] | None:
    """Run ``git -C <workspace> status --porcelain`` and return relative dirty/untracked paths.

    Returns ``None`` when git status itself fails (unknown state → caller must refuse).
    """
    res = _git(workspace, "status", "--porcelain")
    if res.returncode != 0:
        return None
    if not res.stdout:
        return set()
    paths: set[str] = set()
    for line in res.stdout.splitlines():
        if len(line) < 4:
            continue
        # Porcelain v1 is always "XY <path>" (or "XY <old> -> <new>").
        raw_path = line[3:].strip()
        if " -> " in raw_path:
            raw_path = raw_path.split(" -> ", 1)[1].strip()
        if len(raw_path) >= 2 and raw_path[0] == '"' and raw_path[-1] == '"':
            raw_path = raw_path[1:-1]
        if raw_path:
            paths.add(raw_path)
    return paths


def set_aside(workspace: Path, ident: str, baseline: set[str]) -> str:
    """Stash the paths that are dirty now but were not dirty in *baseline*.

    Returns the stash message (e.g. ``"plan A1 leftovers 14:30"``) when a stash
    was created, or ``""`` when there was nothing to stash or the stash failed.
    """
    current = snapshot_dirty_paths(workspace)
    if current is None:
        return ""
    new_paths = sorted(current - baseline)
    if not new_paths:
        return ""
    from datetime import datetime
    stamp = datetime.now().strftime("%H:%M")
    message = f"plan {ident} leftovers {stamp}"
    res = _git(workspace, "stash", "push", "--include-untracked", "-m", message, "--", *new_paths)
    if res.returncode != 0:
        return ""
    return message


def scoped_git_commit(
    workspace: Path,
    title: str,
    *,
    allowed_paths: Sequence[str] | None = None,
    baseline_status: set[str] | None = None,
) -> str:
    """Stage only the relevant files and commit.

    * If ``allowed_paths`` is provided (not None): stages ONLY those paths.
    * Else if ``baseline_status`` is provided: computes current dirty set,
      subtracts baseline, stages only what changed.
    * Else: stages everything dirty.

    Returns the short SHA on success, or ``""`` when there is nothing to commit.
    """
    workspace = Path(workspace)

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return _git(workspace, *args)

    # Determine which paths to stage
    if allowed_paths is not None:
        staged: list[str] = []
        for p in allowed_paths:
            staged.append(p)
    elif baseline_status is not None:
        current = snapshot_dirty_paths(workspace)
        if current is None:
            raise RuntimeError(
                "git status failed on workspace; cannot determine dirty paths."
            )
        touched = sorted(current - baseline_status)
        if not touched:
            return ""
        staged = touched
    else:
        current = snapshot_dirty_paths(workspace)
        if current is None:
            raise RuntimeError(
                "git status failed on workspace; cannot determine dirty paths."
            )
        if not current:
            return ""
        staged = sorted(current)

    # Stage the selected paths
    add_res = git("add", "--", *staged)
    if add_res.returncode != 0:
        raise RuntimeError(
            "git add failed: " + (add_res.stderr or add_res.stdout).strip()
        )

    # If nothing is actually staged after the add, bail out
    if git("diff", "--cached", "--quiet").returncode == 0:
        return ""

    commit_res = git("commit", "-q", "-m", title, "--", *staged)
    if commit_res.returncode != 0:
        raise RuntimeError(
            "git commit failed: " + (commit_res.stderr or commit_res.stdout).strip()
        )
    return git("rev-parse", "--short", "HEAD").stdout.strip()


def create_worker_worktree(
    repo: Path,
    ident: str,
    *,
    base_branch: str | None = None,
    worktrees_root: Path | None = None,
) -> WorkerWorktree:
    """Create a dedicated git worktree for one worker step."""
    repo = Path(repo)

    # Resolve base branch and commit
    if base_branch is None:
        res = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
        base_branch = res.stdout.strip() or "main"
    base_commit_res = _git(repo, "rev-parse", "HEAD")
    base_commit = base_commit_res.stdout.strip()

    # Build branch name: faraday/worker-<slug>
    slug = re.sub(r"[^a-z0-9]+", "-", ident.lower()).strip("-")
    branch = f"faraday/worker-{slug}"

    root = worktrees_root or (repo.parent / ".faraday-workers")
    root.mkdir(parents=True, exist_ok=True)

    # Ensure uniqueness of branch name
    candidate_branch = branch
    suffix = 0
    while True:
        check = _git(repo, "rev-parse", "--verify", candidate_branch)
        if check.returncode != 0:
            break
        suffix += 1
        candidate_branch = f"{branch}-{suffix}"

    path = root / f"worker-{ident.lower().replace(' ', '-')}-{suffix or 0}"
    # Make path unique too
    while path.exists():
        suffix += 1
        path = root / f"worker-{ident.lower().replace(' ', '-')}-{suffix}"

    res = _git(repo, "worktree", "add", "-b", candidate_branch, str(path), base_commit)
    if res.returncode != 0:
        raise RuntimeError(
            f"git worktree add failed: {res.stderr or res.stdout}"
        )

    return WorkerWorktree(
        ident=ident,
        branch=candidate_branch,
        path=path,
        base_branch=base_branch,
        base_commit=base_commit,
    )


def boss_merge_worker(
    repo: Path,
    worker: WorkerWorktree,
    *,
    verify: Callable[[Path], tuple[bool, str]] | None = None,
    cfg: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> MergeResult:
    """Merge a worker worktree back into the main repo."""
    repo = Path(repo)

    # Verification step
    if verify is not None:
        ok, detail = verify(worker.path)
        if not ok:
            return MergeResult(
                merged=False,
                reason="verification_failed",
                detail=detail,
                conflict=False,
            )

    merge_res = _git(repo, "merge", "--no-ff", "--no-edit", worker.branch)
    if merge_res.returncode != 0:
        # Abort immediately so repo stays clean
        _git(repo, "merge", "--abort")
        detail_msg = (merge_res.stderr or merge_res.stdout).strip()

        needs_owner_id = ""
        if cfg is not None:
            from . import needs_owner as no_mod

            rec = no_mod.record(
                cfg,
                kind="merge_conflict",
                title=f"Merge conflict on {worker.ident}",
                detail=detail_msg[:2000],
            )
            item = rec.get("item")
            if item and isinstance(item, dict):
                needs_owner_id = str(item.get("id", ""))

        return MergeResult(
            merged=False,
            reason="merge_conflict",
            detail=detail_msg,
            conflict=True,
            needs_owner_id=needs_owner_id,
        )

    short_sha = _git(repo, "rev-parse", "--short", "HEAD").stdout.strip()
    return MergeResult(merged=True, reason="merged", commit=short_sha)


def _data_dir_for(cfg: dict[str, Any]) -> Path:
    """Resolve the data directory for a config dict."""
    paths_cfg = cfg.get("paths") or {}
    if isinstance(paths_cfg, dict):
        dd = paths_cfg.get("data_dir")
        if dd:
            return Path(dd).expanduser()
    dd = cfg.get("data_dir")
    if dd:
        return Path(dd).expanduser()
    from . import config as config_mod

    return config_mod.data_dir(cfg)


def _load_autopilot_runs(data_dir: Path) -> list[float]:
    """Load recorded run timestamps from the autopilot runs file."""
    path = data_dir / "plan_autopilot_runs.json"
    if not path.exists():
        return []
    try:
        text = path.read_text(encoding="utf-8").strip()
        if not text:
            return []
        return json.loads(text)
    except (json.JSONDecodeError, OSError):
        return []


def _save_autopilot_runs(data_dir: Path, timestamps: list[float]) -> None:
    """Atomically save recorded run timestamps."""
    path = data_dir / "plan_autopilot_runs.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, tmp_path = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as f:
            json.dump(timestamps, f)
        os.replace(tmp_path, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)
        raise


def can_start_worker_run(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    owner_approved: bool = False,
) -> tuple[bool, str]:
    """Check whether a worker run may start.

    Returns ``(True, reason)`` when allowed, ``(False, reason)`` otherwise.
    """
    plan_cfg = cfg.get("plan") or {}
    worker_mode = plan_cfg.get("worker_mode", "ask")
    hourly_cap = int(plan_cfg.get("autopilot_hourly_cap", 20))

    if worker_mode == "ask":
        if not owner_approved:
            return (False, "Ask-first mode requires owner approval before starting worker runs.")
        return (True, "owner_approved")

    # autopilot mode
    data_dir = _data_dir_for(cfg)
    timestamps = _load_autopilot_runs(data_dir)
    now_ts = now or datetime.now(UTC)
    cutoff = now_ts - timedelta(minutes=60)
    recent = [t for t in timestamps if t > cutoff.timestamp()]
    if len(recent) >= hourly_cap:
        return (False, f"Autopilot hourly cap ({hourly_cap}/hour) reached.")
    return (True, "autopilot")


def record_worker_run(
    cfg: dict[str, Any],
    *,
    ident: str,
    now: datetime | None = None,
) -> int:
    """Record a worker run timestamp. Returns the new count of recent runs."""
    data_dir = _data_dir_for(cfg)
    timestamps = _load_autopilot_runs(data_dir)
    now_ts = now or datetime.now(UTC)
    cutoff = now_ts - timedelta(minutes=60)
    recent = [t for t in timestamps if t > cutoff.timestamp()]
    recent.append(now_ts.timestamp())
    _save_autopilot_runs(data_dir, recent)
    return len(recent)
