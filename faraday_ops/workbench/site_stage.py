"""A site's staging branch: edits go on their own branch in their own folder, merged only after the owner sees them.

The staging copy is a git worktree (`.worktrees/conv-staging` on `faraday/conv-staging`, made by `convtree`), so the
folder the live site is served from is never switched or edited. Uncommitted work in the live folder is left out
of the copy. A merge needs the exact diff the owner was shown (named by its digest) and a yes. Nothing here
talks to a remote: pushing is not something this module can do.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from . import convtree

STAGING_ID = "staging"
STAGING_BRANCH = f"faraday/conv-{STAGING_ID}"
IDENTITY = ("-c", "user.name=Faraday", "-c", "user.email=faraday@localhost")
SHOWN = 200_000


class StageError(RuntimeError):
    """What went wrong, in words for the owner."""


def _wrap(call):
    try:
        return call()
    except convtree.Unavailable as exc:
        raise StageError(str(exc)) from exc


def _info(tree: convtree.Tree) -> dict[str, Any]:
    return {"branch": tree.branch, "path": str(tree.path), "base": tree.base}


def start(root: Path) -> dict[str, Any]:
    """The staging worktree, made on the first call and reused after. The live folder is not switched."""
    return _info(_wrap(lambda: convtree.open(Path(root), STAGING_ID, from_commit=True)))


def status(root: Path) -> dict[str, Any] | None:
    found = _wrap(lambda: convtree.state(Path(root), STAGING_ID))
    if found is None:
        return None
    return {**_info(found.tree), "changed": found.changed, "commits": found.commits}


def commit(root: Path, message: str = "Studio edit") -> str:
    """Commit what is in the staging folder to its branch; returns the commit, or '' when nothing changed."""
    found = _wrap(lambda: convtree.state(Path(root), STAGING_ID))
    if found is None:
        raise StageError("there is no staging branch yet")
    where = found.tree.path
    _wrap(lambda: convtree._git(where, "add", "-A", write=True))
    pending = convtree._git(where, "diff", "--cached", "--quiet")
    if pending.returncode == 0:
        return ""
    done = convtree._git(where, *IDENTITY, "commit", "-q", "-m", message[:200] or "Studio edit", write=True)
    if done.returncode != 0:
        raise StageError(f"git could not commit the edit: {done.stderr.strip()[-200:]}")
    return convtree._line(where, "rev-parse", "HEAD")


def diff(root: Path) -> dict[str, Any]:
    """What merging would change in the live branch, as committed on staging. Writes nothing."""
    found = _wrap(lambda: convtree.state(Path(root), STAGING_ID))
    if found is None:
        raise StageError("there is no staging branch yet")
    repo, branch = found.tree.repo, found.tree.branch
    span = f"HEAD...refs/heads/{branch}"
    names = convtree._git(repo, "diff", "--name-only", "--no-ext-diff", "--no-textconv", span)
    patch = convtree._git(repo, "diff", "--no-ext-diff", "--no-textconv", "--no-color", span)
    if names.returncode != 0 or patch.returncode != 0:
        raise StageError("git could not compare staging with the live branch")
    text = patch.stdout
    return {
        "branch": branch,
        "files": [name for name in names.stdout.splitlines() if name],
        "diff": text[:SHOWN] + ("\n... the rest is not shown, and would be merged too\n" if len(text) > SHOWN else ""),
        "digest": hashlib.sha256(text.encode()).hexdigest(),
        "uncommitted": found.changed,
    }


def merge(root: Path, digest: str, *, confirmed: bool) -> dict[str, Any]:
    """Merge staging into the branch the live folder is on: only the diff that was shown, only after a yes."""
    if confirmed is not True:
        return {"ok": False, "reason": "Confirm the merge first; nothing was changed."}
    shown = diff(root)
    if shown["uncommitted"]:
        commit(root, "Studio edit")
        shown = diff(root)
    if digest != shown["digest"]:
        return {"ok": False, "reason": "The staging branch has changed since you looked at it. Look at the diff again."}
    if not shown["files"]:
        return {"ok": False, "reason": "There is nothing to merge."}
    repo = Path(root)
    done = convtree._git(repo, *IDENTITY, "merge", "--no-ff", "--no-edit", "-m", "Merge staging edits", f"refs/heads/{shown['branch']}", write=True, timeout=60.0)
    if done.returncode != 0:
        convtree._git(repo, "merge", "--abort", write=True)
        return {"ok": False, "reason": f"git could not merge it, so nothing was changed: {done.stderr.strip()[-300:] or done.stdout.strip()[-300:]}"}
    landed = convtree._line(repo, "rev-parse", "HEAD")
    discard(root)  # its work is in the live branch now; the next edit starts from the merged site
    return {"ok": True, "merged": shown["files"], "commit": landed, "pushed": False}


def discard(root: Path) -> None:
    """Remove the staging folder and its branch; the live folder is untouched."""
    found = _wrap(lambda: convtree.state(Path(root), STAGING_ID))
    if found is None:
        return
    repo, where, branch = found.tree.repo, found.tree.path, found.tree.branch
    done = convtree._git(repo, "worktree", "remove", "--force", str(where), write=True, timeout=120.0)
    if done.returncode != 0:
        raise StageError(f"git could not remove the staging folder: {done.stderr.strip()[-200:]}")
    convtree._git(repo, "branch", "-D", branch, write=True)
    convtree._git(repo, "update-ref", "-d", f"refs/faraday/base/{branch}", write=True)
