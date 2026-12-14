"""The public export carries nothing of the owner's, and the scan says so.

Two halves, both needed: the export script must leave owner-only paths behind, and the
scanner must go red when one is handed to it. A gate that has never been seen failing is a
gate nobody can trust.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "tools"))

import public_scan  # noqa: E402


def run_scan(root: Path, *extra: str) -> tuple[int, dict]:
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "tools" / "public_scan.py"), str(root), *extra],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode, json.loads(result.stdout or "{}")


@pytest.mark.parametrize(
    "rel",
    [
        "ops/FARADAY_HANDOFF.md",
        "data/knowledge.db",
        "state/run.sqlite3",
        ".faraday/config.yaml",
        ".worktrees/night/x.py",
        "config/config.yaml",
        "faraday.egg-info/PKG-INFO",
        "docs/notes.txt.db",
    ],
)
def test_an_owner_only_path_is_a_finding(rel: str) -> None:
    assert public_scan.owner_path(rel), rel


@pytest.mark.parametrize(
    "rel",
    ["README.md", "config/config.example.yaml", "tests/test_health.py", "web/workbench/app-main.js"],
)
def test_a_publishable_path_is_not_a_finding(rel: str) -> None:
    assert public_scan.owner_path(rel) == "", rel


def test_the_scan_goes_red_on_a_tree_that_carries_the_owners_state(tmp_path: Path) -> None:
    (tmp_path / "ops").mkdir()
    (tmp_path / "ops" / "FARADAY_HANDOFF.md").write_text("# handoff\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# Faraday-Agent\n", encoding="utf-8")
    code, payload = run_scan(tmp_path, "--summary")
    assert code == 1, payload
    assert payload["ok"] is False
    assert payload["by_category"]["owner-path"] == 1


def test_the_scan_stays_green_on_an_ordinary_tree(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "QUICKSTART.md").write_text("# Quickstart\n\nRun it.\n", encoding="utf-8")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.example.yaml").write_text("ui:\n  default: app\n", encoding="utf-8")
    code, payload = run_scan(tmp_path, "--summary")
    assert code == 0, payload
    assert payload == {"ok": True, "hits": 0, "files": 0, "by_category": {}, "top_files": {}}


def test_a_secret_is_a_finding(tmp_path: Path) -> None:
    (tmp_path / "notes.md").write_text(f"key: {chr(115)}k-" + "a" * 24 + "\n", encoding="utf-8")
    code, payload = run_scan(tmp_path, "--terms", str(tmp_path / "terms.txt"))
    assert code == 1, payload
    assert payload["hits"][0]["category"] == "openai-style-key"


def test_the_export_script_leaves_owner_only_paths_behind(tmp_path: Path) -> None:
    """Runs the real script on the real checkout, into tmp_path."""
    script = REPO_ROOT / "tools" / "public_export.sh"
    dest = tmp_path / "export"
    result = subprocess.run(["bash", str(script), str(dest)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    for forbidden in ("ops", "data", "state", ".faraday", ".worktrees", "config/config.yaml"):
        assert not (dest / forbidden).exists(), forbidden
    assert (dest / "README.md").is_file()
    assert (dest / "config" / "config.example.yaml").is_file()
    code, payload = run_scan(dest, "--summary")
    assert code == 0, payload
