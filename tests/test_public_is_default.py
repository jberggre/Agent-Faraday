"""Guard test: 3D printing must not creep into the public core.

Faraday core is becoming public-only; 3D printing moves to a private plugin.
This test records every tracked file that still mentions 3D printing so each
later step can only shrink the list, and nothing new can creep in.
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


def _count_matching_lines(path: Path) -> int | None:
    """Count lines matching TERMS in a file. Returns None if not UTF-8 text."""
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None
    return sum(1 for line in text.splitlines() if TERMS.search(line))


def _measure() -> dict[str, int]:
    """Measure matching line counts for every tracked file, skipping this test.
    
    Only includes files with at least one matching line.
    """
    counts: dict[str, int] = {}
    for rel in _tracked_files():
        # Skip this test file itself, regardless of whether it's tracked
        if Path(rel).name == SELF:
            continue
        path = ROOT / rel
        if not path.is_file():
            continue
        n = _count_matching_lines(path)
        if n is not None and n > 0:
            counts[rel] = n
    return counts


# KNOWN today: path -> matching line count.
# Verify by running the test; if a number differs, use the measured one.
KNOWN: dict[str, int] = {
    ".gitattributes": 2,
    ".github/workflows/ci.yml": 1,
    "config/agents.yaml": 1,
    "config/benchmark_tasks.yaml": 15,
    "config/config.example.yaml": 1,
    "config/config.yaml": 1,
    "config/goals.example.md": 2,
    "docs/MODEL-ROSTER.md": 10,
    "faraday_ops/daemon.py": 1,
    "faraday_ops/goals.py": 5,
    "faraday_ops/knowledge.py": 1,
    "faraday_ops/proc.py": 3,
    "faraday_ops/rails.py": 1,
    "faraday_ops/reflect.py": 1,
    "faraday_ops/refresh.py": 2,
    "faraday_ops/repl.py": 6,
    "faraday_ops/runner.py": 2,
    "faraday_ops/workbench/made.py": 5,
    "faraday_ops/workbench/promises.py": 1,
    "faraday_ops/workbench/runtime.py": 2,
    "faraday_ops/workbench/sandbox.py": 4,
    "mcp_servers/verifier_gate.py": 9,
    "requirements-dev.txt": 1,
    "skills/builder/verified-artifact.md": 1,
    "skills/vision/vision-triage.md": 2,
    "tests/test_behaviour.py": 2,
    "tests/test_harness_front.py": 2,
    "tests/test_knowledge.py": 5,
    "tests/test_proc.py": 8,
    "tests/test_public_blank_slate.py": 1,
    "tests/test_reflect.py": 5,
    "tests/test_refresh.py": 1,
    "tests/test_runner.py": 2,
    "tests/test_seats_text_only.py": 3,
    "tests/test_setup_routes.py": 1,
    "tests/test_verifier_gate.py": 14,
    "tests/test_workbench_gave_up.py": 1,
    "tests/test_workbench_made_project.py": 7,
    "tests/test_workbench_made_things.py": 24,
}


def test_three_d_terms_match_the_known_list() -> None:
    """The measured counts must equal KNOWN exactly.

    On failure, print each file whose count differs (new file, grown, shrunk or gone),
    so a later step that removes mentions updates KNOWN to the new numbers.
    """
    measured = _measure()

    # Build a diff report.
    all_keys = set(measured) | set(KNOWN)
    diffs: list[str] = []
    for key in sorted(all_keys):
        m = measured.get(key)
        k = KNOWN.get(key)
        if m != k:
            if k is None:
                diffs.append(f"  NEW file: {key} has {m} matching lines (not in KNOWN)")
            elif m is None:
                diffs.append(f"  GONE file: {key} was in KNOWN with {k} lines, now absent")
            elif m > k:
                diffs.append(f"  GREW: {key} was {k}, now {m} (+{m - k})")
            else:
                diffs.append(f"  SHRANK: {key} was {k}, now {m} ({m - k})")

    assert not diffs, (
        f"{len(diffs)} file(s) differ from KNOWN:\n" + "\n".join(diffs)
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
