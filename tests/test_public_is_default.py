"""Guard test: 3D printing must not creep into the public core.

Faraday core is public-only; 3D printing lives in a private plugin. This test
fails if any tracked file (other than this test) mentions 3D-printing terms.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

TERMS = re.compile(
    r"openscad|\bscad\b|\.stl\b|\b3mf\b|slicer|printcheck|printable_model|bambu|\bcad_|model_build|model_mockup|build123d",
    re.IGNORECASE,
)

# This test file itself is excluded from the count.
SELF = Path(__file__).name
# Files that must name the terms in order to assert that they are absent.
EXEMPT = {SELF, "test_core_has_no_openscad.py", "test_plugin_made_and_sandbox.py"}

# No tracked file in core should match 3D-printing terms.
KNOWN: dict[str, int] = {}


def _tracked_files(root: Path = ROOT) -> list[str]:
    """Return tracked and new not-ignored files, relative to the repo root.

    New files count too, so a check run before the commit sees what the commit will add.
    """
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        text=True,
        cwd=str(root),
        timeout=20,
    )
    if result.returncode != 0:
        return []
    return [line for line in result.stdout.splitlines() if line.strip()]


def _matching_lines(path: Path) -> list[str]:
    """Return lines matching TERMS in a file. Returns [] if not UTF-8 text."""
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return []
    return [line for line in text.splitlines() if TERMS.search(line)]


def _measure() -> dict[str, int]:
    """Count matching lines for every tracked file, skipping this test."""
    counts: dict[str, int] = {}
    for rel in _tracked_files():
        if Path(rel).name in EXEMPT:
            continue
        path = ROOT / rel
        if not path.is_file():
            continue
        hits = _matching_lines(path)
        if hits:
            counts[rel] = len(hits)
    return counts


def test_three_d_terms_match_the_known_list() -> None:
    """No tracked file except this test matches 3D-printing terms.

    On failure, print every hit so it can be moved to a plugin or removed.
    """
    measured = _measure()

    hits: list[str] = []
    for rel in sorted(measured):
        path = ROOT / rel
        for line in _matching_lines(path):
            hits.append(f"  {rel}: {line.strip()}")

    assert not hits, (
        f"{len(measured)} file(s) contain 3D-printing terms ({len(hits)} matching lines):\n"
        + "\n".join(hits)
    )


def test_new_uncommitted_files_are_measured_too(tmp_path: Path) -> None:
    """A new file counts before it is committed, so a check run before the commit sees it."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("ignored.py\n", encoding="utf-8")
    (tmp_path / "new.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "ignored.py").write_text("x = 1\n", encoding="utf-8")
    files = _tracked_files(tmp_path)
    assert "new.py" in files
    assert "ignored.py" not in files
