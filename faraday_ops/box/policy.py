"""Faraday Box policy classifier — deterministic local classification with closed reason vocabulary."""
from __future__ import annotations

import fnmatch
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from faraday_ops.box.config import load_box_config
from faraday_ops.safety.patterns import scan_text_patterns
from faraday_ops.safety.protected_paths import protected_path_reason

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
    # Step 1: Validate config
    config = load_box_config(cfg)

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

        # 2a: Protected paths (highest priority)
        # Check write-protected paths only. Read-protected patterns (.env*, *.pem) overlap
        # with box.paths globs and are handled in step 2c with "secrets file" reason.
        protected_reason = protected_path_reason(path_obj, home=resolved_home, readonly_paths=readonly_paths)

        if protected_reason:
            return Verdict(True, "high", "protected path", "safety.protected_paths")

        # 2b: Private projects from improve config
        if config["projects_from_improve"] and private_projects:
            for proj in private_projects:
                proj_path = _normalize_path(proj, case_insensitive=case_insensitive)
                if resolved_path == proj_path or _is_parent_of(proj_path, resolved_path):
                    return Verdict(True, "high", "private project", "improve.private_projects")

        # 2c: Box paths globs
        box_paths = config["paths"]
        if box_paths:
            # Check workspace-relative and home-relative paths
            if resolved_workspace:
                try:
                    rel_path = path_obj.relative_to(resolved_workspace).as_posix()
                    for pattern in box_paths:
                        if _matches_glob(pattern, rel_path, case_insensitive=case_insensitive):
                            return Verdict(True, "high", "secrets file", pattern)
                except ValueError:
                    pass

            # Check home-relative
            try:
                rel_home = path_obj.relative_to(resolved_home).as_posix()
                for pattern in box_paths:
                    if _matches_glob(pattern, rel_home, case_insensitive=case_insensitive):
                        return Verdict(True, "high", "secrets file", pattern)
            except ValueError:
                pass

            # Check if path is a parent directory containing a boxed path
            for pattern in box_paths:
                if _is_parent_of(resolved_path, pattern):
                    return Verdict(True, "high", "secrets file", pattern)

        # 2d: Personal document filename cues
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
                # Path is inside workspace but not matched above
                return Verdict(False, "low", "not boxed")
            except ValueError:
                # Path is outside workspace
                return Verdict(False, "low", "outside workspace")
        else:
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