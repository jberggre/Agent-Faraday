"""`/diff`: review what the working tree changed, without leaving the console.

`git diff` already is the review surface; what the console lacked was a way to
ask for it. This runs git as argv in the session's cwd (never a shell), folds a
`--numstat` read into one header line, and bounds the body so a large change
cannot flood the transcript. Nothing is staged, applied or reverted here: the
review is a read, which is why it needs no approval.
"""
from __future__ import annotations

import contextlib
import subprocess
import threading
from pathlib import Path
from typing import Any

from .rails import parse_numstat

USAGE = "usage: /diff [--staged] [--stat] [path]"
BODY_LIMIT = 20_000
# Bytes of `git diff` read before git is stopped; the body is then cut to
# BODY_LIMIT characters. Generous enough that a cut by bytes is rare.
READ_CAP_BYTES = 256_000
TIMEOUT_S = 30


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        timeout=TIMEOUT_S,
        stdin=subprocess.DEVNULL,
        check=False,
    )


def _git_capped(
    root: Path, args: list[str], *, max_bytes: int | None = None
) -> tuple[str, bool]:
    """Read at most `max_bytes` of git's stdout, then stop git.

    A multi-gigabyte modified file must not be buffered whole only to be cut
    to `BODY_LIMIT` characters. Returns the text and whether it was cut.
    Raises `TimeoutExpired` past `TIMEOUT_S`, like `_git`.
    """
    cap = READ_CAP_BYTES if max_bytes is None else max_bytes
    process = subprocess.Popen(
        ["git", "-C", str(root), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
    )
    # A blocked read cannot watch a clock, so a timer kills a hung git.
    expired = threading.Event()

    def expire() -> None:
        expired.set()
        with contextlib.suppress(OSError):
            process.kill()

    timer = threading.Timer(TIMEOUT_S, expire)
    timer.daemon = True
    timer.start()
    chunks: list[bytes] = []
    size = 0
    cut = False
    try:
        assert process.stdout is not None
        while True:
            block = process.stdout.read1(65536)
            if not block:
                break
            if size + len(block) > cap:
                chunks.append(block[: cap - size])
                cut = True
                break
            chunks.append(block)
            size += len(block)
    finally:
        timer.cancel()
        if process.poll() is None:
            process.kill()
        process.wait()
        if process.stdout is not None:
            process.stdout.close()
    if expired.is_set():
        raise subprocess.TimeoutExpired(args, TIMEOUT_S)
    # A cut can split a character; drop the fragment rather than invent one.
    return b"".join(chunks).decode("utf-8", errors="ignore" if cut else "replace"), cut


def _untracked(root: Path) -> int:
    """Untracked files `git diff` never shows; counted, not read."""
    result = _git(root, "ls-files", "--others", "--exclude-standard")
    if result.returncode != 0:
        return 0
    return len([line for line in result.stdout.splitlines() if line.strip()])


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" + ("" if count == 1 else "s")


def review(
    cwd: str | Path = ".",
    *,
    staged: bool = False,
    stat: bool = False,
    path: str = "",
    limit: int = BODY_LIMIT,
) -> dict[str, Any]:
    """The diff for one cwd, bounded, under a header that counts what it shows."""
    root = Path(cwd).expanduser()
    if not root.is_dir():
        return {"ok": False, "output": f"no such directory: {root}"}
    root = root.resolve()
    try:
        probe = _git(root, "rev-parse", "--is-inside-work-tree")
    except subprocess.TimeoutExpired:
        return {"ok": False, "output": f"git rev-parse exceeded {TIMEOUT_S}s"}
    if probe.returncode != 0 or probe.stdout.strip() != "true":
        return {"ok": False, "output": f"not a git work tree: {root}"}
    if path:
        target = Path(path).expanduser()
        if not target.is_absolute():
            target = root / target
        if not target.exists():
            return {"ok": False, "output": f"no such path: {path}"}
    scope = ["diff", "--no-ext-diff", "--no-color"]
    if staged:
        scope.append("--cached")
    count_args = [*scope, "--numstat"]
    body_args = [*scope, "--stat"] if stat else list(scope)
    if path:
        # The header must count what the body shows, so both reads are narrowed.
        body_args += ["--", path]
        count_args += ["--", path]
    try:
        # The numstat is small whatever the change; it also reports a git
        # error, which the capped body read cannot (it discards stderr).
        counted = _git(root, *count_args)
        if counted.returncode != 0:
            message = (counted.stderr or counted.stdout).strip() or (
                f"git exited {counted.returncode}"
            )
            return {"ok": False, "output": message[:400]}
        raw_body, cut = _git_capped(root, body_args)
    except subprocess.TimeoutExpired:
        return {"ok": False, "output": f"git diff exceeded {TIMEOUT_S}s"}

    changes = parse_numstat(counted.stdout)
    files = len(changes)
    added = sum(change.added for change in changes)
    removed = sum(change.removed for change in changes)
    body = raw_body.strip("\n")
    truncated = False
    if cut and len(body) <= limit:
        body += f"\n… diff truncated at {READ_CAP_BYTES} bytes read; pass a path or --stat\n"
        truncated = True
    elif len(body) > limit:
        body = body[:limit] + (
            f"\n… diff truncated at {limit} characters; pass a path or --stat\n"
        )
        truncated = True

    scope_label = "staged" if staged else "unstaged"
    if body:
        output = f"{scope_label}: {_plural(files, 'file')}, +{added} -{removed}\n\n{body}"
    else:
        output = f"no {scope_label} changes"
    if not staged:
        untracked = _untracked(root)
        if untracked:
            output += f"\n\nnote: {_plural(untracked, 'untracked file')} not in this diff"
    return {
        "ok": True,
        "output": output,
        "files": files,
        "added": added,
        "removed": removed,
        "truncated": truncated,
    }
