"""K5: cli.py split — parser builders moved to cli_parsers."""
from __future__ import annotations

import argparse
from pathlib import Path

import faraday_ops.cli
import faraday_ops.cli_parsers


def test_cli_py_is_at_most_3720_lines_after_k5():
    cli_path = Path(faraday_ops.cli.__file__)
    line_count = len(cli_path.read_text(encoding="utf-8").splitlines())
    assert line_count <= 3720, f"cli.py has {line_count} lines, expected at most 3720"


def test_the_parser_builders_live_in_cli_parsers():
    moved_names = [
        "_max_steps_type",
        "_tries_type",
        "add_health_parser",
        "add_store_parser",
        "add_learning_parser",
        "add_worker_parser",
        "add_accounts_parser",
        "add_extensions_parser",
        "add_ops_parser",
        "add_desktop_parser",
        "add_setup_parser",
        "add_system_parser",
        "add_plan_parser",
    ]
    for name in moved_names:
        func = getattr(faraday_ops.cli_parsers, name)
        assert func.__module__ == "faraday_ops.cli_parsers", (
            f"{name}.__module__ is {func.__module__!r}, expected 'faraday_ops.cli_parsers'"
        )


def test_build_parser_still_knows_every_command():
    parser = faraday_ops.cli.build_parser()
    assert parser is not None

    # Find the subparsers action (the one with a choices dict)
    subparsers_action = None
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            subparsers_action = action
            break

    assert subparsers_action is not None, "No subparsers action found in build_parser()"
    assert "plan" in subparsers_action.choices, "'plan' not in subparser choices"
    assert "node" in subparsers_action.choices, "'node' not in subparser choices"
    assert "accounts" in subparsers_action.choices, "'accounts' not in subparser choices"