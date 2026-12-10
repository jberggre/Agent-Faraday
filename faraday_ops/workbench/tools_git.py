"""Git tools for the workbench: status, diff, commit and log, hardened like every other git call."""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from . import gitsafe
from .tools_base import ToolContext, ToolError, ToolResult, _bounded, _fail

# A repository's own config can name programs git runs (fsmonitor, hooks,
# filter and diff drivers); Faraday's git calls never run them. These are read
# tools, so they run without approval: see faraday_ops.workbench.gitsafe.
GIT_SAFE = gitsafe.SAFE_OPTIONS


def _git_call(ctx: ToolContext, *args: str) -> ToolResult:
    started = time.perf_counter()
    limit = min(ctx.timeout_s, 60.0)
    argv = ["git", *GIT_SAFE, "-C", str(ctx.workspace), *args]
    try:
        done = gitsafe.run(argv, ctx.workspace, timeout=limit)
    except subprocess.TimeoutExpired:
        return _fail(f"git exceeded {limit:g}s")
    except (OSError, subprocess.SubprocessError) as exc:
        return _fail(f"git failed to start: {exc}")
    combined = (done.stdout or "") + (done.stderr or "")
    bounded, truncated = _bounded(combined, ctx.max_output)
    return ToolResult(
        done.returncode == 0,
        output=bounded,
        error="" if done.returncode == 0 else f"exit status {done.returncode}",
        exit_code=done.returncode,
        duration_ms=int((time.perf_counter() - started) * 1000),
        truncated=truncated,
    )


def _git(ctx: ToolContext, *args: str) -> ToolResult:
    check = _git_call(ctx, "rev-parse", "--is-inside-work-tree")
    if not check.ok or check.output.strip() != "true":
        return _fail("workspace is not a git work tree")
    return _git_call(ctx, *args)


def _git_status(ctx: ToolContext, _args: dict[str, Any]) -> ToolResult:
    return _git(ctx, "status", "--short", "--branch")


def _git_diff(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    argv = ["diff", "--no-ext-diff", "--no-textconv"]
    if args.get("path"):
        relative = ctx.resolve(args["path"]).relative_to(ctx.workspace)
        argv += ["--", str(relative)]
    return _git(ctx, *argv)


def _git_commit_paths(ctx: ToolContext, args: dict[str, Any], *, preview: bool = False) -> tuple[list[str], str]:
    paths = args.get("paths")
    if not isinstance(paths, list) or not paths:
        raise ToolError("paths must be a non-empty list")

    relative_paths: list[str] = []
    for value in paths:
        if not isinstance(value, str):
            raise ToolError("every path must be a workspace-relative file")
        text = value.strip()
        if not text:
            raise ToolError("every path must be a workspace-relative file")
        candidate = Path(text)
        if candidate.is_absolute():
            raise ToolError("absolute paths are refused")
        if ".." in candidate.parts or "." in candidate.parts:
            raise ToolError("path traversal is refused")
        resolved = ctx.resolve(candidate, must_exist=not preview)
        if resolved != ctx.workspace and not resolved.is_relative_to(ctx.workspace):
            raise ToolError("path escapes the workspace")
        if not preview and not resolved.is_file():
            raise ToolError(f"not a regular file: {candidate}")
        relative_paths.append(str(candidate))

    message = args.get("message")
    if not isinstance(message, str) or not message.strip():
        raise ToolError("message must be a non-empty string")
    return relative_paths, message


# AGENTS.md: commits carry no AI attribution. The repository's commit-msg hook used to
# enforce that, but an agent commit no longer runs repository hooks (see _git_commit),
# so the rule lives here.
_ATTRIBUTION = re.compile(r"(?im)^\s*(co-authored-by|signed-off-by)\s*:|generated with|\U0001F916")

# Options on top of gitsafe.SAFE_OPTIONS (hooks, fsmonitor and attributes already off)
# for a command that WRITES: no signing program, no automatic gc or maintenance.
_COMMIT_OPTIONS = ("-c", "commit.gpgsign=false", "-c", "gc.auto=0", "-c", "maintenance.auto=false")


def _git_identity(ctx: ToolContext) -> dict[str, str]:
    """The owner's author name and email as plain values, or {} when unset.

    Global and system config are not read for anything else, so the identity is
    asked for explicitly: `git config --get` only prints a value.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    found: dict[str, str] = {}
    for key, name in (("user.name", "NAME"), ("user.email", "EMAIL")):
        try:
            done = subprocess.run(
                ["git", "-C", str(ctx.workspace), "config", "--get", key],
                capture_output=True, text=True, timeout=10, check=False, env=env,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            return {}
        value = done.stdout.strip()
        if done.returncode != 0 or not value:
            return {}
        found[f"GIT_AUTHOR_{name}"] = value
        found[f"GIT_COMMITTER_{name}"] = value
    return found


def _git_commit(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    decision = ctx.session.check("write", "git_commit")
    if not decision.allowed:
        return _fail(decision.reason)

    paths, message = _git_commit_paths(ctx, args)
    if _ATTRIBUTION.search(message):
        return _fail(
            "refused: commit messages carry no AI attribution (no Co-Authored-By, "
            "Signed-off-by, 'Generated with' or robot lines); rewrite the message"
        )
    started = time.perf_counter()
    limit = min(ctx.timeout_s, 60.0)
    identity = _git_identity(ctx)
    if not identity:
        return _fail("git user.name and user.email are not set for this repository")

    # Hardened like every other git call Faraday makes (gitsafe): no repository hooks,
    # no fsmonitor, no attributes file, no filter or diff drivers, no system or global
    # config. This runs on the owner's side, outside the sandbox, so a hook the agent
    # planted in the workspace must never be able to run here.
    env = gitsafe.environment(ctx.workspace)
    env.update(identity)
    env["GIT_LITERAL_PATHSPECS"] = "1"

    def run_git(*git_args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *gitsafe.SAFE_OPTIONS, *_COMMIT_OPTIONS, "-C", str(ctx.workspace), *git_args],
            capture_output=True,
            text=True,
            timeout=limit,
            check=False,
            stdin=subprocess.DEVNULL,
            env=env,
        )

    try:
        inside = run_git("rev-parse", "--is-inside-work-tree")
        if inside.returncode != 0 or inside.stdout.strip() != "true":
            return _fail("workspace is not a git work tree")
        staged = run_git("add", "--", *paths)
        if staged.returncode != 0:
            combined = (staged.stdout or "") + (staged.stderr or "")
            return ToolResult(False, output=combined, error=f"git add failed: exit status {staged.returncode}", exit_code=staged.returncode)
        # --only: exactly these paths, whatever else is already staged in the index.
        committed = run_git("commit", "--only", "-m", message, "--", *paths)
        combined = (committed.stdout or "") + (committed.stderr or "")
        if committed.returncode != 0:
            return ToolResult(False, output=combined, error=f"git commit failed: exit status {committed.returncode}", exit_code=committed.returncode)
        hashed = run_git("rev-parse", "--short", "HEAD")
        if hashed.returncode != 0:
            return _fail("commit succeeded but could not read its short hash")
        short_hash = hashed.stdout.strip()

        # Check what was left uncommitted after the successful commit.
        status_out = run_git("status", "--porcelain")
        if status_out.returncode == 0:
            lines = [line for line in (status_out.stdout or "").splitlines() if line.strip()]
            uncommitted: list[str] = []
            for line in lines:
                if line.startswith("!!"):
                    continue
                fname = line[3:].strip()
                if fname:
                    uncommitted.append(fname)
            if uncommitted:
                if len(uncommitted) > 20:
                    remaining = len(uncommitted) - 20
                    uncommitted = uncommitted[:20] + [f"... and {remaining} more"]
                short_hash += "\nnot committed: " + ", ".join(uncommitted)

    except subprocess.TimeoutExpired:
        return _fail(f"git exceeded {limit:g}s")
    except (OSError, subprocess.SubprocessError) as exc:
        return _fail(f"git failed: {exc}")

    return ToolResult(
        True,
        output=short_hash,
        duration_ms=int((time.perf_counter() - started) * 1000),
    )


def _git_log(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    try:
        limit = max(1, min(50, int(args.get("limit", 10))))
    except (TypeError, ValueError):
        return _fail("limit must be an integer")
    return _git(ctx, "log", "--no-ext-diff", "--no-textconv", "--oneline", f"-n{limit}")