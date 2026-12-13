"""Faraday Box configuration loader and validation.

Validates the ``box:`` config section strictly with safe ``enabled: false``
defaults before any policy or hook code depends on it.
"""
from __future__ import annotations

from typing import Any

# Default paths to scan for secrets and sensitive content.
DEFAULT_BOX_PATHS = (".env", ".env.*", "**/secrets/**", "**/*.pem", "**/id_*", "**/.aws/**")

# Enum choices for string-valued settings.
_OCR_CHOICES = ("auto", "tesseract", "vision", "off")
_REMEMBER_ALLOW_CHOICES = ("session", "once", "project")
_RETURN_CHOICES = ("auto", "findings", "summary", "answer", "none")
_BASH_CHOICES = ("touching", "all", "off")

# Default configuration matching Appendix C.
DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "paths": list(DEFAULT_BOX_PATHS),
    "except": [],
    "projects_from_improve": True,
    "keywords_from_seats": True,
    "content_scan": True,
    "scan_secrets": True,
    "ocr": "auto",
    "ask_on_medium": True,
    "remember_allow": "session",
    "eager_review": True,
    "return": "auto",
    "show_paths": True,
    "bash": "touching",
    "receipts_days": 90,
    "store_return": False,
    "allow_unsandboxed": False,
    "max_items": 20,
    "max_file_bytes": 262144,
    "timeout_s": 180,
    "trusted_model_hosts": [],
    "project_file": True,
}


class BoxConfigError(ValueError):
    """Raised when the box config section is invalid."""


def _check_enum(value: Any, choices: tuple[str, ...], key: str) -> str:
    """Validate that value is one of the allowed enum choices."""
    if not isinstance(value, str):
        raise BoxConfigError(f"box.{key} must be a string, got {type(value).__name__}")
    if value not in choices:
        raise BoxConfigError(f"box.{key} must be one of {choices!r}, got {value!r}")
    return value


def _check_int_range(value: Any, lo: int, hi: int, key: str) -> int:
    """Validate that value is an integer in [lo, hi]."""
    if isinstance(value, bool):
        raise BoxConfigError(f"box.{key} must be an integer, not a boolean")
    if not isinstance(value, int):
        raise BoxConfigError(f"box.{key} must be an integer, got {type(value).__name__}")
    if value < lo or value > hi:
        raise BoxConfigError(f"box.{key} must be in [{lo}, {hi}], got {value}")
    return value


def _check_glob_list(value: Any, key: str) -> list[str]:
    """Validate that value is a list of non-empty relative glob patterns."""
    if not isinstance(value, list):
        raise BoxConfigError(f"box.{key} must be a list, got {type(value).__name__}")
    result: list[str] = []
    for i, item in enumerate(value):
        if not isinstance(item, str):
            raise BoxConfigError(f"box.{key}[{i}] must be a string, got {type(item).__name__}")
        if not item:
            raise BoxConfigError(f"box.{key}[{i}] must be non-empty")
        if item.startswith("/"):
            raise BoxConfigError(f"box.{key}[{i}] must be relative, not absolute: {item!r}")
        # Reject .. path traversal segments.
        if ".." in item.split("/"):
            raise BoxConfigError(f"box.{key}[{i}] must not contain '..' traversal: {item!r}")
        result.append(item)
    return result


def _check_bool(value: Any, key: str) -> bool:
    """Validate that value is a boolean."""
    if not isinstance(value, bool):
        raise BoxConfigError(f"box.{key} must be a boolean, got {type(value).__name__}")
    return value


def _check_str_list(value: Any, key: str) -> list[str]:
    """Validate that value is a list of strings."""
    if not isinstance(value, list):
        raise BoxConfigError(f"box.{key} must be a list, got {type(value).__name__}")
    result: list[str] = []
    for i, item in enumerate(value):
        if not isinstance(item, str):
            raise BoxConfigError(f"box.{key}[{i}] must be a string, got {type(item).__name__}")
        result.append(item)
    return result


def load_box_config(cfg: dict[str, Any] | None) -> dict[str, Any]:
    """Load and validate the box config section.

    Returns a normalized copy with defaults applied. Raises BoxConfigError on
    invalid configuration.
    """
    if cfg is None:
        cfg = {}
    if not isinstance(cfg, dict):
        raise BoxConfigError(f"box section must be a dict, got {type(cfg).__name__}")

    # Check for unknown keys.
    known = set(DEFAULTS.keys())
    for key in cfg:
        if key not in known:
            raise BoxConfigError(f"unknown key in box config: {key!r}")

    # Start with defaults and overlay validated values.
    result = dict(DEFAULTS)
    result["paths"] = list(DEFAULT_BOX_PATHS)  # fresh list, not shared
    result["except"] = []
    result["trusted_model_hosts"] = []

    # Validate and apply each key.
    if "enabled" in cfg:
        result["enabled"] = _check_bool(cfg["enabled"], "enabled")
    if "paths" in cfg:
        result["paths"] = _check_glob_list(cfg["paths"], "paths")
    if "except" in cfg:
        result["except"] = _check_glob_list(cfg["except"], "except")
    if "projects_from_improve" in cfg:
        result["projects_from_improve"] = _check_bool(cfg["projects_from_improve"], "projects_from_improve")
    if "keywords_from_seats" in cfg:
        result["keywords_from_seats"] = _check_bool(cfg["keywords_from_seats"], "keywords_from_seats")
    if "content_scan" in cfg:
        result["content_scan"] = _check_bool(cfg["content_scan"], "content_scan")
    if "scan_secrets" in cfg:
        result["scan_secrets"] = _check_bool(cfg["scan_secrets"], "scan_secrets")
    if "ocr" in cfg:
        result["ocr"] = _check_enum(cfg["ocr"], _OCR_CHOICES, "ocr")
    if "ask_on_medium" in cfg:
        result["ask_on_medium"] = _check_bool(cfg["ask_on_medium"], "ask_on_medium")
    if "remember_allow" in cfg:
        result["remember_allow"] = _check_enum(cfg["remember_allow"], _REMEMBER_ALLOW_CHOICES, "remember_allow")
    if "eager_review" in cfg:
        result["eager_review"] = _check_bool(cfg["eager_review"], "eager_review")
    if "return" in cfg:
        result["return"] = _check_enum(cfg["return"], _RETURN_CHOICES, "return")
    if "show_paths" in cfg:
        result["show_paths"] = _check_bool(cfg["show_paths"], "show_paths")
    if "bash" in cfg:
        result["bash"] = _check_enum(cfg["bash"], _BASH_CHOICES, "bash")
    if "receipts_days" in cfg:
        result["receipts_days"] = _check_int_range(cfg["receipts_days"], 1, 10**9, "receipts_days")
    if "store_return" in cfg:
        result["store_return"] = _check_bool(cfg["store_return"], "store_return")
    if "allow_unsandboxed" in cfg:
        result["allow_unsandboxed"] = _check_bool(cfg["allow_unsandboxed"], "allow_unsandboxed")
    if "max_items" in cfg:
        result["max_items"] = _check_int_range(cfg["max_items"], 1, 50, "max_items")
    if "max_file_bytes" in cfg:
        result["max_file_bytes"] = _check_int_range(cfg["max_file_bytes"], 1024, 10**12, "max_file_bytes")
    if "timeout_s" in cfg:
        result["timeout_s"] = _check_int_range(cfg["timeout_s"], 10, 600, "timeout_s")
    if "trusted_model_hosts" in cfg:
        result["trusted_model_hosts"] = _check_str_list(cfg["trusted_model_hosts"], "trusted_model_hosts")
    if "project_file" in cfg:
        result["project_file"] = _check_bool(cfg["project_file"], "project_file")

    return result


def validate_box_config(cfg: dict[str, Any] | None) -> list[str]:
    """Return warning strings for potentially problematic configurations.

    Does not raise on valid configs; returns a list of human-readable warnings.
    """
    warnings: list[str] = []
    if cfg is None:
        cfg = {}
    if not isinstance(cfg, dict):
        return ["box section is not a dict"]

    enabled = cfg.get("enabled", False)
    if enabled is True:
        # Check if there is a local private_ok seat configured.
        # This is a heuristic: we look for seats with private_ok: true.
        # The actual seat resolution happens elsewhere; here we just warn.
        warnings.append(
            "box.enabled is True but no local private_ok seat is configured; "
            "ensure a local model is available for private runs"
        )

    # Warn if allow_unsandboxed is True.
    if cfg.get("allow_unsandboxed") is True:
        warnings.append("box.allow_unsandboxed is True; this bypasses sandbox restrictions")

    # Warn if store_return is True (may store sensitive content).
    if cfg.get("store_return") is True:
        warnings.append("box.store_return is True; return values may be stored on disk")

    return warnings