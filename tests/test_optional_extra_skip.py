"""A missing app_wrapper extra must narrow the run, never abort it."""
from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent

# The first package entry in the guard, which a missing package has to switch off.
_EXTRA_ENTRY = '        "httpx",'

# Collection imports the file, so the import has to sit outside any function.
_NEEDS_A_MISSING_PACKAGE = "import absent_extrapackage_xyz\n\n\ndef test_needs_it():\n    assert True\n"


def test_a_missing_extra_leaves_the_rest_of_the_suite_runnable(tmp_path: Path) -> None:
    """The CI jobs install requirements-dev.txt, which leaves the optional extra out; a collection
    error from a missing package there used to cost the whole run. The guard is a conftest module,
    so run it the way CI does and read the exit status rather than importing it.
    """
    (tmp_path / "tests").mkdir()
    guard = (_ROOT / "tests" / "conftest_app_wrapper.py").read_text()
    # The checkout has the extra installed, so name a package no machine has, and add it rather
    # than rename an entry: renaming would drop that entry's own guard.
    added = '        "absent_extrapackage_xyz",\n        ("test_guarded.py",),\n    ),\n    (' + _EXTRA_ENTRY
    assert guard.count(_EXTRA_ENTRY) == 1
    guard = guard.replace(_EXTRA_ENTRY, added, 1)
    (tmp_path / "tests" / "conftest_app_wrapper.py").write_text(guard)
    (tmp_path / "tests" / "conftest.py").write_text(
        textwrap.dedent(
            """
            from tests.conftest_app_wrapper import unavailable

            collect_ignore = unavailable()
            """
        )
    )
    (tmp_path / "tests" / "test_guarded.py").write_text(_NEEDS_A_MISSING_PACKAGE)
    (tmp_path / "tests" / "test_plain.py").write_text("def test_runs():\n    assert True\n")
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "tests"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "1 passed" in done.stdout or "1 passed" in done.stderr, done.stdout + done.stderr
