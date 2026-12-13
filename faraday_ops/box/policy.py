"""Faraday Box policy classifier — deterministic local classification with closed reason vocabulary."""
from __future__ import annotations

import fnmatch
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from faraday_ops.box.config import load_box_config
from faraday_ops.safety.patterns import scan_text_patterns
from faraday_ops.safety.protected_paths import protected_path_reason, read_protected_path_reason

# Closed reason vocabulary (max 40 chars each)
REASONS: frozenset[str] = frozenset({
    "private project",
    "protected path",
    "secrets file",
    "secret content",
    "private keyword",
    "personal document",
    "unscanned private",
    "disabled",
    "outside workspace",
    "not boxed",
    "config error",
})

CONFIDENCE_LEVELS = ("high", "medium", "low")


@dataclass(frozen=True)
class Verdict:
    """Classification result for a path or text."""
    boxed: bool
    confidence: str
    reason: str
    pattern: str | None = None
    item_id: str | None = None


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


def _load_project_paths(workspace: Path | None) -> list[str]:
    """Load add-only globs from <workspace>/.faraday-box.yaml (never allows unboxing)."""
    if workspace is None:
        return []
    proj_file = workspace / ".faraday-box.yaml"
    if not proj_file.is_file() or proj_file.is_symlink():
        return []
    try:
        raw = yaml.safe_load(proj_file.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return []
    if not isinstance(raw, dict):
        return []
    paths = raw.get("paths")
    if not isinstance(paths, list):
        return []
    out: list[str] = []
    for entry in paths:
        if isinstance(entry, str) and entry and not entry.startswith(("/", "\\")) and ".." not in entry.replace("\\", "/").split("/"):
            out.append(entry)
    return out


def _extract_cfg_layers(
    cfg: dict[str, Any] | None,
    readonly_paths: tuple[str, ...],
    private_projects: list[str] | None,
    private_keywords: list[str] | None,
) -> tuple[dict[str, Any], tuple[str, ...], list[str] | None, list[str] | None]:
    """Accept either a box sub-dict or a full Faraday config dict."""
    if isinstance(cfg, dict) and any(k in cfg for k in ("box", "improve", "seats", "safety")):
        config = load_box_config(cfg.get("box"))
        if not readonly_paths:
            readonly_paths = tuple((cfg.get("safety") or {}).get("readonly_paths") or ())
        if private_projects is None:
            raw_proj = (cfg.get("improve") or {}).get("private_projects")
            if isinstance(raw_proj, list):
                private_projects = [str(p) for p in raw_proj]
        if private_keywords is None:
            raw_kw = (cfg.get("seats") or {}).get("private_keywords")
            if isinstance(raw_kw, list):
                private_keywords = [str(k) for k in raw_kw]
        return config, readonly_paths, private_projects, private_keywords
    return load_box_config(cfg), readonly_paths, private_projects, private_keywords


def classify(
    *,
    path: str | Path | None = None,
    text: str | None = None,
    workspace: str | Path | None = None,
    cfg: dict[str, Any] | None = None,
    home: Path | None = None,
    readonly_paths: tuple[str, ...] = (),
    private_projects: list[str] | None = None,
    private_keywords: list[str] | None = None,
) -> Verdict:
    """Classify a path or text against box policy rules.

    Returns a Verdict with boxed=True/False, confidence level, and closed reason.
    Raises BoxConfigError on malformed config.
    """
    # Step 1: Validate config (supports full Faraday cfg or box sub-dict)
    config, readonly_paths, private_projects, private_keywords = _extract_cfg_layers(
        cfg, readonly_paths, private_projects, private_keywords
    )

    # Check if box is enabled
    if not config["enabled"]:
        return Verdict(False, "low", "disabled", "box.enabled")

    case_insensitive = _is_case_insensitive_platform()
    resolved_home = Path(home).expanduser().resolve() if home is not None else Path.home().resolve()
    resolved_workspace = Path(workspace).expanduser().resolve() if workspace is not None else None

    # Step 2: Path-based classification
    if path is not None:
        resolved_path = _normalize_path(path, case_insensitive=case_insensitive)
        path_obj = Path(resolved_path)

        # 2a: Protected paths (highest priority, never overridden by box.except)
        protected_reason = protected_path_reason(path_obj, home=resolved_home, readonly_paths=readonly_paths)
        if protected_reason:
            return Verdict(True, "high", "protected path", "safety.protected_paths")

        # 2b: Private projects from improve config (never overridden by box.except)
        if config["projects_from_improve"] and private_projects:
            for proj in private_projects:
                proj_path = _normalize_path(proj, case_insensitive=case_insensitive)
                if resolved_path == proj_path or _is_parent_of(proj_path, resolved_path):
                    return Verdict(True, "high", "private project", "improve.private_projects")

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

        # 2b2: Team .faraday-box.yaml (add-only, cannot be undone by box.except)
        if config["project_file"]:
            proj_paths = _load_project_paths(resolved_workspace)
            matched_proj = _matches_any_glob(proj_paths, rel_path, None, case_insensitive=case_insensitive)
            if matched_proj:
                return Verdict(True, "high", "secrets file", matched_proj)

        except_globs = config.get("except") or []
        is_excepted = bool(_matches_any_glob(except_globs, rel_path, rel_home, case_insensitive=case_insensitive))

        # 2c: Box paths globs (subject to box.except)
        box_paths = config["paths"]
        if box_paths and not is_excepted:
            matched = _matches_any_glob(box_paths, rel_path, rel_home, case_insensitive=case_insensitive)
            if matched:
                return Verdict(True, "high", "secrets file", matched)
            if rel_path is not None:
                for pattern in box_paths:
                    if _glob_under_dir(rel_path, pattern):
                        return Verdict(True, "high", "secrets file", pattern)

        # 2c2: Read-protected patterns under home (.npmrc, .netrc, id_*, etc.)
        if read_protected_path_reason(path_obj, home=resolved_home) and not is_excepted:
            return Verdict(True, "high", "protected path", "safety.read_protected")

        # 2d: Personal document filename cues (subject to box.except)
        if not is_excepted:
            filename = path_obj.name.lower()
            personal_cues = [
                "passport", "w-2", "1099", "tax-return", "statement",
                "payslip", "lab-results", "diagnosis", "lease", "nda",
                "contract", "license", "ssn",
            ]
            for cue in personal_cues:
                if cue in filename:
                    return Verdict(True, "medium", "personal document", cue)

        # 2h: Outside workspace or not boxed
        if resolved_workspace:
            try:
                path_obj.relative_to(resolved_workspace)
                return Verdict(False, "low", "not boxed")
            except ValueError:
                return Verdict(False, "low", "outside workspace")
        return Verdict(False, "low", "not boxed")

    # Step 3: Text-based classification
    if text is not None:
        # 3e: Content scan for secrets
        if config["scan_secrets"]:
            high_cats, medium_cats = scan_text_patterns(text)

            # Check high-severity patterns
            if high_cats:
                cat = high_cats[0]  # Use first category as pattern
                return Verdict(True, "high", "secret content", cat)

            # Check medium-severity patterns
            if medium_cats:
                cat = medium_cats[0]
                return Verdict(True, "medium", "personal document", cat)

        # 3f: Private keywords from seats
        if config["keywords_from_seats"] and private_keywords:
            text_lower = text.lower()
            for keyword in private_keywords:
                if keyword.lower() in text_lower:
                    return Verdict(True, "high", "private keyword", "seats.private_keywords")

        # No match: not boxed
        return Verdict(False, "low", "not boxed")

    # No path or text provided
    return Verdict(False, "low", "not boxed")