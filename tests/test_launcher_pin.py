"""H0: bin/faraday must not let a faraday_ops package in the current folder shadow the real one.

Defect. bin/faraday ends with ``exec "$PY" -m faraday_ops``. ``python -m`` puts the
current folder first on the import path, ahead of PYTHONPATH, so running faraday from
inside any Faraday checkout or worktree runs that folder's code instead of the
installed one.

Fix. Add ``-P`` to the exec line so Python 3.12 does not add the current folder to
sys.path.

Test. Build a fake root under tmp_path with a copy of bin/faraday, a venv symlink to
sys.executable, and a faraday_ops package that prints RIGHT. Build a second folder
with a faraday_ops package that prints WRONG. Run the launcher with cwd=here and
assert the output contains RIGHT and not WRONG.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path


def _build_fake_root(tmp_path: Path) -> Path:
    """Create a fake root with bin/faraday, .venv/bin/python, and faraday_ops/."""
    root = tmp_path / "root"
    root.mkdir()

    # Copy the real bin/faraday and keep it executable.
    repo_root = Path(__file__).resolve().parent.parent
    src_launcher = repo_root / "bin" / "faraday"
    dst_bin = root / "bin"
    dst_bin.mkdir()
    dst_launcher = dst_bin / "faraday"
    shutil.copy2(src_launcher, dst_launcher)
    dst_launcher.chmod(0o755)

    # Create .venv/bin/python as a symlink to sys.executable.
    venv_bin = root / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    venv_python = venv_bin / "python"
    venv_python.symlink_to(sys.executable)

    # Create faraday_ops/__init__.py and faraday_ops/__main__.py that print RIGHT.
    pkg = root / "faraday_ops"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "__main__.py").write_text("print('RIGHT')\n")

    return root


def test_launcher_ignores_a_faraday_ops_in_the_current_folder(tmp_path: Path):
    """The launcher must not let a faraday_ops in cwd shadow the real package."""
    root = _build_fake_root(tmp_path)

    # Build a second folder with a faraday_ops that prints WRONG.
    here = tmp_path / "here"
    here.mkdir()
    wrong_pkg = here / "faraday_ops"
    wrong_pkg.mkdir()
    (wrong_pkg / "__init__.py").write_text("")
    (wrong_pkg / "__main__.py").write_text("print('WRONG')\n")

    # Run the launcher with cwd=here.
    launcher = root / "bin" / "faraday"
    result = subprocess.run(
        [str(launcher)],
        cwd=str(here),
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, f"exit code {result.returncode}, stderr: {result.stderr}"
    assert "RIGHT" in result.stdout, f"expected RIGHT in stdout, got: {result.stdout!r}"
    assert "WRONG" not in result.stdout, f"WRONG should not appear in stdout: {result.stdout!r}"


def test_launcher_still_runs_from_its_own_root(tmp_path: Path):
    """The launcher must still work when run from its own root."""
    root = _build_fake_root(tmp_path)

    # Run the launcher with cwd=root.
    launcher = root / "bin" / "faraday"
    result = subprocess.run(
        [str(launcher)],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, f"exit code {result.returncode}, stderr: {result.stderr}"
    assert "RIGHT" in result.stdout, f"expected RIGHT in stdout, got: {result.stdout!r}"