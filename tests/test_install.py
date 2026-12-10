"""The checkout is a real distribution: one version, one console script."""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from faraday_ops import __version__

ROOT = Path(__file__).resolve().parent.parent
LINE = f"faraday {__version__}\n"
DISTRIBUTION = "faraday"


def _bins(venv: Path) -> Path:
    return venv / ("Scripts" if os.name == "nt" else "bin")


@pytest.fixture(scope="session")
def installed(tmp_path_factory) -> Path:
    """A throwaway virtualenv with this checkout installed from pyproject."""
    # pip needs the package index for the build backend. Self-build acceptance
    # runs in a sandbox with no network, so skip there instead of failing.
    try:
        socket.create_connection(("pypi.org", 443), timeout=3).close()
    except OSError:
        pytest.skip("no network: pip cannot reach the package index")
    root = tmp_path_factory.mktemp("installed")
    # pip builds a local directory in place, leaving build/ and *.egg-info in it. Install a
    # copy so the repository stays as it was; only what a wheel needs is copied.
    source = root / "src"
    shutil.copytree(
        ROOT,
        source,
        ignore=shutil.ignore_patterns(
            ".git", ".githooks", ".pytest_cache", ".ruff_cache", ".worktrees", ".superpowers",
            "__pycache__", "*.egg-info", "build", "data", "dist", ".venv", "venv",
            "node_modules", "models", "docs", "tools", "tests",
        ),
    )
    venv = root / "venv"
    subprocess.run(
        [sys.executable, "-m", "venv", str(venv)],
        check=True,
        timeout=180,
        capture_output=True,
        text=True,
    )
    pip = _bins(venv) / "pip"
    result = subprocess.run(
        [str(pip), "install", "--disable-pip-version-check", str(source)],
        cwd=root,
        env={**os.environ, "PIP_CACHE_DIR": str(root / "pip-cache")},
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    assert result.returncode == 0, (result.stdout[-3000:], result.stderr[-3000:])
    return venv


def _env(tmp_path: Path) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("PYTHONPATH", "FARADAY_HOME", "FARADAY_DATA_DIR")
    }
    env["FARADAY_HOME"] = str(tmp_path / "home")
    env["FARADAY_DATA_DIR"] = str(tmp_path / "data")
    return env


def _run(binary: Path, *args: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    # Run outside the checkout so the installed copy is what answers, not the
    # repository on the current directory's import path.
    return subprocess.run(
        [str(binary), *args],
        cwd=tmp_path,
        env=_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_pip_install_creates_the_faraday_console_script(installed):
    script = _bins(installed) / "faraday"

    assert script.is_file()
    assert os.access(script, os.X_OK)


@pytest.mark.parametrize("args", [("--version",), ("version",)])
def test_the_installed_script_prints_one_version_line(args, installed, tmp_path):
    result = _run(_bins(installed) / "faraday", *args, tmp_path=tmp_path)

    assert result.returncode == 0, result.stderr
    assert result.stdout == LINE
    assert result.stderr == ""


def test_installed_metadata_is_the_module_constant(installed, tmp_path):
    probe = "\n".join(
        [
            "import importlib.metadata as metadata",
            "import faraday_ops",
            f"print(metadata.version({DISTRIBUTION!r}))",
            "print(faraday_ops.__version__)",
        ]
    )
    result = subprocess.run(
        [str(_bins(installed) / "python"), "-c", probe],
        cwd=tmp_path,
        env=_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [__version__, __version__]


def test_pyproject_reads_the_version_instead_of_repeating_it():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")

    assert 'dynamic = ["version"]' in text
    assert 'version = { attr = "faraday_ops.__version__" }' in text
    assert __version__ not in text, "the version must live once, in the package"


def test_installed_help_lists_the_version_surface(installed, tmp_path):
    result = _run(_bins(installed) / "faraday", "--help", tmp_path=tmp_path)

    assert result.returncode == 0, result.stderr
    assert "--version" in result.stdout
    assert any(line.startswith("    version") for line in result.stdout.splitlines())


def test_installed_completions_still_list_version(installed, tmp_path):
    forms = {
        "bash": "        version)",
        "zsh": "'version:",
        "fish": '-a "version"',
    }
    for shell, form in forms.items():
        result = _run(
            _bins(installed) / "faraday", "completion", shell, tmp_path=tmp_path
        )
        assert result.returncode == 0, (shell, result.stderr)
        assert result.stderr == ""
        assert form in result.stdout, shell
