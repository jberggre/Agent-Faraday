"""Hard-protected paths and read-only folder enforcement for file tools."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path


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
