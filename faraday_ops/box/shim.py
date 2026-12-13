"""Tier A shim: stdlib-only path classification using prebuilt policy snapshot.

This module imports ONLY Python standard library modules. It never imports yaml
or any faraday_ops module, enabling fast warm latency for hook path checks.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ShimVerdict:
    """Classification result for a path."""
    boxed: bool
    confidence: str
    reason: str
    pattern: str | None = None
    cache_hit: bool = False


def _is_case_insensitive_platform() -> bool:
    """Return True on darwin/win32 where path comparisons should be case-folded."""
    return sys.platform in ("darwin", "win32")


def _normalize_path(path: str | Path, *, case_insensitive: bool = False) -> str:
    """Normalize path for comparison: expanduser, realpath, optional case-folding."""
    expanded = os.path.expanduser(str(path))
    resolved = os.path.realpath(expanded)
    if case_insensitive:
        resolved = resolved.casefold()
    return resolved


def _matches_glob(pattern: str, target: str, *, case_insensitive: bool = False) -> bool:
    """Match target against glob pattern, with optional case-folding."""
    if case_insensitive:
        pattern = pattern.casefold()
        target = target.casefold()
    return fnmatch.fnmatchcase(target, pattern)


def _is_parent_of(parent: str, child: str) -> bool:
    """Return True if parent is a directory prefix of child."""
    return child.startswith(parent.rstrip("/") + "/")


def _matches_any_glob(patterns: list[str], rel_path: str | None, rel_home: str | None, *, case_insensitive: bool) -> str | None:
    """Return the first matching glob against workspace-relative or home-relative paths."""
    for pattern in patterns:
        if rel_path is not None and _matches_glob(pattern, rel_path, case_insensitive=case_insensitive):
            return pattern
        if rel_home is not None and _matches_glob(pattern, rel_home, case_insensitive=case_insensitive):
            return pattern
    return None


def _glob_under_dir(rel_dir: str, pattern: str) -> bool:
    """Return True if *rel_dir* is a parent directory prefix implied by *pattern*."""
    clean_dir = rel_dir.strip("/")
    if not clean_dir or clean_dir == ".":
        return False
    norm_pat = pattern.replace("\\", "/").lstrip("/")
    if norm_pat.startswith(clean_dir + "/"):
        return True
    # Match "**/secrets/**" when checking "secrets" or "a/secrets"
    parts = [p for p in norm_pat.split("/") if p]
    dir_parts = clean_dir.split("/")
    last = dir_parts[-1]
    return "**" in parts and last in parts and parts.index(last) < len(parts) - 1


def load_snapshot(path: Path | None = None) -> dict[str, Any] | None:
    """Load the policy snapshot from disk.

    Returns None on missing file, corrupt JSON, wrong version, or non-dict.
    """
    if path is None:
        # Default to ~/.faraday/box/policy.json
        home_env = os.environ.get("FARADAY_HOME")
        if home_env:
            path = Path(home_env).expanduser() / "box" / "policy.json"
        else:
            path = Path.home() / ".faraday" / "box" / "policy.json"

    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None

    if not isinstance(data, dict):
        return None

    if data.get("version") != 1:
        return None

    return data


def classify_path(
    path: str | Path,
    *,
    workspace: str | Path | None = None,
    snapshot: dict[str, Any] | None = None,
    index_data: dict[str, Any] | None = None,
    home: str | Path | None = None,
) -> ShimVerdict:
    """Classify a path using the prebuilt policy snapshot.

    Follows exact policy.py precedence and normalized realpath comparisons.
    Fail-closed on missing/invalid snapshot.
    """
    # Fail-closed if snapshot is None or invalid
    if snapshot is None:
        return ShimVerdict(True, "high", "config error", "snapshot_invalid")

    # Validate required fields
    required_fields = ("version", "home", "box", "protected")
    for field in required_fields:
        if field not in snapshot:
            return ShimVerdict(True, "high", "config error", "snapshot_invalid")

    if snapshot.get("version") != 1:
        return ShimVerdict(True, "high", "config error", "snapshot_invalid")

    box = snapshot.get("box")
    if not isinstance(box, dict):
        return ShimVerdict(True, "high", "config error", "snapshot_invalid")

    protected = snapshot.get("protected")
    if not isinstance(protected, dict):
        return ShimVerdict(True, "high", "config error", "snapshot_invalid")

    # Check if box is enabled
    if not box.get("enabled", False):
        return ShimVerdict(False, "low", "disabled", "box.enabled")

    case_insensitive = _is_case_insensitive_platform()

    # Resolve home
    if home is not None:
        resolved_home = Path(home).expanduser().resolve()
    else:
        resolved_home = Path(snapshot["home"]).expanduser().resolve()

    resolved_workspace = Path(workspace).expanduser().resolve() if workspace is not None else None
    resolved_path = _normalize_path(path, case_insensitive=case_insensitive)
    path_obj = Path(resolved_path)

    # Step 1: Protected paths (highest priority, never overridden by box.except)
    hard_dirs = protected.get("hard_dirs", [])
    shell_configs = protected.get("shell_configs", [])
    hard_files = protected.get("hard_files", [])
    readonly_paths = snapshot.get("readonly_paths", [])

    # Check hard dirs
    for d_name in hard_dirs:
        d = resolved_home / d_name
        if resolved_path == str(d) or resolved_path.startswith(str(d) + "/"):
            return ShimVerdict(True, "high", "protected path", "safety.protected_paths")

    # Check shell configs
    for name in shell_configs:
        if resolved_path == str(resolved_home / name):
            return ShimVerdict(True, "high", "protected path", "safety.protected_paths")

    # Check hard files
    for file_entry in hard_files:
        if isinstance(file_entry, list) and len(file_entry) >= 1:
            f_rel = file_entry[0]
            if resolved_path == str(resolved_home / f_rel):
                return ShimVerdict(True, "high", "protected path", "safety.protected_paths")

    # Check readonly paths
    for entry in readonly_paths:
        text = str(entry).strip()
        if not text:
            continue
        ro = Path(text).expanduser().resolve()
        if resolved_path == str(ro) or resolved_path.startswith(str(ro) + "/"):
            return ShimVerdict(True, "high", "protected path", "safety.protected_paths")

    # Step 2: Private projects from improve config (never overridden by box.except)
    private_projects = snapshot.get("private_projects", [])
    if box.get("projects_from_improve", False) and private_projects:
        for proj in private_projects:
            proj_path = _normalize_path(proj, case_insensitive=case_insensitive)
            if resolved_path == proj_path or _is_parent_of(proj_path, resolved_path):
                return ShimVerdict(True, "high", "private project", "improve.private_projects")

    # Compute relative paths
    rel_path: str | None = None
    if resolved_workspace:
        try:
            rel_path = path_obj.relative_to(resolved_workspace).as_posix()
        except ValueError:
            rel_path = None

    rel_home: str | None = None
    try:
        rel_home = path_obj.relative_to(resolved_home).as_posix()
    except ValueError:
        rel_home = None

    # Step 3: Team .faraday-box.yaml (add-only, cannot be undone by box.except)
    workspace_paths = snapshot.get("workspace_paths", {})
    if box.get("project_file", False) and resolved_workspace:
        ws_key = str(resolved_workspace)
        proj_paths = workspace_paths.get(ws_key, [])
        matched_proj = _matches_any_glob(proj_paths, rel_path, None, case_insensitive=case_insensitive)
        if matched_proj:
            return ShimVerdict(True, "high", "secrets file", matched_proj)

    # Step 4: box.except globs check -> protects subsequent non-project rules
    except_globs = box.get("except", [])
    is_excepted = bool(_matches_any_glob(except_globs, rel_path, rel_home, case_insensitive=case_insensitive))

    # Step 5: Box paths globs (subject to box.except)
    box_paths = box.get("paths", [])
    if box_paths and not is_excepted:
        matched = _matches_any_glob(box_paths, rel_path, rel_home, case_insensitive=case_insensitive)
        if matched:
            return ShimVerdict(True, "high", "secrets file", matched)
        if rel_path is not None:
            for pattern in box_paths:
                if _glob_under_dir(rel_path, pattern):
                    return ShimVerdict(True, "high", "secrets file", pattern)

    # Step 6: Read-protected patterns under home (.npmrc, .netrc, id_*, etc.)
    read_protected = protected.get("read_protected", [])
    if read_protected and not is_excepted:
        # Check relative path under home
        if rel_home:
            for pattern in read_protected:
                if fnmatch.fnmatchcase(rel_home, pattern):
                    return ShimVerdict(True, "high", "protected path", "safety.read_protected")

        # Check filename alone
        name = path_obj.name
        for pattern in read_protected:
            if fnmatch.fnmatchcase(name, pattern):
                return ShimVerdict(True, "high", "protected path", "safety.read_protected")

        # Check parent components
        parents: list[str] = []
        for parent in path_obj.parents:
            try:
                parents.append(parent.relative_to(resolved_home).as_posix())
            except ValueError:
                parents.append(parent.as_posix())

        for pattern in read_protected:
            for p in parents:
                if fnmatch.fnmatchcase(p, pattern):
                    return ShimVerdict(True, "high", "protected path", "safety.read_protected")

            # Check if any parent path contains the directory prefix of the pattern
            if "/" in pattern:
                dir_prefix = pattern.split("/")[0]
                for p in parents:
                    parts = p.rsplit("/", 1)
                    if len(parts) == 2 and fnmatch.fnmatchcase(parts[1], dir_prefix):
                        return ShimVerdict(True, "high", "protected path", "safety.read_protected")

    # Step 7: Personal document filename cues (subject to box.except)
    if not is_excepted:
        filename = path_obj.name.lower()
        personal_cues = snapshot.get("personal_cues", [])
        for cue in personal_cues:
            if cue in filename:
                return ShimVerdict(True, "medium", "personal document", cue)

    # Step 8: Optional index_data cached verdict lookup (supports index.json and flat maps)
    if isinstance(index_data, dict):
        try:
            realpath = os.path.realpath(path)
            st = os.stat(realpath)
            with open(realpath, "rb") as f:
                data = f.read(65536)
            digest = hashlib.sha256(data).hexdigest()

            entries = (
                index_data.get("entries")
                if isinstance(index_data.get("entries"), dict) and index_data.get("version") == 1
                else index_data
            )
            cached = None
            candidate = entries.get(realpath) if isinstance(entries, dict) else None
            if (
                isinstance(candidate, dict)
                and candidate.get("size") == st.st_size
                and candidate.get("mtime_ns") == st.st_mtime_ns
                and candidate.get("sha256_64k") == digest
            ):
                cached = candidate
            elif isinstance(entries, dict):
                fp_key = f"{realpath}:{st.st_size}:{st.st_mtime_ns}:{digest}"
                alt = entries.get(fp_key)
                if isinstance(alt, dict):
                    cached = alt

            if cached is not None:
                return ShimVerdict(
                    boxed=cached.get("boxed", False),
                    confidence=cached.get("confidence", "low"),
                    reason=cached.get("reason", "not boxed"),
                    pattern=cached.get("pattern"),
                    cache_hit=True,
                )
        except OSError:
            pass

    # Step 9: Outside workspace or not boxed
    if resolved_workspace:
        try:
            path_obj.relative_to(resolved_workspace)
            return ShimVerdict(False, "low", "not boxed")
        except ValueError:
            return ShimVerdict(False, "low", "outside workspace")

    return ShimVerdict(False, "low", "not boxed")


def log_shadow_comparison(
    log_path: Path,
    *,
    agree: bool,
    shim_reason: str,
    policy_reason: str,
    latency_ms: float,
) -> Path:
    """Append one JSON line to the shadow comparison log.

    Creates parent directory with 0700 permissions, appends with 0600 file permissions.
    Never logs paths or content, only reasons and latency.
    """
    # Ensure parent directory exists with private permissions
    log_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        log_path.parent.chmod(0o700)
    except OSError:
        pass

    # Build the log entry
    entry = {
        "ts": time.time(),
        "agree": agree,
        "shim_reason": shim_reason,
        "policy_reason": policy_reason,
        "latency_ms": latency_ms,
    }

    # Append to log file
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")

    # Set file permissions
    try:
        log_path.chmod(0o600)
    except OSError:
        pass

    return log_path