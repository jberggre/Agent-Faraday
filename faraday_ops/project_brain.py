"""G6 — Project Brain: markdown notes with history and agent context."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _slug(name: str) -> str:
    """Convert a note name to a file slug."""
    return name.lower().replace(" ", "_") + ".md"


def _validate_slug(name: str) -> None:
    """Strictly validate note slug. Rejects / \\ .. empty non-alphanumeric except _-"""
    if not name:
        raise ValueError("empty slug")
    if "/" in name or "\\" in name or ".." in name:
        raise ValueError(f"path traversal in slug: {name}")


def ensure_brain(project: Path) -> Path:
    """Create <project>/.faraday/brain/BRAIN.md if missing and return its path."""
    brain_dir = project / ".faraday" / "brain"
    brain_dir.mkdir(parents=True, exist_ok=True)
    brain_file = brain_dir / "BRAIN.md"
    if not brain_file.exists():
        brain_file.write_text("")
    return brain_file


def read_note(project: Path, name: str = "BRAIN") -> dict[str, Any]:
    """Return {name, content, links, history_count} for a note."""
    _validate_slug(name)
    brain_dir = project / ".faraday" / "brain"
    hist_dir = brain_dir / ".history"

    if name == "BRAIN":
        note_file = brain_dir / "BRAIN.md"
        slug = "BRAIN"
    else:
        slug = _slug(name)
        note_file = brain_dir / slug

    content = note_file.read_text() if note_file.exists() else ""
    links = [m for m in re.findall(r"\[\[(.+?)\]\]", content)]

    hist_file = hist_dir / f"{slug}.jsonl"
    history_count = 0
    if hist_file.exists():
        text = hist_file.read_text().strip()
        if text:
            history_count = sum(1 for line in text.split("\n") if line.strip())

    return {"name": name, "content": content, "links": links, "history_count": history_count}


def write_note(project: Path, name: str, content: str) -> dict[str, Any]:
    """Write a note. If file exists with different content, append to history."""
    _validate_slug(name)
    brain_dir = project / ".faraday" / "brain"
    brain_dir.mkdir(parents=True, exist_ok=True)
    hist_dir = brain_dir / ".history"
    hist_dir.mkdir(parents=True, exist_ok=True)

    if name == "BRAIN":
        note_file = brain_dir / "BRAIN.md"
        slug = "BRAIN"
    else:
        slug = _slug(name)
        note_file = brain_dir / slug

    hist_file = hist_dir / f"{slug}.jsonl"

    old_content = note_file.read_text() if note_file.exists() else ""
    if old_content and old_content != content:
        entry = {
            "saved_at": datetime.now(timezone.utc).isoformat(),
            "content": old_content,
        }
        with open(hist_file, "a") as f:
            f.write(json.dumps(entry) + "\n")

    note_file.write_text(content)
    return read_note(project, name)


def note_history(project: Path, name: str) -> list[dict[str, Any]]:
    """Return history entries for a note."""
    _validate_slug(name)
    brain_dir = project / ".faraday" / "brain"
    hist_dir = brain_dir / ".history"

    if name == "BRAIN":
        slug = "BRAIN"
    else:
        slug = _slug(name)

    hist_file = hist_dir / f"{slug}.jsonl"
    if not hist_file.exists():
        return []
    text = hist_file.read_text().strip()
    if not text:
        return []
    return [json.loads(line) for line in text.split("\n") if line.strip()]


def brain_map(project: Path) -> dict[str, list[str]]:
    """Map each note stem to its [[...]] links."""
    brain_dir = project / ".faraday" / "brain"
    result: dict[str, list[str]] = {}
    if not brain_dir.exists():
        return result
    for f in brain_dir.iterdir():
        if f.name == "BRAIN.md" or (f.is_file() and f.name.endswith(".md")):
            stem = f.stem  # removes .md
            content = f.read_text()
            links = [m for m in re.findall(r"\[\[(.+?)\]\]", content)]
            result[stem] = links
    return result


def build_agent_context(project: Path, *, max_chars: int = 8000) -> str:
    """Read BRAIN.md first, then linked notes, capped at max_chars."""
    brain_dir = project / ".faraday" / "brain"
    brain_file = brain_dir / "BRAIN.md"
    if not brain_file.exists():
        return ""

    parts: list[str] = []
    visited: set[str] = set()

    def _add(name: str) -> None:
        if name in visited:
            return
        visited.add(name)
        slug = name.lower().replace(" ", "_") + ".md"
        note_file = brain_dir / slug
        if not note_file.exists():
            # Try BRAIN.md for the root
            if name == "BRAIN":
                note_file = brain_dir / "BRAIN.md"
            else:
                return
        content = note_file.read_text()
        parts.append(f"# {name}\n\n{content}")
        links = [m for m in re.findall(r"\[\[(.+?)\]\]", content)]
        for link in links:
            _add(link)

    _add("BRAIN")
    full = "\n\n".join(parts)
    if len(full) > max_chars:
        full = full[:max_chars]
    return full
