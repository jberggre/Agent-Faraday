"""Scope gate: compare what a step changed with what it was asked to touch."""
from __future__ import annotations

import fnmatch
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .plan_gates import GateResult


def files_from(task: str) -> list[str] | None:
    """Read the first line that starts with 'Files:' and extract file patterns."""
    for line in task.splitlines():
        stripped = line.strip()
        if stripped.lower().startswith("files:"):
            after = stripped[len("files:"):].strip()
            # Split on comma and whitespace, strip punctuation
            tokens = re.split(r"[,\s]+", after)
            patterns: list[str] = []
            for token in tokens:
                # Strip surrounding punctuation
                token = token.strip("()[]{},;:").rstrip(".")  # keep a leading dot, as in .githooks/
                if not token:
                    continue
                # A pattern is a token that contains "/" or ends in a known extension
                if "/" in token or token.endswith((".py", ".mjs", ".js", ".md", ".yaml", ".yml", ".json", ".toml", ".sh", ".html", ".css")):
                    patterns.append(token)
            return patterns if patterns else None
    return None


def scratch(path: str) -> bool:
    """True for a .orig or .rej file anywhere, or a file at the root named debug_*, scratch_* or tmp_*."""
    if path.endswith((".orig", ".rej")):
        return True
    return "/" not in path and path.startswith(("debug_", "scratch_", "tmp_"))


_CACHE_PARTS = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"})


def _is_cache_artifact(path: str) -> bool:
    """Return True for transient Python/linter cache paths that should not affect scope."""
    norm = path.replace("\\", "/")
    if norm.endswith((".pyc", ".pyo")):
        return True
    return any(part in _CACHE_PARTS for part in norm.split("/"))


def scope_gate(changed: list[str], task: str) -> GateResult:
    """Gate: check that changed files are in scope and not scratch files."""
    from .plan_gates import GateResult

    changed = [f for f in changed if not _is_cache_artifact(f)]
    
    # Check for scratch files first (applies with or without a Files line)
    scratch_files = [f for f in changed if scratch(f)]
    if scratch_files:
        return GateResult(
            name="scope",
            ok=False,
            outcome="scratch-files",
            detail="scratch files: " + ", ".join(scratch_files),
        )
    
    patterns = files_from(task)
    if patterns is None:
        # No Files line
        return GateResult(
            name="scope",
            ok=True,
            outcome="no-list",
            detail="no Files line in task",
        )
    
    # Check each changed file against the patterns
    out_of_scope: list[str] = []
    for changed_file in changed:
        matched = False
        for pattern in patterns:
            if fnmatch.fnmatch(changed_file, pattern):
                matched = True
                break
        if not matched:
            out_of_scope.append(changed_file)
    
    if out_of_scope:
        return GateResult(
            name="scope",
            ok=False,
            outcome="out-of-scope",
            detail="out of scope: " + ", ".join(out_of_scope),
        )
    
    return GateResult(
        name="scope",
        ok=True,
        outcome="in-scope",
        detail="all changed files match the Files list",
    )