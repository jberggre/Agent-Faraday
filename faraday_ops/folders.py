"""Read-only folder picker restricted to directories inside the user's home folder."""
from __future__ import annotations

import os
import unicodedata
from pathlib import Path
from typing import Any

MAX_FOLDERS = 500


class FolderError(ValueError):
    """Raised when a folder path is outside home, hidden, missing, or unreadable."""


def _home() -> Path:
    try:
        home = Path.home().resolve(strict=True)
    except OSError as exc:
        raise FolderError("Your home folder could not be opened.") from exc
    if not home.is_dir():
        raise FolderError("Your home folder is not a directory.")
    return home


def _has_hidden_part(path: Path, base: Path) -> bool:
    return path.is_relative_to(base) and any(
        part.startswith(".") for part in path.relative_to(base).parts
    )


def _resolve_folder(path: str) -> tuple[Path, Path]:
    if not isinstance(path, str):
        raise FolderError("Folder path must be text.")
    if "\x00" in path:
        raise FolderError("Folder path is not valid.")
    home = _home()
    raw = path.strip()
    if not raw:
        return home, home
    raw_home = Path.home()
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute() or ".." in candidate.parts:
        raise FolderError("Choose a folder inside your home folder.")
    if _has_hidden_part(candidate, raw_home) or _has_hidden_part(candidate, home):
        raise FolderError("Hidden folders cannot be opened here.")
    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError as exc:
        raise FolderError("That folder does not exist.") from exc
    except (OSError, RuntimeError) as exc:
        raise FolderError("That folder cannot be opened.") from exc
    if not resolved.is_relative_to(home):
        raise FolderError("Choose a folder inside your home folder.")
    if _has_hidden_part(resolved, home):
        raise FolderError("Hidden folders cannot be opened here.")
    if not resolved.is_dir():
        raise FolderError("That is not a folder.")
    return home, resolved


def listing(path: str = "") -> dict[str, Any]:
    """List direct non-hidden child folders inside a folder under home."""
    home, resolved = _resolve_folder(path)
    children: list[dict[str, str]] = []
    try:
        with os.scandir(resolved) as entries:
            for entry in entries:
                name = entry.name
                if name.startswith("."):
                    continue
                if any(unicodedata.category(ch) == "Cc" for ch in name):
                    continue
                try:
                    if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                children.append({"name": name, "path": str(resolved / name)})
    except PermissionError as exc:
        raise FolderError("that folder cannot be opened") from exc
    except OSError as exc:
        raise FolderError(f"that folder cannot be opened: {exc}") from exc
    children.sort(key=lambda item: (item["name"].lower(), item["name"]))
    return {
        "path": str(resolved),
        "parent": "" if resolved == home else str(resolved.parent),
        "folders": children[:MAX_FOLDERS],
        "ok_to_choose": resolved != home,
    }


def choose(path: str) -> str:
    """Return the resolved path when it is a valid selectable folder inside home."""
    info = listing(path)
    if not info["ok_to_choose"]:
        raise FolderError("Choose a folder inside your home folder, not the home folder itself.")
    return str(info["path"])
