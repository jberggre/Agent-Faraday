"""-q and -v are documented as accepted before or after any command's name."""
from __future__ import annotations

import argparse

from faraday_ops import cli


def _nested(parser: argparse.ArgumentParser, path: tuple[str, ...] = ()):
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, child in action.choices.items():
                yield (*path, name), child
                yield from _nested(child, (*path, name))


def test_every_nested_command_accepts_quiet_and_verbose() -> None:
    missing = [
        " ".join(path)
        for path, parser in _nested(cli.build_parser())
        if "-q" not in parser._option_string_actions or "-v" not in parser._option_string_actions
    ]
    assert not missing, f"commands that reject -q/-v after their name: {missing}"


def test_quiet_after_a_nested_command_name_is_not_an_argparse_error(capsys) -> None:
    # Parsing is what failed (exit 2, "unrecognized arguments"); running is not under test.
    args = cli.build_parser().parse_args(["site", "list", "-q"])
    assert args.command == "site" and args.quiet is True


def test_quiet_before_a_nested_command_is_not_overwritten_by_the_nested_default() -> None:
    parser = cli.build_parser()
    assert parser.parse_args(["-q", "site", "list"]).quiet is True
    assert parser.parse_args(["site", "list", "-q"]).quiet is True
    assert parser.parse_args(["site", "list"]).quiet is False
    assert parser.parse_args(["-v", "site", "new", "Foo"]).verbose == 1
