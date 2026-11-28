"""`faraday completion` prints shell scripts built from the real parser."""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from faraday_ops import cli, completion

ROOT = Path(__file__).resolve().parent.parent
ENTRY = ["-m", "faraday_ops"]
SHELL_ENTRY = {
    "bash": "complete -F _faraday faraday",
    "zsh": "compdef _faraday faraday",
    "fish": "complete -c faraday",
}


def _env(tmp_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    env["FARADAY_HOME"] = str(tmp_path / "home")
    env["FARADAY_DATA_DIR"] = str(tmp_path / "data")
    return env


def _run(*args: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *ENTRY, *args],
        cwd=ROOT,
        env=_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_each_shell_gets_its_own_entry_point(tmp_path):
    for shell in completion.SHELLS:
        result = _run("completion", shell, tmp_path=tmp_path)
        assert result.returncode == 0, (shell, result.stderr)
        assert result.stderr == "", (shell, result.stderr)
        assert SHELL_ENTRY[shell] in result.stdout
        assert result.stdout.startswith("#compdef faraday" if shell == "zsh" else "#")


def test_the_scripts_parse_as_their_shell(tmp_path):
    scripts = {
        shell: _run("completion", shell, tmp_path=tmp_path).stdout
        for shell in completion.SHELLS
    }
    for shell, text in scripts.items():
        path = tmp_path / f"faraday.{shell}"
        path.write_text(text, encoding="utf-8")

    bash = shutil.which("bash")
    if bash:
        checked = subprocess.run(
            [bash, "-n", str(tmp_path / "faraday.bash")],
            capture_output=True,
            text=True,
            check=False,
        )
        assert checked.returncode == 0, checked.stderr
    else:  # pragma: no cover - every supported dev host has bash
        pytest.skip("bash is not installed")

    fish = shutil.which("fish")
    if fish:
        checked = subprocess.run(
            [fish, "-n", str(tmp_path / "faraday.fish")],
            capture_output=True,
            text=True,
            check=False,
        )
        assert checked.returncode == 0, checked.stderr
    else:
        # Structural check: every statement is a comment or a `complete` call.
        for line in scripts["fish"].splitlines():
            assert not line.strip() or line.startswith(("#", "complete ")), line

    zsh = shutil.which("zsh")
    if zsh:
        checked = subprocess.run(
            [zsh, "-n", str(tmp_path / "faraday.zsh")],
            capture_output=True,
            text=True,
            check=False,
        )
        assert checked.returncode == 0, checked.stderr
    else:
        # Structural check: the compdef header, the function and its registration.
        first = scripts["zsh"].splitlines()[0]
        assert first == "#compdef faraday"
        assert "_faraday() {" in scripts["zsh"]
        assert "compdef _faraday faraday" in scripts["zsh"]


def test_the_real_command_surface_is_in_every_script(tmp_path):
    commands = completion.survey(cli.build_parser())
    assert len(commands) > 40  # the public build has 46: the shop commands are a separate pack
    for shell in completion.SHELLS:
        text = _run("completion", shell, tmp_path=tmp_path).stdout
        for row in commands:
            if shell == "bash":
                assert f"        {row.name})" in text, row.name
            elif shell == "zsh":
                assert f"        '{row.name}:" in text, row.name
            else:
                assert f'-a "{row.name}"' in text, row.name


def test_representative_flags_are_in_every_script(tmp_path):
    expected = {
        "backup": "--state",
        "offload": "--scoreboard",
        "repl": "--print",
        "desktop": "--window",
        "units": "--reconcile",
        "photo": "--generator",
    }
    rows = {row.name: row for row in completion.survey(cli.build_parser())}
    # `photo` belongs to the shop pack; the public build has no such command.
    expected = {name: flag for name, flag in expected.items() if name in rows}
    assert {"backup", "offload", "repl", "desktop", "units"} <= set(expected)
    for name, flag in expected.items():
        assert flag in rows[name].flags, (name, flag)
    for shell in completion.SHELLS:
        text = _run("completion", shell, tmp_path=tmp_path).stdout
        for flag in expected.values():
            rendered = flag if shell != "fish" else f"-l {flag[2:]}"
            assert rendered in text, (shell, flag)


def test_an_unknown_shell_is_a_clear_non_zero_error(tmp_path):
    result = _run("completion", "pwsh", tmp_path=tmp_path)

    assert result.returncode != 0
    assert result.stdout == ""
    assert "invalid choice" in result.stderr
    assert "pwsh" in result.stderr
    assert "bash" in result.stderr and "zsh" in result.stderr


def test_a_missing_shell_is_a_clear_non_zero_error(tmp_path):
    result = _run("completion", tmp_path=tmp_path)

    assert result.returncode != 0
    assert result.stdout == ""
    assert "required: shell" in result.stderr


def test_the_renderer_refuses_an_unknown_shell_directly():
    with pytest.raises(ValueError, match="bash, zsh, fish"):
        completion.render("cmd", cli.build_parser())


def test_completion_is_in_the_dispatch_table():
    """Every parser command has a handler, so `--help` and dispatch agree."""
    parser = cli.build_parser()
    sub = next(
        action
        for action in parser._actions
        if isinstance(action, argparse._SubParsersAction)
    )
    # A build without the unattended-build modules hides their commands from the parser.
    assert set(sub.choices) == set(cli._COMMANDS) - cli.unshipped_commands()
    assert "completion" in cli._COMMANDS


def test_aliases_from_an_alias_defining_parser_are_completed():
    """Argparse aliases land in `choices`, so they need no separate list."""
    parser = argparse.ArgumentParser(prog="demo")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", aliases=["r"], help="run it").add_argument("--fast")

    assert [row.name for row in completion.survey(parser)] == ["r", "run"]
    for shell in completion.SHELLS:
        text = completion.render(shell, parser)
        assert '"r"' in text or "'r:" in text or "        r)" in text, shell
    assert "--fast" in completion.render("bash", parser)


def _bash_completions(tmp_path: Path, words: list[str], cword: int) -> list[str]:
    """Source the real script and ask the real function what it would offer."""
    bash = shutil.which("bash")
    if not bash:  # pragma: no cover - every supported dev host has bash
        pytest.skip("bash is not installed")
    script = tmp_path / "faraday.bash"
    script.write_text(_run("completion", "bash", tmp_path=tmp_path).stdout, encoding="utf-8")
    quoted = " ".join(f'"{word}"' for word in words)
    probe = (
        f'source "{script}"; COMP_WORDS=({quoted}); COMP_CWORD={cword}; _faraday; '
        'printf "%s\\n" "${COMPREPLY[@]}"'
    )
    result = subprocess.run(
        [bash, "-c", probe], cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.split()


def test_the_global_options_are_completed_in_every_shell(tmp_path):
    parser = cli.build_parser()
    options = dict(completion.global_options(parser))
    for flag in ("--config", "--version", "-V", "--no-color", "--help", "-h"):
        assert flag in options, flag
    for shell in completion.SHELLS:
        text = _run("completion", shell, tmp_path=tmp_path).stdout
        for flag in ("--config", "--version", "--no-color", "--help"):
            rendered = flag if shell != "fish" else f"-l {flag[2:]}"
            assert rendered in text, (shell, flag)
    assert "--version" in _bash_completions(tmp_path, ["faraday", "--ver"], 1)
    assert "--no-color" in _bash_completions(tmp_path, ["faraday", "--no-c"], 1)


def test_help_completes_the_real_command_names_in_every_shell(tmp_path):
    names = [row.name for row in completion.survey(cli.build_parser())]
    offered = _bash_completions(tmp_path, ["faraday", "help", ""], 2)
    assert "agents" in offered
    assert set(names) <= set(offered)
    for shell in completion.SHELLS:
        text = _run("completion", shell, tmp_path=tmp_path).stdout
        if shell == "fish":
            assert '-n "__fish_seen_subcommand_from help"' in text
            assert all(f'-a "{name}"' in text for name in names)
        elif shell == "zsh":
            assert "        help)" in text
            assert "_describe -t commands 'faraday command' commands" in text
        else:
            assert "        help)" in text
            assert "compgen -W" in text


def test_config_completes_a_file_path(tmp_path):
    (tmp_path / "cfg.yaml").write_text("operator: {}\n", encoding="utf-8")

    offered = _bash_completions(tmp_path, ["faraday", "--config", "cf"], 2)

    assert "cfg.yaml" in offered


def test_the_installed_entrypoint_reaches_completion(tmp_path):
    script = ROOT / "bin" / "faraday"
    if not os.access(script, os.X_OK):
        pytest.skip("bin/faraday is not executable in this checkout")
    result = subprocess.run(
        [str(script), "completion", "bash"],
        cwd=ROOT,
        env=_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "complete -F _faraday faraday" in result.stdout
