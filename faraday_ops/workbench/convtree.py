"""A git worktree of its own for a conversation, so two can work on one project at once.

`<project>/.worktrees/conv-<session>` on branch `faraday/conv-<session>`, started from the last
commit. Nothing uncommitted is ever copied, stashed, hidden or removed. `Unavailable` carries a
sentence for the owner; the caller keeps working in the project folder itself.

A command a model runs can write inside `.worktrees` of a project it works in directly, so a folder
already in place is used only when git's own record and the folder's `.git` file both say it is the
worktree made here.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import gitsafe

PARENT = ".worktrees"
EXCLUDE = f"/{PARENT}/"
_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}")
CHECKOUT_S = 120.0  # a large project takes a while to check out
# Made again by the next run, so never carried into the project and no reason to keep a copy.
CACHES = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", "node_modules"})
SHOWN = 200_000  # characters of a difference shown; all of it is brought


class Unavailable(RuntimeError):
    """Why this conversation cannot have a worktree, in words for the owner."""


class Uncommitted(Unavailable):
    """The owner can choose: leave uncommitted work out, or work in the project folder."""


@dataclass(frozen=True)
class Tree:
    repo: Path
    path: Path
    branch: str
    base: str  # the commit the conversation started from


@dataclass(frozen=True)
class State:
    tree: Tree
    changed: int  # files edited or added and not committed
    commits: int  # commits made since the base


@dataclass(frozen=True)
class Offer:
    tree: Tree
    files: list[str]  # what would change in the project, relative to it
    diff: str
    cut: bool  # the difference is longer than what is shown
    digest: str  # names exactly this difference


def _git(
    where: Path, *args: str, write: bool = False, timeout: float = 20.0
) -> subprocess.CompletedProcess[str]:
    argv = ["git", *gitsafe.SAFE_OPTIONS, "-C", str(where), *args]
    try:
        return gitsafe.run(argv, where, timeout=timeout, write=write)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Unavailable(f"git could not be run here ({type(exc).__name__})") from exc


def _line(where: Path, *args: str) -> str:
    """One line of git output, or '' when git says no."""
    done = _git(where, *args)
    return done.stdout.strip() if done.returncode == 0 else ""


def _where(repo: Path, session_id: str) -> tuple[Path, Path, str]:
    if not _ID.fullmatch(session_id or ""):
        raise Unavailable("this conversation's id cannot be used as a folder name")
    root = Path(repo).resolve()
    if not _line(root, "rev-parse", "--is-inside-work-tree"):
        raise Unavailable("this folder is not a git project")
    top = _line(root, "rev-parse", "--show-toplevel")
    if not top or Path(top).resolve() != root:
        raise Unavailable("this is not the top folder of its git project")
    dotgit = root / ".git"
    if dotgit.is_symlink() or not dotgit.is_dir():
        raise Unavailable("this folder is already a git worktree")
    return root, root / PARENT / f"conv-{session_id}", f"faraday/conv-{session_id}"


def place(project: Path, session_id: str) -> Path:
    """Where the worktree would be. Nothing is checked or made."""
    return Path(project) / PARENT / f"conv-{session_id}"


def _record(root: Path, path: Path) -> dict[str, str] | None:
    """What git says about the worktree at exactly `path`."""
    done = _git(root, "worktree", "list", "--porcelain", "-z")
    if done.returncode != 0:
        raise Unavailable("git could not list this project's worktrees")
    for block in done.stdout.split("\0\0"):
        fields = dict(
            (line.split(" ", 1) + [""])[:2] for line in block.split("\0") if line
        )
        if fields.get("worktree") == str(path):
            return fields
    return None


def _ours(root: Path, path: Path) -> bool:
    """`path` is a real folder whose `.git` file and git's record name each other."""
    if path.is_symlink() or not path.is_dir() or path.resolve() != path:
        return False
    dotgit = path / ".git"
    if dotgit.is_symlink() or not dotgit.is_file():
        return False
    with contextlib.suppress(OSError, ValueError):  # ValueError: not text, or a null byte in a path
        text = dotgit.read_text(encoding="utf-8").strip()
        if not text.startswith("gitdir: "):
            return False
        gitdir = (path / text[len("gitdir: "):]).resolve()
        back = (gitdir / "gitdir").read_text(encoding="utf-8").strip()
        return (
            gitdir.parent == root / ".git" / "worktrees"
            and Path(back).resolve() == dotgit
            and _record(root, path) is not None
        )
    return False


def made_here(project: Path, entry: Path) -> bool:
    """`entry` is the `.git` file of a worktree made here, which no sandboxed command can forge.

    Git's record of it is in the project's `.git`, and that is read-only in the sandbox.
    """
    path = entry.parent
    if entry.name != ".git" or path.parent != project / PARENT or not path.name.startswith("conv-"):
        return False
    try:
        return _ours(project, path)
    except Unavailable:
        return False


def _check_parent(root: Path) -> None:
    parent = root / PARENT
    if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
        raise Unavailable(f"{PARENT} in this project is a link or a file, so it is not used")


def _existing(root: Path, path: Path, branch: str) -> Tree | None:
    """The worktree already in place, or None. Anything else in its place is refused."""
    _check_parent(root)
    if not path.is_symlink() and not path.exists():
        return None
    if not _ours(root, path):
        raise Unavailable(f"{PARENT}/{path.name} is in the way and is not a worktree Faraday made")
    record = _record(root, path) or {}
    if record.get("branch") != f"refs/heads/{branch}":
        raise Unavailable(f"{PARENT}/{path.name} is on another branch now, so it is not used")
    return Tree(root, path, branch, _base(root, branch))


def _base(root: Path, branch: str) -> str:
    return _line(root, "rev-parse", "--verify", "--quiet", f"refs/faraday/base/{branch}^{{commit}}")


def _exclude(root: Path) -> None:
    info = root / ".git" / "info"
    target = info / "exclude"
    if info.is_symlink() or target.is_symlink() or (target.exists() and not target.is_file()):
        raise Unavailable("git's exclude file for this project is a link, so it is not written")
    try:
        text = target.read_text(encoding="utf-8") if target.exists() else ""
        if EXCLUDE in text.splitlines():
            return
        info.mkdir(exist_ok=True)
        fd = os.open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(("" if not text or text.endswith("\n") else "\n") + EXCLUDE + "\n")
    except (OSError, UnicodeDecodeError) as exc:
        raise Unavailable("git's exclude file for this project could not be written") from exc


def _entries(where: Path, *extra: str) -> list[str]:
    done = _git(where, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all", *extra)
    if done.returncode != 0:
        raise Unavailable("git could not read what has changed here")
    return [entry for entry in done.stdout.split("\0") if entry]


def _cache(entry: str) -> bool:
    """An untracked or ignored status entry inside a folder that only holds caches."""
    return entry[:2] in ("??", "!!") and not CACHES.isdisjoint(Path(entry[3:]).parts)


def _check_contents(root: Path) -> None:
    if _line(root, "ls-tree", "--name-only", "HEAD", "--", ".gitmodules"):
        raise Unavailable("this project uses submodules, which a worktree would leave empty")
    tracked = _git(root, "grep", "-l", "-E", "filter *=", "HEAD", "--", ".gitattributes", "**/.gitattributes")
    if tracked.returncode not in (0, 1):
        raise Unavailable("git could not read this project's attributes")
    local = root / ".git" / "info" / "attributes"
    text = ""
    with contextlib.suppress(OSError):
        text = local.read_text(encoding="utf-8", errors="replace")
    if tracked.returncode == 0 or "filter=" in text:
        raise Unavailable("this project runs its files through a filter (such as Git LFS), which Faraday does not run")


def open(repo: Path, session_id: str, *, from_commit: bool = False) -> Tree:
    """This conversation's worktree, made on the first call and reused after.

    `from_commit=True` is the owner's choice to leave uncommitted work out.
    """
    root, path, branch = _where(repo, session_id)
    tree = _existing(root, path, branch)
    if tree is not None:
        return tree
    head = _line(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    if not head:
        raise Unavailable("this git project has no commit yet")
    _check_contents(root)
    _exclude(root)
    changed = len(_entries(root))
    kept = bool(_line(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"))
    if changed and not kept and not from_commit:
        noun = "change" if changed == 1 else "changes"
        raise Uncommitted(f"this project has {changed} uncommitted {noun}, which a copy would leave out")
    record = _record(root, path)
    if record is not None:  # the folder is gone but git still lists it
        done = _git(root, "worktree", "prune", write=True)
        if done.returncode != 0:
            raise Unavailable("git could not clear a worktree that no longer exists")
    (root / PARENT).mkdir(exist_ok=True)
    _check_parent(root)
    how = [str(path), branch] if kept else ["-b", branch, str(path), head]
    done = _git(root, "worktree", "add", "--quiet", *how, write=True, timeout=CHECKOUT_S)
    if done.returncode != 0:
        raise Unavailable(f"git could not make the worktree: {done.stderr.strip()[-200:]}")
    if not kept:
        _git(root, "update-ref", f"refs/faraday/base/{branch}", head, write=True)
    if not _ours(root, path):
        raise Unavailable("the worktree git made is not where it should be")
    return Tree(root, path, branch, _base(root, branch))


def state(repo: Path, session_id: str) -> State | None:
    """What is in this conversation's worktree, or None when it has none."""
    root, path, branch = _where(repo, session_id)
    tree = _existing(root, path, branch)
    if tree is None:
        return None
    commits = _line(root, "rev-list", "--count", f"{tree.base}..refs/heads/{branch}") if tree.base else ""
    return State(tree, changed=sum(not _cache(e) for e in _entries(path)), commits=int(commits or 0))


def _raw(where: Path, *args: str, env: dict[str, str] | None = None, data: bytes = b"") -> bytes:
    """Bytes in, bytes out: a difference must not pass through a text encoding."""
    argv = ["git", *gitsafe.SAFE_OPTIONS, "-C", str(where), *args]
    try:
        done = subprocess.run(
            argv, input=data, capture_output=True, timeout=CHECKOUT_S, check=False,
            env={**gitsafe.environment(where), **(env or {})},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise Unavailable(f"git could not be run here ({type(exc).__name__})") from exc
    if done.returncode != 0:
        raise Unavailable(done.stderr.decode("utf-8", "replace").strip()[-400:] or f"git {args[0]} failed")
    return done.stdout


def _ref(root: Path, name: str, value: str) -> None:
    done = _git(root, "update-ref", name, value, write=True)
    if done.returncode != 0:
        raise Unavailable("git could not record what was brought")


def _mark(tree: Tree) -> str:
    """The contents of the copy as they were last brought into the project."""
    return f"refs/faraday/brought/{tree.branch}"


def _has_mark(tree: Tree) -> bool:
    return bool(_line(tree.repo, "rev-parse", "--verify", "--quiet", _mark(tree)))


def _snapshot(tree: Tree) -> str:
    """The copy's contents as a git tree, through an index of our own: the copy's index is not touched."""
    name = os.fsdecode(_raw(tree.path, "rev-parse", "--absolute-git-dir").rstrip(b"\n"))
    with tempfile.TemporaryDirectory(prefix="faraday-index-") as folder:
        index = Path(folder) / "index"
        with contextlib.suppress(FileNotFoundError):
            # With its time: git trusts an entry only when the index is newer than the file.
            shutil.copy2(Path(name) / "index", index)
        env = {"GIT_INDEX_FILE": str(index)}
        _raw(tree.path, "add", "-u", "--", ".", env=env)
        new = [e[3:] for e in _entries(tree.path) if e.startswith("?? ") and not _cache(e)]
        if new:
            names = b"\0".join(os.fsencode(f":(literal){name}") for name in new)
            _raw(tree.path, "add", "--pathspec-from-file=-", "--pathspec-file-nul", env=env, data=names)
        value = _raw(tree.path, "write-tree", env=env).decode().strip()
    for entry in _raw(tree.path, "ls-tree", "-r", "-z", value).split(b"\0"):
        if entry.startswith(b"160000 "):
            raise Unavailable(f"{os.fsdecode(entry.split(b'\t', 1)[1])} in the copy is a git project of its own")
    return value


def _offer(tree: Tree) -> tuple[Offer, bytes, str]:
    since = _mark(tree) if _has_mark(tree) else tree.base
    if not since:
        raise Unavailable("the commit this conversation started from is not recorded")
    now = _snapshot(tree)
    how = ["diff-tree", "-r", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color"]
    files = [os.fsdecode(n) for n in _raw(tree.repo, *how, "--name-only", "-z", since, now).split(b"\0") if n]
    patch = _raw(
        tree.repo, *how, "-p", "--binary", "--full-index", "--src-prefix=a/", "--dst-prefix=b/", since, now
    )
    text = patch.decode("utf-8", "replace")
    cut = len(text) > SHOWN
    shown = text[:SHOWN] + "\n… the rest is not shown, and would be brought too\n" if cut else text
    return Offer(tree, sorted(files), shown, cut, hashlib.sha256(patch).hexdigest()), patch, now


def _tree(repo: Path, session_id: str) -> Tree:
    root, path, branch = _where(repo, session_id)
    tree = _existing(root, path, branch)
    if tree is None:
        raise Unavailable("this conversation has no worktree")
    return tree


def offer(repo: Path, session_id: str) -> Offer:
    """What bringing this conversation's work into the project would change. Writes no file."""
    return _offer(_tree(repo, session_id))[0]


def bring(repo: Path, session_id: str, digest: str) -> Offer:
    """Put the work in the project as ordinary, uncommitted edits: all of it or none.

    `digest` is the offer the owner saw; anything else is refused, and so is a file the owner has edited.
    """
    tree = _tree(repo, session_id)
    found, patch, now = _offer(tree)
    if digest != found.digest:
        raise Unavailable("the work has changed since it was shown; look at it again")
    if not found.files:
        raise Unavailable("there is nothing to bring")
    mine = {entry[3:] for entry in _entries(tree.repo)}
    both = [name for name in found.files if name in mine]
    if both:
        raise Unavailable(f"you have uncommitted edits in {', '.join(both[:5])}; commit or undo them first")
    how = ["apply", "--whitespace=nowarn", "--no-unidiff-zero"]
    try:
        _raw(tree.repo, *how, "--check", "-", data=patch)
        _raw(tree.repo, *how, "-", data=patch)
    except Unavailable as exc:
        raise Unavailable(f"it does not fit your project as it is now, so nothing was changed: {exc}") from exc
    _ref(tree.repo, _mark(tree), now)
    return found


def drop(repo: Path, session_id: str) -> Tree:
    """Remove the folder and keep the branch. Refuses while anything in it is neither committed nor brought."""
    now = state(repo, session_id)
    if now is None:
        raise Unavailable("this conversation has no worktree")
    brought = bool(now.changed) and _has_mark(now.tree) and not _offer(now.tree)[0].files
    if now.changed and not brought:
        raise Unavailable(f"{now.changed} uncommitted change(s) in it would be lost")
    ignored = [entry for entry in _entries(now.tree.path, "--ignored=matching") if entry.startswith("!!") and not _cache(entry)]
    if ignored:
        raise Unavailable(f"{len(ignored)} ignored file(s) in it would be lost, such as {ignored[0][3:]}")
    if brought:
        # What was brought stays in git as it was; coming back starts from the branch, with nothing to bring.
        old = _line(now.tree.repo, "rev-parse", "--verify", "--quiet", _mark(now.tree))
        _ref(now.tree.repo, f"refs/faraday/kept/{now.tree.branch}", old)
        _ref(now.tree.repo, _mark(now.tree), _line(now.tree.repo, "rev-parse", f"refs/heads/{now.tree.branch}^{{tree}}"))
    # git sees an untracked cache as something to lose; all else was looked at above.
    caches = any(_cache(entry) for entry in _entries(now.tree.path, "--ignored=matching"))
    force = ["--force"] if brought or caches else []
    done = _git(now.tree.repo, "worktree", "remove", *force, str(now.tree.path), write=True, timeout=CHECKOUT_S)
    if done.returncode != 0:
        raise Unavailable(f"git refused to remove it: {done.stderr.strip()[-200:]}")
    return now.tree
