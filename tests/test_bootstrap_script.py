"""The bootstrap script explains a bad Python, links `faraday`, and gives OS-specific hints.

These are TDD tests for the next bootstrap.sh: they are expected to fail until it is
updated. Each test runs the real script under /bin/bash against a throwaway bin
directory of stubs, with a clean environment.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _make_exe(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(0o755)


def _bin(tmp_path: Path, *, system: str = "Linux", pythons=None, xcode_ok: bool = True) -> Path:
    """Create a stub bin directory with only the commands bootstrap needs."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    (tmp_path / "home").mkdir(parents=True, exist_ok=True)

    for name in ("dirname", "mkdir", "ln", "readlink", "sed", "cat", "rm", "git"):
        real = shutil.which(name)
        assert real, f"{name} is needed to build the stub bin"
        (bin_dir / name).symlink_to(real)

    _make_exe(bin_dir / "uname", f"#!/bin/sh\necho {system}\n")

    for name, version in (pythons or {}).items():
        _make_exe(bin_dir / name, f"#!/bin/sh\necho {version}\n")

    if system == "Darwin":
        code = 0 if xcode_ok else 2
        _make_exe(bin_dir / "xcode-select", f"#!/bin/sh\nexit {code}\n")

    return bin_dir


def _run(
    tmp_path: Path,
    bin_dir: Path,
    *args: str,
    path_extra=(),
    env_extra=None,
):
    """Run bootstrap.sh --dry-run with a clean env; return (result, home, repo)."""
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)

    entries = [str(bin_dir), *(str(entry) for entry in path_extra)]
    env = {"HOME": str(home), "PATH": os.pathsep.join(entries)}
    if env_extra:
        env.update(env_extra)

    repo = tmp_path / "repo"  # a copy: a .venv in the real checkout would skip the venv step
    if not repo.exists():
        repo.mkdir()
        for name in ("bootstrap.sh", "requirements.txt", "requirements-dev.txt"):
            if (REPO / name).exists():
                shutil.copy2(REPO / name, repo / name)
    result = subprocess.run(
        ["/bin/bash", str(repo / "bootstrap.sh"), "--dry-run", *args],
        capture_output=True,
        text=True,
        env=env,
    )
    return result, home, repo


def _out(result: subprocess.CompletedProcess) -> str:
    return result.stdout + result.stderr


def test_old_python_on_macos_says_where_to_get_python(tmp_path):
    bin_dir = _bin(tmp_path, system="Darwin", pythons={"python3": "3.9.6"})
    result, _home, _repo = _run(tmp_path, bin_dir)
    out = _out(result)

    assert result.returncode == 1
    assert "https://www.python.org/downloads/macos/" in out
    assert "FARADAY_PYTHON" in out
    assert "3.9.6" in out


def test_old_python_on_linux_keeps_a_linux_hint(tmp_path):
    bin_dir = _bin(tmp_path, system="Linux", pythons={"python3": "3.10.12"})
    result, _home, _repo = _run(tmp_path, bin_dir)
    out = _out(result)

    assert result.returncode == 1
    assert "3.12" in out
    assert "package manager" in out
    assert "python.org/downloads/macos" not in out


def test_no_python_at_all_is_explained(tmp_path):
    bin_dir = _bin(tmp_path, system="Darwin", pythons=None)
    result, _home, _repo = _run(tmp_path, bin_dir)
    out = _out(result)

    assert result.returncode == 1
    assert "https://www.python.org/downloads/macos/" in out


def test_a_newer_python_is_found_by_name(tmp_path):
    bin_dir = _bin(
        tmp_path,
        system="Linux",
        pythons={"python3": "3.9.6", "python3.12": "3.12.10"},
    )
    result, _home, _repo = _run(tmp_path, bin_dir)
    out = _out(result)

    assert result.returncode == 0
    assert f"Using {bin_dir / 'python3.12'} (Python 3.12.10)" in out

    venv_line = next(line for line in out.splitlines() if "[dry-run]" in line and "venv" in line)
    assert str(bin_dir / "python3.12") in venv_line


def test_faraday_python_wins(tmp_path):
    bin_dir = _bin(tmp_path, system="Linux", pythons={"python3": "3.12.0"})
    chosen = tmp_path / "faraday-python"
    _make_exe(chosen, "#!/bin/sh\necho 3.13.1\n")

    result, _home, _repo = _run(
        tmp_path, bin_dir, env_extra={"FARADAY_PYTHON": str(chosen)}
    )
    out = _out(result)

    assert result.returncode == 0
    assert str(chosen) in out


def test_faraday_python_too_old_is_refused(tmp_path):
    bin_dir = _bin(tmp_path, system="Linux", pythons={"python3": "3.12.0"})
    chosen = tmp_path / "faraday-python"
    _make_exe(chosen, "#!/bin/sh\necho 3.11.9\n")

    result, _home, _repo = _run(
        tmp_path, bin_dir, env_extra={"FARADAY_PYTHON": str(chosen)}
    )
    out = _out(result)

    assert result.returncode == 1
    assert str(chosen) in out
    assert "3.11.9" in out


def test_missing_command_line_tools_on_macos(tmp_path):
    bin_dir = _bin(
        tmp_path, system="Darwin", pythons={"python3": "3.12.10"}, xcode_ok=False
    )
    result, _home, _repo = _run(tmp_path, bin_dir)
    out = _out(result)

    assert result.returncode == 1
    assert "xcode-select --install" in out


def test_data_folder_follows_faraday_home(tmp_path):
    bin_dir = _bin(tmp_path, system="Linux", pythons={"python3": "3.12.10"})
    faraday_home = tmp_path / "fh"

    result, _home, _repo = _run(
        tmp_path, bin_dir, env_extra={"FARADAY_HOME": str(faraday_home)}
    )
    out = _out(result)

    assert str(faraday_home / "data") in out
    assert str(tmp_path / "home" / ".faraday") not in out


def test_no_link_leaves_local_bin_alone(tmp_path):
    bin_dir = _bin(tmp_path, system="Linux", pythons={"python3": "3.12.10"})
    result, _home, repo = _run(tmp_path, bin_dir, "--no-link")
    out = _out(result)

    assert "ln -s" not in out
    assert str(repo / "bin" / "faraday") in out


def test_an_existing_link_elsewhere_is_named(tmp_path):
    bin_dir = _bin(tmp_path, system="Linux", pythons={"python3": "3.12.10"})
    home = tmp_path / "home"
    existing = home / ".local" / "bin" / "faraday"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.symlink_to("/somewhere/else/bin/faraday")

    result, _home, _repo = _run(tmp_path, bin_dir)
    out = _out(result)

    assert any(
        "Replacing" in line and "/somewhere/else/bin/faraday" in line
        for line in out.splitlines()
    )


def test_a_regular_file_is_not_replaced(tmp_path):
    bin_dir = _bin(tmp_path, system="Linux", pythons={"python3": "3.12.10"})
    home = tmp_path / "home"
    existing = home / ".local" / "bin" / "faraday"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_text("keep")

    result, _home, _repo = _run(tmp_path, bin_dir)
    out = _out(result)

    assert "left it alone" in out
    assert "ln -s" not in out
    assert existing.read_text() == "keep"


def test_path_hint_for_zsh_on_macos(tmp_path):
    bin_dir = _bin(tmp_path, system="Darwin", pythons={"python3": "3.12.10"})
    result, _home, _repo = _run(
        tmp_path, bin_dir, env_extra={"SHELL": "/bin/zsh"}
    )
    out = _out(result)

    assert ">> ~/.zprofile" in out
    assert 'export PATH="$HOME/.local/bin:$PATH"' in out


def test_no_path_hint_when_local_bin_is_on_path(tmp_path):
    bin_dir = _bin(tmp_path, system="Linux", pythons={"python3": "3.12.10"})
    local_bin = tmp_path / "home" / ".local" / "bin"
    local_bin.mkdir(parents=True, exist_ok=True)

    result, _home, _repo = _run(tmp_path, bin_dir, path_extra=[local_bin])
    out = _out(result)

    assert "not on your PATH" not in out


def test_macos_closing_text_has_no_linux_sandbox_steps(tmp_path):
    bin_dir = _bin(tmp_path, system="Darwin", pythons={"python3": "3.12.10"})
    result, _home, _repo = _run(tmp_path, bin_dir)
    out = _out(result)

    assert result.returncode == 0
    assert "apt-get" not in out
    assert "bubblewrap" not in out
    assert "AppArmor" not in out
    assert "sandbox-exec" in out


def test_linux_closing_text_is_unchanged(tmp_path):
    bin_dir = _bin(tmp_path, system="Linux", pythons={"python3": "3.12.10"})
    result, _home, _repo = _run(tmp_path, bin_dir)
    out = _out(result)

    assert result.returncode == 0
    assert "sudo apt-get install bubblewrap" in out
    assert "tools/fix_sandbox.sh" in out


def test_script_avoids_bash4_features(tmp_path):
    text = (REPO / "bootstrap.sh").read_text()
    code = "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )

    for feature in (",,}", "^^}", "declare -A", "mapfile", "readarray", "|&", ";;&", "coproc"):
        assert feature not in code, f"bash 4 feature {feature!r} found in bootstrap.sh"


def test_help_lists_the_new_options(tmp_path):
    bin_dir = _bin(tmp_path, system="Linux", pythons={"python3": "3.12.10"})
    result, _home, _repo = _run(tmp_path, bin_dir, "--help")
    out = _out(result)

    assert "--no-link" in out
    assert "FARADAY_PYTHON" in out
