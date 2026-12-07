"""One decision about ANSI colour for every surface.

The CLI itself writes JSON and plain text, but `--help` is styled and Rich (the
console, the dashboard) reads the same environment. Rather than sprinkling
`isatty()` checks through argparsers and printers, this module answers the
question once.

Resolution order, highest first:

1. `--no-color` (or `--color=never`) disables.
2. `--color=always` enables, even in a pipe and even with `NO_COLOR` set: an
   explicit command-line request is the operator's last word.
3. `--color=auto` (the default) consults the environment:
   a non-empty `NO_COLOR` disables, `FORCE_COLOR=0` disables, any other
   non-empty `FORCE_COLOR` enables.
4. Otherwise colour is on only when the stream is a terminal.

`apply()` is the process-entry hook: it records the decision and exports it for
Rich and for child processes (git, offload agents) through `NO_COLOR` /
`FORCE_COLOR`. `configure()` is the in-process hook for tests and for the help
formatter, and never mutates the environment.
"""
from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from typing import TextIO

from . import plugin_api

_cli_no_color = False
_cli_choice: str | None = None
CHOICES = ("auto", "always", "never")


def _own_color_commands() -> frozenset[str]:
    return getattr(plugin_api.provided("shop_color"), "OWN_COLOR_COMMANDS", frozenset())


def __getattr__(name: str) -> frozenset[str]:
    if name == "OWN_COLOR_COMMANDS":
        return _own_color_commands()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

BOLD_CYAN = "\x1b[1;36m"
RESET = "\x1b[0m"
HEADINGS = ("positional arguments:", "options:", "optional arguments:")


def _command_at(tokens: list[str]) -> int | None:
    """Index of the subcommand, skipping options and their values."""
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "--":
            return None
        if token in ("--config", "--color"):
            index += 2
            continue
        if token.startswith("-"):
            index += 1
            continue
        return index
    return None


def from_argv(argv: Sequence[str]) -> tuple[bool, str | None]:
    """Read the colour flags wherever they appear, before argparse can exit.

    Colour mode is accepted before or after the subcommand. A command in
    `OWN_COLOR_COMMANDS` owns `--color` for its own argument; its mode flag is
    `--color-mode`, so a `--color` after that command is deliberately not read
    as a mode.

    Stops at `--`, so a payload that happens to look like a flag is not read
    as one. An invalid value is left to argparse to report.
    """
    no_color = False
    choice: str | None = None
    tokens = list(argv)
    own_color_commands = _own_color_commands()
    command_at = _command_at(tokens)
    command = tokens[command_at] if command_at is not None else None
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "--":
            break
        if token == "--config" and index + 1 < len(tokens):
            index += 2
            continue
        if token == "--no-color":
            no_color = True
        elif token in ("--color", "--color-mode"):
            if (
                token == "--color"
                and command in own_color_commands
                and command_at is not None
                and index > command_at
            ):
                index += 2 if index + 1 < len(tokens) else 1
                continue
            if index + 1 < len(tokens):
                choice = tokens[index + 1]
                index += 2
                continue
        # `--color-mode=` is never such a command's argument, so only `--color=`
        # needs the after-the-subcommand guard; the parentheses say which
        # operand the `and` belongs to.
        elif token.startswith("--color-mode=") or (
            token.startswith("--color=")
            and not (
                command in own_color_commands
                and command_at is not None
                and index > command_at
            )
        ):
            choice = token.split("=", 1)[1]
        index += 1
    return no_color, choice


def configure(no_color: bool = False, choice: str | None = None) -> None:
    """Remember the per-invocation flags; environment rules still apply to auto."""
    global _cli_no_color, _cli_choice
    _cli_no_color = bool(no_color)
    _cli_choice = choice if choice in CHOICES else None


def explicit_choice() -> str | None:
    """The command-line choice, with `--no-color` normalised to `never`."""
    if _cli_no_color:
        return "never"
    return _cli_choice


def mode() -> str:
    """`always`, `never` or `auto`, for diagnostics."""
    return explicit_choice() or "auto"


def forced() -> bool:
    value = os.environ.get("FORCE_COLOR", "")
    return value != "" and value != "0"


def stream_is_tty(stream: TextIO | None = None) -> bool:
    target = stream if stream is not None else sys.stdout
    try:
        return bool(target.isatty())
    except (AttributeError, ValueError):
        return False


def enabled(stream: TextIO | None = None) -> bool:
    """Whether ANSI styling may be written to this stream right now."""
    choice = explicit_choice()
    if choice == "never":
        return False
    if choice == "always":
        return True
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR", "") == "0":
        return False
    if forced():
        return True
    return stream_is_tty(stream)


def apply(no_color: bool = False, choice: str | None = None) -> bool:
    """Settle the decision for the whole process and its children."""
    configure(no_color, choice)
    on = enabled()
    if explicit_choice() == "always":
        on = True
    if on:
        if forced() or explicit_choice() == "always":
            os.environ["FORCE_COLOR"] = "1"
        os.environ.pop("NO_COLOR", None)
    else:
        os.environ["NO_COLOR"] = "1"
        os.environ.pop("FORCE_COLOR", None)
    return on


def help_text(text: str, stream: TextIO | None = None) -> str:
    """Style the headings of argparse's help, or return it untouched.

    Formatting happens before this runs, so wrapping and column widths are not
    affected; only the two heading forms argparse emits are coloured.
    """
    if not enabled(stream):
        return text
    lines: list[str] = []
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("usage: "):
            lines.append(line.replace("usage: ", f"{BOLD_CYAN}usage:{RESET} ", 1))
        elif stripped in HEADINGS:
            newline = "\n" if line.endswith("\n") else ""
            lines.append(f"{BOLD_CYAN}{stripped}{RESET}{newline}")
        else:
            lines.append(line)
    return "".join(lines)
