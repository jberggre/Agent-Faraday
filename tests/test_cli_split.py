"""K5/K6/K7: cli.py split — parser builders to cli_parsers, connection commands to cli_connections, upkeep commands to cli_upkeep."""
from __future__ import annotations

import argparse
from pathlib import Path

import faraday_ops.cli
import faraday_ops.cli_connections
import faraday_ops.cli_parsers
import faraday_ops.cli_upkeep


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


def test_cli_py_is_at_most_2760_lines_after_k6():
    cli_path = Path(faraday_ops.cli.__file__)
    line_count = len(cli_path.read_text(encoding="utf-8").splitlines())
    assert line_count <= 2760, f"cli.py has {line_count} lines, expected at most 2760"


def test_the_connection_commands_live_in_cli_connections():
    moved_names = [
        "_accounts_plain",
        "_any_drift",
        "_google_plain",
        "_google_start",
        "_node_client",
        "_node_files",
        "_node_target",
        "_node_token_arg",
        "_planned_state",
        "_print_market",
        "_print_rows",
        "_split_targets",
        "cmd_accounts",
        "cmd_acp",
        "cmd_connect",
        "cmd_connectors",
        "cmd_google",
        "cmd_market",
        "cmd_node",
        "cmd_outbox",
    ]
    for name in moved_names:
        func = getattr(faraday_ops.cli_connections, name)
        assert func.__module__ == "faraday_ops.cli_connections", (
            f"{name}.__module__ is {func.__module__!r}, expected 'faraday_ops.cli_connections'"
        )
    assert faraday_ops.cli._COMMANDS["node"] is faraday_ops.cli_connections.cmd_node


def test_cli_py_is_at_most_1990_lines_after_k7():
    cli_path = Path(faraday_ops.cli.__file__)
    line_count = len(cli_path.read_text(encoding="utf-8").splitlines())
    assert line_count <= 1990, f"cli.py has {line_count} lines, expected at most 1990"


def test_the_upkeep_commands_live_in_cli_upkeep():
    moved_names = [
        "_backup_extra_files",
        "_confirm_installers",
        "_memory_export",
        "_site_backup",
        "cmd_agents",
        "cmd_backup",
        "cmd_desktop",
        "cmd_memory",
        "cmd_nightshift",
        "cmd_offload",
        "cmd_rollback",
        "cmd_site",
        "cmd_units",
        "cmd_watch",
    ]
    for name in moved_names:
        func = getattr(faraday_ops.cli_upkeep, name)
        assert func.__module__ == "faraday_ops.cli_upkeep", (
            f"{name}.__module__ is {func.__module__!r}, expected 'faraday_ops.cli_upkeep'"
        )
    assert faraday_ops.cli._site_backup is faraday_ops.cli_upkeep._site_backup