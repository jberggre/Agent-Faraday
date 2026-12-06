"""G3 branch panel — a read-only view of one repo's state, scoped commits, merge and push.

Built strictly on ``faraday_ops.workbench.gitsafe.run_git`` (never force-pushes;
push stays explicit and asks first!).
"""

from __future__ import annotations

import re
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

    Refuses empty ``paths`` or empty ``message``.  Rejects pathspec magic
    (``:``), absolute paths and ``...`` in every element of *paths*.
    Returns ``{"ok": True, "commit": short_sha}`` where *short_sha* is
    exactly seven hex characters from ``git rev-parse --short=7 HEAD``.
    """
    repo = Path(repo)
    if not paths:
        raise ValueError("paths must be non-empty")
    if not message.strip():
        raise ValueError("message must be non-empty")

    # Validate every path element before reaching git.
    for p in paths:
        if p.startswith("/"):
            raise ValueError(f"absolute paths are not allowed: {p!r}")
        if ":" in p:
            raise ValueError(f"pathspec magic is not allowed: {p!r}")
        if "..." in p:
            raise ValueError(f"pathspec ellipsis is not allowed: {p!r}")
        # Reject glob characters — they are pathspec patterns, not literal paths.
        if any(c in p for c in ("*", "?", "[")):
            raise ValueError(f"glob patterns are not allowed: {p!r}")

    # Stage ONLY the requested paths (not everything in the index).
    add_out = gitsafe.run_git(repo, "add", "--", *paths, write=True)
    if add_out.returncode != 0:
        raise RuntimeError(
            (add_out.stderr or add_out.stdout or "git add failed").strip()
        )

    # Commit only the paths we just staged — pre-staged unrelated files stay out.
    commit_out = gitsafe.run_git(
        repo, "commit", "-m", message, "--", *paths, write=True
    )
    if commit_out.returncode != 0:
        raise RuntimeError(
            (commit_out.stderr or commit_out.stdout or "commit failed").strip()
        )

    # Read the short SHA from HEAD so it is always correct.
    rev = gitsafe.run_git(repo, "rev-parse", "--short=7", "HEAD")
    if rev.returncode != 0:
        raise RuntimeError(
            (rev.stderr or rev.stdout or "rev-parse failed").strip()
        )

    short_sha = rev.stdout.strip()[:7]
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

    # Validate refs before they reach git — prevents -f, --abort, etc.
    target_branch = _check_ref(target_branch)
    source_branch = _check_ref(source_branch)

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


def _check_ref(value: str) -> str:
    """Validate a git ref (branch, remote, tag) so it cannot be interpreted as an option.

    Rejects values that start with ``-`` or contain characters outside the allowed set.
    Returns *value* unchanged when valid.
    """
    if value.startswith("-") or (value and not re.fullmatch(r"[A-Za-z0-9._/-]+", value)):
        raise ValueError(f"invalid ref: {value!r}")
    return value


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

    # Validate refs before they reach git — prevents --mirror, --delete, etc.
    remote = _check_ref(remote)
    branch = _check_ref(branch)

    push_out = gitsafe.run_git(repo, "push", remote, branch, write=True)
    if push_out.returncode != 0:
        raise RuntimeError(
            (push_out.stderr or push_out.stdout or "push failed").strip()
        )

    return {"ok": True, "pushed": True}
