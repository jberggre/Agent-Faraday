"""Box CLI entry point wrapper."""
from __future__ import annotations

import argparse
from typing import Any

from .box.cli import cmd_box


def cmd_box_entry(cfg: dict[str, Any], args: argparse.Namespace) -> int:
    """Delegate to faraday_ops.box.cli.cmd_box."""
    return cmd_box(cfg, args)