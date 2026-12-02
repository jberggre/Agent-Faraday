"""Tool arguments a model sent in nearly the right shape, put right before anything looks at them.

Only the shape changes: a list sent as its JSON text, or one edit sent without its list. What the owner is
asked to approve, what the rules see and what runs are all the repaired arguments.
"""
from __future__ import annotations

import json
import re
import shlex
from typing import Any

ARGV_TOOLS = frozenset({"shell_run", "proc_start"})


def _listed(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


_OPERATOR = re.compile(r"^(?:\d?[<>]{1,2}&?\d?|&?>|[|&;]+)$")


def _needs_shell(text: str) -> bool:
    """Does this command line use a pipe, a redirect, a glob or a variable outside quotes?"""
    try:
        lexer = shlex.shlex(text, posix=False, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return False
    return any(
        _OPERATOR.match(token) or (token[:1] not in "'\"" and re.search(r"[*?$`]", token)) for token in tokens
    )


def repair(name: str, args: dict[str, Any], *, sandboxed: bool = False) -> dict[str, Any]:
    """`sandboxed`: a bash script is allowed here, so shell syntax in command text may become one."""
    if name == "fs_multi_edit":
        return _edits(args)
    if name == "todo_write":
        return _todos(args)
    command = args.get("command")
    if name == "shell_run" and sandboxed and isinstance(command, str) and not args.get("argv") and not args.get("script"):
        if _needs_shell(command):
            return {**{k: v for k, v in args.items() if k not in ("command", "argv")}, "script": command}
    argv = args.get("argv")
    if name in ARGV_TOOLS and isinstance(argv, str) and argv.strip():
        if argv.lstrip().startswith("["):
            found = _listed(argv)
            if isinstance(found, list) and all(isinstance(part, str) for part in found):
                return {**args, "argv": found}
            return args
        try:
            return {**args, "argv": shlex.split(argv)}
        except ValueError:
            return args
    return args


def _edits(args: dict[str, Any]) -> dict[str, Any]:
    edits = args.get("edits")
    if isinstance(edits, str):
        edits = _listed(edits)
    if isinstance(edits, dict):
        edits = [edits]
    if edits is None and "edits" not in args and "old" in args and "new" in args:
        rest = {key: value for key, value in args.items() if key not in ("old", "new")}
        return {**rest, "edits": [{"old": args["old"], "new": args["new"]}]}
    return {**args, "edits": edits} if isinstance(edits, list) else args


def _todos(args: dict[str, Any]) -> dict[str, Any]:
    """Measured 2026-12-01: a local model sent `items"` (a stray quote in the key) with the list as text, eight times."""
    key = next((k for k in args if k.strip('"\' ') == "items"), None)
    if key is None:
        return args
    items = args[key]
    if isinstance(items, str):
        items = _listed(items)
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list):
        return args
    return {**{k: v for k, v in args.items() if k != key}, "items": items}
