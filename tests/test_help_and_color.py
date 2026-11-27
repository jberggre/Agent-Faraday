"""`faraday help` mirrors `--help`; one colour decision covers every surface."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from faraday_ops import cli, completion

ROOT = Path(__file__).resolve().parent.parent
ANSI = "\x1b["


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key
        not in (
            "PYTHONPATH",
            "FARADAY_HOME",
            "FARADAY_DATA_DIR",
            "NO_COLOR",
            "FORCE_COLOR",
        )
    }
    env["PYTHONPATH"] = str(ROOT)
    env["FARADAY_HOME"] = str(tmp_path / "home")
    env["FARADAY_DATA_DIR"] = str(tmp_path / "data")
    env.update(extra)
    return env


def _run(
    *args: str, tmp_path: Path, env_extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "faraday_ops", *args],
        cwd=ROOT,
        env=_env(tmp_path, **(env_extra or {})),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_help_matches_the_help_flag_for_every_command(tmp_path):
    commands = [row.name for row in completion.survey(cli.build_parser())]
    assert len(commands) > 40  # the public build has 46: the shop commands are a separate pack
    for name in commands:
        helped = _run("help", name, tmp_path=tmp_path)
        flagged = _run(name, "--help", tmp_path=tmp_path)
        assert helped.returncode == 0, (name, helped.stderr)
        assert flagged.returncode == 0, (name, flagged.stderr)
        assert helped.stderr == "", (name, helped.stderr)
        assert helped.stdout == flagged.stdout, name


def test_bare_help_matches_the_top_level_help_flag(tmp_path):
    helped = _run("help", tmp_path=tmp_path)
    flagged = _run("--help", tmp_path=tmp_path)

    assert helped.returncode == 0, helped.stderr
    assert helped.stdout == flagged.stdout
    assert helped.stderr == ""


def test_unknown_help_names_the_command_and_points_at_the_list(tmp_path):
    result = _run("help", "nope", tmp_path=tmp_path)

    assert result.returncode != 0
    assert result.stdout == ""
    assert "nope" in result.stderr
    assert "faraday --help" in result.stderr


def test_force_color_styles_help_and_help_command_matches_it(tmp_path):
    force = {"FORCE_COLOR": "1"}
    flagged = _run("--help", tmp_path=tmp_path, env_extra=force)
    helped = _run("help", tmp_path=tmp_path, env_extra=force)

    assert ANSI in flagged.stdout
    assert helped.stdout == flagged.stdout
    for command in ("repl", "offload", "completion"):
        assert _run("help", command, tmp_path=tmp_path, env_extra=force).stdout == (
            _run(command, "--help", tmp_path=tmp_path, env_extra=force).stdout
        )


def test_no_color_flag_beats_force_color(tmp_path):
    result = _run(
        "--no-color", "--help", tmp_path=tmp_path, env_extra={"FORCE_COLOR": "1"}
    )

    assert result.returncode == 0, result.stderr
    assert ANSI not in result.stdout
    assert ANSI not in _run(
        "--no-color", "help", "repl", tmp_path=tmp_path, env_extra={"FORCE_COLOR": "1"}
    ).stdout


def test_no_color_environment_beats_force_color(tmp_path):
    result = _run(
        "--help", tmp_path=tmp_path, env_extra={"NO_COLOR": "1", "FORCE_COLOR": "1"}
    )

    assert result.returncode == 0, result.stderr
    assert ANSI not in result.stdout


def test_a_pipe_never_gets_styling_by_default(tmp_path):
    for args in (("--help",), ("version",), ("completion", "bash")):
        result = _run(*args, tmp_path=tmp_path)
        assert result.returncode == 0, (args, result.stderr)
        assert ANSI not in result.stdout, args


def test_json_and_console_output_stay_plain_without_colour(tmp_path):
    result = _run("--no-color", "offload", "--doctor", tmp_path=tmp_path)
    assert result.returncode == 0, result.stderr
    assert ANSI not in result.stdout
    assert isinstance(json.loads(result.stdout), dict)
    assert ANSI not in _run("version", tmp_path=tmp_path, env_extra={"NO_COLOR": "1"}).stdout
    # Even when colour is forced on, JSON is never styled.
    forced = _run("offload", "--doctor", tmp_path=tmp_path, env_extra={"FORCE_COLOR": "1"})
    assert forced.returncode == 0, forced.stderr
    assert ANSI not in forced.stdout
