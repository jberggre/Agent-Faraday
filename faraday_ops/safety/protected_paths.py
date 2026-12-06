"""Hard-protected paths and read-only folder enforcement for file tools."""

from __future__ import annotations

import dataclasses
import fnmatch
from collections.abc import Sequence
from pathlib import Path
from typing import Any


# Shell config files directly under home that are protected from file-tool writes.
_SHELL_CONFIGS = (
    ".bashrc",
    ".bash_profile",
    ".bash_login",
    ".profile",
    ".zshrc",
    ".zprofile",
    ".zshenv",
    ".zlogin",
    ".kshrc",
    ".cshrc",
)

# Hard-protected directories under home.
_HARD_DIRS = (
    ".ssh",
    ".gnupg",
    ".aws",
    ".local/share/keyrings",
    ".gnome2/keyrings",
)

# Hard-protected files under home with tailored reasons.
_HARD_FILES = (
    (".config/fish/config.fish", "shell configuration cannot be modified by file tools"),
    (".config/faraday/secrets.env", "Faraday secrets file cannot be modified by file tools"),
)

# Paths that require owner approval before their content can be persisted in events/logs.
_READ_PROTECTED = (
    ".env*",
    ".npmrc",
    ".netrc",
    "*.pem",
    "*.key",
    "id_*",
    "credentials*",
    ".aws/*",
)


def _relative_from_home(path: Path, home: Path) -> str:
    """Return the path relative to *home*, or the absolute string if not under home."""
    try:
        return path.relative_to(home).as_posix()
    except ValueError:
        return path.as_posix()


def read_protected_path_reason(
    path: Path | str,
    *,
    home: Path | None = None,
) -> str:
    """Return a non-empty reason if *path* is protected from unapproved reads."""
    resolved_home = Path(home).expanduser().resolve() if home is not None else Path.home().resolve()
    target = Path(path).expanduser().resolve()

    # Check the relative path (under home) first.
    try:
        rel = target.relative_to(resolved_home).as_posix()
    except ValueError:
        rel = ""

    # Also check the filename alone for patterns like "*.pem", "id_*" etc.
    name = target.name

    # Check parent components for directory-based patterns (e.g. ".aws/*").
    parents: list[str] = []
    for parent in target.parents:
        try:
            parents.append(parent.relative_to(resolved_home).as_posix())
        except ValueError:
            parents.append(parent.as_posix())

    # For patterns with a slash (directory-based), also check if any path component
    # matches the directory prefix of the pattern.
    for pattern in _READ_PROTECTED:
        if rel and fnmatch.fnmatchcase(rel, pattern):
            return f"{target} matches read-protected pattern {pattern!r}"
        if fnmatch.fnmatchcase(name, pattern):
            return f"{target} matches read-protected pattern {pattern!r}"
        for p in parents:
            if fnmatch.fnmatchcase(p, pattern):
                return f"{target} matches read-protected pattern {pattern!r}"
        # Check if any parent path contains the directory prefix of the pattern.
        if "/" in pattern:
            dir_prefix = pattern.split("/")[0]
            for p in parents:
                parts = p.rsplit("/", 1)
                if len(parts) == 2 and fnmatch.fnmatchcase(parts[1], dir_prefix):
                    return f"{target} matches read-protected pattern {pattern!r}"
    return ""


def secret_read_reason(args: object) -> str:
    """Why a read tool's ``path`` argument names a read-protected file, or "" if it does not."""
    path = str(args.get("path") or "") if isinstance(args, dict) else ""
    return read_protected_path_reason(path) if path else ""


def redact_secret_read(tool: str, args: object, result: Any) -> Any:
    """The tool result to store in events: a secret file's content is replaced.

    The model still gets the real result; only the stored copy changes.
    """
    if tool == "fs_read" and getattr(result, "output", "") and secret_read_reason(args):
        return dataclasses.replace(result, output="[not stored: the file is read-protected]")
    return result


def protected_path_reason(
    path: Path | str,
    *,
    home: Path | None = None,
    readonly_paths: Sequence[str | Path] = (),
) -> str:
    """Return a non-empty reason if *path* is protected from file-tool writes."""
    resolved_home = Path(home).expanduser().resolve() if home is not None else Path.home().resolve()
    target = Path(path).expanduser().resolve()

    for d_name in _HARD_DIRS:
        d = resolved_home / d_name
        if target == d or target.is_relative_to(d):
            return f"{d_name} cannot be modified by file tools"

    for name in _SHELL_CONFIGS:
        if target == resolved_home / name:
            return "shell configuration cannot be modified by file tools"

    for f_rel, reason in _HARD_FILES:
        if target == resolved_home / f_rel:
            return reason

    for entry in readonly_paths:
        text = str(entry).strip()
        if not text:
            continue
        ro = Path(text).expanduser().resolve()
        if target == ro or target.is_relative_to(ro):
            return f"{ro} is configured read-only"

    return ""
