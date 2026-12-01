"""Owner-authored prompt commands for the Faraday REPL."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from . import paths

_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}\Z")
_MAX_BYTES = 16_000


@dataclass(frozen=True)
class CustomCommand:
    name: str
    description: str
    prompt: str


def load(home: Path | None = None) -> dict[str, CustomCommand]:
    """Load bounded markdown prompts from the owner's Faraday home only."""
    directory = (home or paths.home()) / "commands"
    if directory.is_symlink() or not directory.is_dir():
        return {}

    commands: dict[str, CustomCommand] = {}
    try:
        files = sorted(directory.glob("*.md"))
    except OSError:
        return commands

    for path in files:
        name = path.stem
        if not _NAME.fullmatch(name) or path.is_symlink():
            continue
        try:
            if not path.is_file() or path.stat().st_size > _MAX_BYTES:
                continue
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue

        lines = text.splitlines()
        description = ""
        if lines and lines[0] == "---":
            closing = next(
                (index for index in range(1, len(lines)) if lines[index] == "---"),
                None,
            )
            if closing is not None:
                header = lines[1:closing]
                if len(header) == 1 and header[0].startswith("description:"):
                    description = header[0][len("description:") :].strip()
                lines = lines[closing + 1 :]

        prompt = "\n".join(lines).strip()
        if prompt:
            commands[name] = CustomCommand(name, description, prompt)
    return commands


def expand(command: CustomCommand, arguments: str) -> str:
    """Insert typed text literally, without parsing or re-expanding it."""
    if "$ARGUMENTS" in command.prompt:
        return command.prompt.replace("$ARGUMENTS", arguments)
    if arguments:
        return f"{command.prompt}\n\n{arguments}"
    return command.prompt
