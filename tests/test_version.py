"""`faraday --version` and `faraday version` print one line, from the package."""
from __future__ import annotations

from tests.conftest import repo_config_file

import os
import subprocess
import sys
from pathlib import Path

import pytest

from faraday_ops import __version__, completion

ROOT = Path(__file__).resolve().parent.parent
LINE = f"faraday {__version__}\n"
SCRIPT = ROOT / "bin" / "faraday"


def _env(tmp_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    env["FARADAY_HOME"] = str(tmp_path / "home")
    env["FARADAY_DATA_DIR"] = str(tmp_path / "data")
    return env


def _run(*args: str, tmp_path: Path, script: Path | None = None) -> subprocess.CompletedProcess[str]:
    command = [str(script)] if script else [sys.executable, "-m", "faraday_ops"]
    return subprocess.run(
        [*command, *args],
        cwd=ROOT,
        env=_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.mark.parametrize("args", [("--version",), ("version",)])
def test_the_version_surface_prints_one_clean_line(args, tmp_path):
    result = _run(*args, tmp_path=tmp_path)

    assert result.returncode == 0, result.stderr
    assert result.stdout == LINE
    assert result.stderr == ""
    assert "Traceback" not in result.stderr
    assert "usage:" not in result.stdout


@pytest.mark.parametrize("args", [("--version",), ("version",)])
def test_the_installed_script_answers_the_same_way(args, tmp_path):
    if not os.access(SCRIPT, os.X_OK):
        pytest.skip("bin/faraday is not executable in this checkout")
    result = _run(*args, tmp_path=tmp_path, script=SCRIPT)

    assert result.returncode == 0, result.stderr
    assert result.stdout == LINE
    assert result.stderr == ""


def test_help_lists_the_flag_and_the_subcommand(tmp_path):
    result = _run("--help", tmp_path=tmp_path)

    assert result.returncode == 0, result.stderr
    assert "--version" in result.stdout
    assert "print the faraday version" in result.stdout
    # The subcommand line, distinct from the flag's description.
    assert any(
        line.startswith("    version")
        for line in result.stdout.splitlines()
    ), result.stdout


def test_version_works_with_the_config_flag_before_it(tmp_path):
    config = repo_config_file(ROOT)
    result = _run("--config", str(config), "version", tmp_path=tmp_path)

    assert result.returncode == 0, result.stderr
    assert result.stdout == LINE
    assert result.stderr == ""


def test_existing_help_and_dispatch_still_work(tmp_path):
    for args in (
        ("repl", "--help"),
        ("offload", "--help"),
        ("completion", "--help"),
        ("version", "--help"),
    ):
        result = _run(*args, tmp_path=tmp_path)
        assert result.returncode == 0, (args, result.stderr)
        assert "usage:" in result.stdout

    repl_help = _run("repl", "--help", tmp_path=tmp_path).stdout
    assert "--no-tui" in repl_help
    generated = _run("completion", "bash", tmp_path=tmp_path)
    assert generated.returncode == 0, generated.stderr
    assert "complete -F _faraday faraday" in generated.stdout


def test_every_completion_shell_now_lists_version(tmp_path):
    forms = {
        "bash": "        version)",
        "zsh": "'version:",
        "fish": '-a "version"',
    }
    assert set(forms) == set(completion.SHELLS)
    for shell, form in forms.items():
        result = _run("completion", shell, tmp_path=tmp_path)
        assert result.returncode == 0, (shell, result.stderr)
        assert result.stderr == ""
        assert form in result.stdout, shell
