"""G3 branch panel — a read-only view of one repo's state, scoped commits, merge and push.

Built strictly on ``faraday_ops.workbench.gitsafe.run_git`` (never force-pushes;
push stays explicit and asks first!).
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import gitsafe


def branch_summary(repo: Path) -> dict[str, Any]:
    """Return a summary of the current branch state via ``gitsafe.run_git``.

    Returns ``{"branch", "ahead", "behind", "dirty_files", "clean"}``.
    Parses porcelain v1 strictly with ``line[3:]`` (never strip letters off filenames).
    """
    repo = Path(repo)

    # Current branch name
    out = gitsafe.run_git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    branch = out.stdout.strip() if out.returncode == 0 else ""

    # Ahead / behind counts (porcelain v1: two-digit hex count prefix)
    ahead_behind: dict[str, int] = {"ahead": 0, "behind": 0}
    try:
        main_exists = gitsafe.run_git(repo, "rev-parse", "--verify", "main").returncode == 0
    except (OSError, ValueError):
        main_exists = False

    if main_exists:
        ab_out = gitsafe.run_git(
            repo, "rev-list", "--left-right", "--count", "HEAD...main"
        )
        if ab_out.returncode == 0 and ab_out.stdout.strip():
            parts = ab_out.stdout.strip().split()
            if len(parts) == 2:
                ahead_behind["ahead"] = int(parts[0])
                ahead_behind["behind"] = int(parts[1])

    # Dirty files via porcelain v1 status output
    dirty_files: list[str] = []
    status_out = gitsafe.run_git(repo, "status", "--porcelain")
    if status_out.returncode == 0 and status_out.stdout.strip():
        for line in status_out.stdout.splitlines():
            # Porcelain v1 format: "XY filename" where XY is two-letter status code
            dirty_files.append(line[3:])

    return {
        "branch": branch,
        "ahead": ahead_behind["ahead"],
        "behind": ahead_behind["behind"],
        "dirty_files": dirty_files,
        "clean": len(dirty_files) == 0,
    }


def commit_scoped(
    repo: Path, message: str, *, paths: Sequence[str]
) -> dict[str, Any]:
    """Stage ONLY *paths* and commit with *message*.

    Refuses empty ``paths`` or empty ``message``.
    Returns ``{"ok": True, "commit": short_sha}``.
    """
    repo = Path(repo)
    if not paths:
        raise ValueError("paths must be non-empty")
    if not message.strip():
        raise ValueError("message must be non-empty")

    # Stage only the requested paths
    gitsafe.run_git(repo, "add", "--", *paths, write=True)

    # Commit
    commit_out = gitsafe.run_git(repo, "commit", "-m", message, write=True)
    if commit_out.returncode != 0:
        raise RuntimeError(
            (commit_out.stderr or commit_out.stdout or "commit failed").strip()
        )

    short_sha = commit_out.stdout.strip()[:7]
    return {"ok": True, "commit": short_sha}


def merge_into_main(
    repo: Path, source_branch: str, *, target_branch: str = "main"
) -> dict[str, Any]:
    """Merge *source_branch* into *target_branch* via ``gitsafe.run_git``.

    Checks out ``target_branch``, runs ``merge --no-ff --no-edit <source_branch>``.
    On conflict runs ``merge --abort`` and returns ``{"ok": False, "conflict": True}``.
    Returns ``{"ok": True, "merged": True}``.
    """
    repo = Path(repo)

    # Checkout target branch
    co_out = gitsafe.run_git(repo, "checkout", target_branch, write=True)
    if co_out.returncode != 0:
        raise RuntimeError(
            (co_out.stderr or co_out.stdout or f"checkout {target_branch} failed").strip()
        )

    # Merge
    merge_out = gitsafe.run_git(
        repo, "merge", "--no-ff", "--no-edit", source_branch, write=True
    )
    if merge_out.returncode != 0:
        # Conflict — abort and report
        gitsafe.run_git(repo, "merge", "--abort", write=True)
        return {"ok": False, "conflict": True}

    return {"ok": True, "merged": True}


def push_branch(
    repo: Path,
    *,
    remote: str = "origin",
    branch: str = "",
    confirmed: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Push *branch* to *remote* via ``gitsafe.run_git``.

    **ALWAYS** refuses ``force=True`` with ``ValueError("Force-push is never allowed.")``!
    Refuses ``confirmed=False`` with ``ValueError("Push requires explicit owner confirmation.")``!
    Calls ``gitsafe.run_git(repo, "push", remote, branch)`` when ``confirmed=True``.
    """
    repo = Path(repo)

    if force:
        raise ValueError("Force-push is never allowed.")
    if not confirmed:
        raise ValueError("Push requires explicit owner confirmation.")

    push_out = gitsafe.run_git(repo, "push", remote, branch, write=True)
    if push_out.returncode != 0:
        raise RuntimeError(
            (push_out.stderr or push_out.stdout or "push failed").strip()
        )

    return {"ok": True, "pushed": True}
