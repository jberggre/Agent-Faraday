"""Plugin command dispatch: lookup, clash reporting, CLI and REPL integration."""
from __future__ import annotations

import io
import sys
from collections.abc import Iterable
from contextlib import redirect_stderr, redirect_stdout
from contextvars import ContextVar
from typing import Any

from . import plugin_api

_repl_cfg: ContextVar[dict[str, Any] | None] = ContextVar("faraday_repl_cfg", default=None)


def current_repl_cfg() -> dict[str, Any] | None:
    """Return the active REPL state config during a `run_in_repl` invocation, if any."""
    return _repl_cfg.get()


def lookup(name: str) -> plugin_api.CommandEntry | None:
    """Return the plugin command entry for *name*, or None."""
    return plugin_api.active().commands.get(name)


def report_clashes(registry: plugin_api.Registry, core_names: Iterable[str]) -> list[str]:
    """For each registered command whose name is in *core_names*, report the clash.

    Appends {"name": entry.plugin, "ok": False, "error": message} to registry.report
    unless an equal row is already there. Returns all messages.
    """
    core_set = set(core_names)
    messages: list[str] = []
    for name, entry in registry.commands.items():
        if name in core_set:
            message = f"command {name!r} ({entry.plugin}) clashes with a core command; the core command is used"
            row = {"name": entry.plugin, "ok": False, "error": message}
            if row not in registry.report:
                registry.report.append(row)
            messages.append(message)
    return messages


def run(entry: plugin_api.CommandEntry, argv: list[str]) -> int:
    """Run a plugin command handler. Returns exit code. On exception, prints one line to stderr and returns 1."""
    try:
        result = entry.handler(list(argv))
        if isinstance(result, dict):
            output = str(result.get("output") or "")
            if output:
                print(output, end="" if output.endswith("\n") else "\n")
            return 0 if result.get("ok") else 1
        return int(result or 0)
    except Exception as exc:  # noqa: BLE001 - a plugin command must not crash the caller
        print(f"[faraday] plugin command {entry.name!r} ({entry.plugin}) failed: {exc}", file=sys.stderr)
        return 1


def dispatch_argv(argv: list[str], core_names: Iterable[str]) -> int | None:
    """Walk argv like cli._rewrite_dir_shortcut. At the first non-flag token:
    - return None if it is in core_names or equals "repl"
    - return None if no plugin command has that name
    - otherwise return run(entry, argv[index + 1:])

    Flags before the name (--config, --color take a value; other -tokens are skipped)
    are passed to the handler unchanged, in front of its own arguments.
    """
    core_set = set(core_names)
    pre_flags: list[str] = []
    i = 0
    while i < len(argv):
        token = argv[i]
        if token in ("--config", "--color"):
            pre_flags.append(token)
            if i + 1 < len(argv):
                pre_flags.append(argv[i + 1])
            i += 2
            continue
        if token.startswith("-"):
            pre_flags.append(token)
            i += 1
            continue
        # First non-flag token
        if token in core_set or token == "repl":
            return None
        entry = plugin_api.active().commands.get(token)
        if entry is None:
            return None
        return run(entry, pre_flags + argv[i + 1:])
    return None


def as_repl_result(value: Any, output: str = "") -> dict[str, Any]:
    """Normalise a handler return value into the REPL result shape."""
    if isinstance(value, dict):
        result = dict(value)
        result.setdefault("ok", True)
        result.setdefault("output", output)
        result.setdefault("exit", False)
        return result
    # int or None
    return {"ok": value in (None, 0), "output": output, "exit": False}


def run_in_repl(
    name: str, args: list[str], *, cfg: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """Run a plugin command in the REPL, capturing stdout+stderr. Returns None if no such command."""
    entry = plugin_api.active().commands.get(name)
    if entry is None:
        return None
    buffer = io.StringIO()
    token = _repl_cfg.set(cfg)
    try:
        with redirect_stdout(buffer), redirect_stderr(buffer):
            result = entry.handler(list(args))
        return as_repl_result(result, buffer.getvalue())
    except Exception as exc:  # noqa: BLE001 - a plugin command must not crash the REPL
        return {"ok": False, "output": f"{type(exc).__name__}: {exc}", "exit": False}
    finally:
        _repl_cfg.reset(token)


def help_lines() -> list[str]:
    """Return sorted help lines for all active plugin commands."""
    commands = plugin_api.active().commands
    lines = [f"  /{name}  {entry.help}" for name, entry in sorted(commands.items())]
    return lines