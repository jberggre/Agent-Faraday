"""Add box parser to cli_parsers."""
from __future__ import annotations

import argparse


def add_box_parser(sub: argparse._SubParsersAction) -> None:
    """Register the box subcommand and its actions."""
    box = sub.add_parser("box", help="Faraday Box: sandboxed file review and policy enforcement")
    box_sub = box.add_subparsers(dest="action", required=True, metavar="ACTION")

    check = box_sub.add_parser("check", help="classify paths or stdin text against box policy")
    check.add_argument("--json", action="store_true", help="output as JSON")
    check.add_argument("--workspace", default=None, help="workspace directory for path classification")
    check.add_argument("targets", nargs="*", help="paths to classify, or '-' for stdin")

    explain = box_sub.add_parser("explain", help="explain which rule applies to a path")
    explain.add_argument("--json", action="store_true", help="output as JSON")
    explain.add_argument("--workspace", default=None, help="workspace directory for path classification")
    explain.add_argument("path", help="the path to explain")

    status = box_sub.add_parser("status", help="show current box configuration state")
    status.add_argument("--json", action="store_true", help="output as JSON")