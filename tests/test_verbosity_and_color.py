"""Global verbosity and colour have one contract, proven on captured bytes."""
from __future__ import annotations

import argparse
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


def _check_config(tmp_path: Path) -> Path:
    """Deterministic file+disk checks, and a notification channel that is absent."""
    from faraday_ops import config as config_mod, plugin_api

    site = tmp_path / "site"
    (site / "data").mkdir(parents=True)
    (site / "data" / "shop.db").write_bytes(b"")
    prev = plugin_api.active()
    plugin_api.set_active(plugin_api.load_plugins({}))
    try:
        for spec in config_mod.health_specs({"operator": {"site": {"cwd": str(site)}}}):
            if spec.get("kind") == "file" and spec.get("path"):
                target = Path(spec["path"])
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"")
    finally:
        plugin_api.set_active(prev)
    config = tmp_path / "config.yaml"
    config.write_text(
        "operator:\n"
        f"  site:\n    cwd: {site}\n"
        "  telegram:\n"
        "    env_token: FARADAY_TEST_TOKEN_ABSENT\n"
        "    env_chat_id: FARADAY_TEST_CHAT_ABSENT\n",
        encoding="utf-8",
    )
    return config


def test_every_registered_command_accepts_quiet_and_verbose(tmp_path):
    parser = cli.build_parser()
    sub = next(
        action
        for action in parser._actions
        if isinstance(action, argparse._SubParsersAction)
    )
    for name, child in sub.choices.items():
        options = {
            option for action in child._actions for option in action.option_strings
        }
        assert {"-q", "--quiet", "-v", "--verbose"} <= options, name

        # One run proves both positions: -q before the command, -v after it.
        result = _run("-q", name, "-v", "--help", tmp_path=tmp_path)
        assert result.returncode == 0, (name, result.stderr)
        assert result.stderr == "", name


def test_every_registered_command_accepts_colour_flags_in_both_positions(tmp_path):
    parser = cli.build_parser()
    sub = next(
        action
        for action in parser._actions
        if isinstance(action, argparse._SubParsersAction)
    )
    for name, child in sub.choices.items():
        mode_flag = "--color"
        options = {
            option for action in child._actions for option in action.option_strings
        }
        assert mode_flag in options, name
        assert "--no-color" in options, name

        after = _run(name, f"{mode_flag}=never", "--help", tmp_path=tmp_path)
        before = _run("--color=never", name, "--help", tmp_path=tmp_path)
        no_color = _run(name, "--no-color", "--help", tmp_path=tmp_path)
        for result in (after, before, no_color):
            assert result.returncode == 0, (name, result.stderr)
            assert result.stderr == "", name


def test_short_version_flag_matches_the_long_forms(tmp_path):
    short = _run("-V", tmp_path=tmp_path)
    long = _run("--version", tmp_path=tmp_path)
    command = _run("version", tmp_path=tmp_path)

    assert short.returncode == 0, short.stderr
    assert short.stdout == long.stdout == command.stdout
    assert short.stderr == ""


def test_quiet_is_byte_identical_on_stdout_and_empty_on_stderr(tmp_path):
    config = _check_config(tmp_path)
    plain = _run("--config", str(config), "check", tmp_path=tmp_path)
    quiet = _run("--config", str(config), "check", "-q", tmp_path=tmp_path)

    assert plain.returncode == quiet.returncode == 0
    assert "not set" in plain.stderr
    assert quiet.stderr == ""
    # `check` prints latencies ("HTTP 200 in 15ms"), which differ run to run under
    # load; the claim is that -q changes no other byte of stdout.
    assert _without_timings(quiet.stdout) == _without_timings(plain.stdout)


def _without_timings(text):
    import re

    return re.sub(r"\b\d+(?:\.\d+)?\s?ms\b", "<ms>", text)


def test_quiet_wins_over_verbose(tmp_path):
    plain = _run("version", tmp_path=tmp_path)
    both = _run("version", "-q", "-v", tmp_path=tmp_path)

    assert both.returncode == 0
    assert both.stdout == plain.stdout
    assert both.stderr == ""


def test_verbose_leaves_stdout_identical_and_adds_stderr_lines(tmp_path):
    plain = _run("version", tmp_path=tmp_path)
    for args in (("-v", "version"), ("version", "-v")):
        result = _run(*args, tmp_path=tmp_path)
        assert result.returncode == 0, result.stderr
        assert result.stdout == plain.stdout
        assert result.stderr.strip()
        assert "command=version" in result.stderr


def test_json_stays_valid_and_identical_in_every_verbosity(tmp_path):
    baseline = _run("agents", "--json", tmp_path=tmp_path)
    assert baseline.returncode == 0, baseline.stderr
    expected = json.loads(baseline.stdout)
    for args in (
        ("agents", "--json", "-q"),
        ("agents", "--json", "-v"),
        ("-q", "agents", "--json"),
        ("-v", "agents", "--json"),
    ):
        result = _run(*args, tmp_path=tmp_path)
        assert result.returncode == 0, (args, result.stderr)
        assert json.loads(result.stdout) == expected, args
        assert ANSI not in result.stdout
    assert _run("agents", "--json", "-v", tmp_path=tmp_path).stderr.strip()


def test_brief_and_notify_test_have_json_documents(tmp_path):
    config = _check_config(tmp_path)
    brief = _run("--config", str(config), "brief", "--json", tmp_path=tmp_path)
    assert brief.returncode == 0, brief.stderr
    payload = json.loads(brief.stdout)
    assert payload["persona"] == "nebula"
    assert payload["text"].startswith("Faraday")
    assert payload["sent"] is False

    notify = _run("--config", str(config), "notify-test", "--json", tmp_path=tmp_path)
    assert notify.returncode == 1
    result = json.loads(notify.stdout)
    assert result == {"ok": False, "delivered": False, "reason": result["reason"]}
    assert "not delivered" in result["reason"]


def test_color_always_forces_ansi_in_a_pipe_and_never_wins(tmp_path):
    always = _run("--color=always", "--help", tmp_path=tmp_path)
    never = _run(
        "--color=never", "--help", tmp_path=tmp_path, env_extra={"FORCE_COLOR": "1"}
    )
    auto = _run("--color=auto", "--help", tmp_path=tmp_path)

    assert always.returncode == 0
    assert ANSI in always.stdout
    assert never.returncode == 0
    assert ANSI not in never.stdout
    assert ANSI not in auto.stdout


def test_no_color_beats_color_always(tmp_path):
    result = _run("--color=always", "--no-color", "--help", tmp_path=tmp_path)

    assert result.returncode == 0
    assert ANSI not in result.stdout


def test_explicit_always_beats_no_color_environment(tmp_path):
    result = _run(
        "--color=always", "--help", tmp_path=tmp_path, env_extra={"NO_COLOR": "1"}
    )

    assert result.returncode == 0
    assert ANSI in result.stdout


def test_environment_controls_auto(tmp_path):
    forced = _run("--help", tmp_path=tmp_path, env_extra={"FORCE_COLOR": "1"})
    no_color = _run(
        "--help", tmp_path=tmp_path, env_extra={"NO_COLOR": "1", "FORCE_COLOR": "1"}
    )

    assert ANSI in forced.stdout
    assert ANSI not in no_color.stdout


def test_json_never_gets_ansi_even_with_forced_color(tmp_path):
    for args in (
        ("--color=always", "agents", "--json"),
        ("agents", "--json", "--color=always"),
        ("--no-color", "agents", "--json"),
        ("agents", "--json", "--no-color"),
    ):
        result = _run(*args, tmp_path=tmp_path)
        assert result.returncode == 0, result.stderr
        assert ANSI not in result.stdout
        json.loads(result.stdout)


def test_global_options_are_in_every_completion_script(tmp_path):
    options = dict(completion.global_options(cli.build_parser()))
    for flag in ("-q", "--quiet", "-v", "--verbose", "--color", "--no-color"):
        assert flag in options, flag
    assert "--quiet" in _run("completion", "bash", tmp_path=tmp_path).stdout
    assert "-l quiet" in _run("completion", "fish", tmp_path=tmp_path).stdout
    assert "--verbose" in _run("completion", "zsh", tmp_path=tmp_path).stdout
