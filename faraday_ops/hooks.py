"""Lifecycle hooks: the owner's own commands around the CLI's decision points.

Faraday has exactly two actions a hook can bracket, so there are exactly four
events and no second model of the turn:

* ``pre_turn`` / ``post_turn`` — one delegated answer, the body of ``repl.turn``.
  A failing ``pre_turn`` refuses the turn before a provider is called and before
  a step is spent.
* ``pre_command`` / ``post_command`` — one policy-checked slash command, which is
  this CLI's tool-use path: every mutating command clears ``Session.check``
  before it runs (``/memory set``, ``/cad``, ``/delegate``, ``/rewind``, ...),
  and only those commands are bracketed.

A hook is argv, never a shell string, like every other command in this
repository. Its stdin is one JSON object describing the event, its cwd is the
session's, and ``FARADAY_HOOK_EVENT`` names the event. A non-zero exit on a
``pre`` event refuses the guarded action and the hook's own output becomes the
refusal; a non-zero exit on a ``post`` event is reported and changes nothing. A
hook that is missing, crashes or times out is a message, never an exception.

Absent config is inert: no ``hooks`` key means nothing runs and nothing is added
to any output. The shape is::

    hooks:
      pre_turn:
        - command: ["scripts/audit.sh"]
          timeout_s: 30
      post_command:
        - command: ["/home/me/bin/notify", "--event", "command"]
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from dataclasses import dataclass
from typing import Any

from . import childenv

from . import config as config_mod

EVENTS = ("pre_turn", "post_turn", "pre_command", "post_command", "pre_tool", "post_tool")
# A pre event has a veto; a post event is a notification after the fact.
BLOCKING = frozenset({"pre_turn", "pre_command", "pre_tool"})
# Claude Code's event names, accepted so its hook configs work unchanged.
ALIASES = {"pretooluse": "pre_tool", "posttooluse": "post_tool"}
DEFAULT_TIMEOUT_S = 30.0
# Claude Code's tool names for each workbench tool, so a ported matcher such as
# "Bash" or "Write|Edit" guards the same action here instead of never firing.
CLAUDE_TOOL_NAMES: dict[str, tuple[str, ...]] = {
    "shell_run": ("Bash",),
    "test_run": ("Bash",),
    "git_commit": ("Bash",),
    "fs_write": ("Write",),
    "fs_patch": ("Edit",),
    "fs_multi_edit": ("Edit", "MultiEdit"),
    "fs_read": ("Read",),
    "fs_list": ("LS",),
    "fs_glob": ("Glob",),
    "fs_search": ("Grep",),
    "web_fetch": ("WebFetch",),
    "todo_write": ("TodoWrite",),
    "agent_spawn": ("Task",),
}
# Workbench tools a matcher is checked against when the config is read.
KNOWN_TOOLS = (
    *CLAUDE_TOOL_NAMES,
    "mcp_call",
    "site_create",
    "skill_load",
    "git_status",
    "git_diff",
    "git_log",
    "git_commit",
)


def tool_names(tool: str, tool_input: Any = None) -> list[str]:
    """Every name a hook matcher may use for this call: Faraday's and Claude's.

    `mcp_call` of `server.tool` is also `mcp__server__tool`, Claude's form.
    """
    names = [tool, *CLAUDE_TOOL_NAMES.get(tool, ())]
    if tool == "mcp_call" and isinstance(tool_input, dict):
        target = str(tool_input.get("tool") or "").strip()
        if target:
            server, dot, name = target.partition(".")
            names.append(f"mcp__{server}__{name}" if dot else f"mcp__{target}")
    return names
MAX_OUTPUT = 2000


@dataclass(frozen=True)
class Hook:
    event: str
    argv: tuple[str, ...]
    timeout_s: float = DEFAULT_TIMEOUT_S
    # Claude Code shape: a regex on the tool name ("" or "*" is every tool),
    # and only exit status 2 blocks. Faraday's own flat shape blocks on any
    # non-zero exit and has no matcher.
    matcher: str = ""
    claude: bool = False

    def matches(self, tool: str, tool_input: Any = None) -> bool:
        if self.matcher in ("", "*"):
            return True
        names = tool_names(tool or "", tool_input) if self.claude else [tool or ""]
        try:
            return any(re.fullmatch(self.matcher, name) is not None for name in names)
        except re.error:
            return False


def _matches_nothing(matcher: str) -> bool:
    """True when a matcher can never fire for any workbench tool."""
    if matcher in ("", "*"):
        return False
    samples = [name for tool in KNOWN_TOOLS for name in tool_names(tool)]
    samples += ["mcp__server__tool"]
    try:
        pattern = re.compile(matcher)
    except re.error:
        return True
    if any(pattern.fullmatch(name) for name in samples):
        return False
    # A specific MCP tool (mcp__mail__send) cannot be listed ahead of time.
    return not matcher.startswith("mcp__")


def _claude_entries(name: str, entries: list[Any], problems: list[str]) -> list[Hook]:
    """`[{matcher, hooks: [{type: command, command: "<string>", timeout}]}]`."""
    found: list[Hook] = []
    for index, group in enumerate(entries):
        where = f"hooks.{name}[{index}]"
        matcher = str(group.get("matcher") or "") if isinstance(group, dict) else ""
        for inner, hook in enumerate(group.get("hooks") or [] if isinstance(group, dict) else []):
            command = hook.get("command") if isinstance(hook, dict) else None
            if not isinstance(command, str) or not command.strip():
                problems.append(f"{where}.hooks[{inner}]: command must be a non-empty string")
                continue
            try:
                argv = tuple(shlex.split(command))
                timeout_s = float(hook.get("timeout", DEFAULT_TIMEOUT_S))
            except (ValueError, TypeError) as exc:
                problems.append(f"{where}.hooks[{inner}]: {exc}")
                continue
            found.append(Hook(name, argv, timeout_s, matcher=matcher, claude=True))
        if name in ("pre_tool", "post_tool") and _matches_nothing(matcher):
            problems.append(
                f"{where}: matcher {matcher!r} matches no workbench tool, so this hook never runs"
            )
    return found


def read(cfg: dict[str, Any]) -> tuple[dict[str, list[Hook]], list[str]]:
    """The configured hooks by event, plus one line per thing ignored.

    Malformed entries are reported, not raised: a typo in config must cost a
    message, not the session.
    """
    raw = config_mod.get(cfg, "hooks", default=None)
    if raw is None:
        return {}, []
    if not isinstance(raw, dict):
        return {}, ["hooks: expected a mapping of event to a list of hooks"]
    hooks: dict[str, list[Hook]] = {}
    problems: list[str] = []
    for event, entries in raw.items():
        name = str(event).strip().lower()
        name = ALIASES.get(name, name)
        if name not in EVENTS:
            problems.append(
                f"hooks: unknown event {event!r}; known events are {', '.join(EVENTS)}"
            )
            continue
        if not isinstance(entries, list):
            problems.append(f"hooks.{name}: expected a list of hooks")
            continue
        if entries and all(isinstance(e, dict) and "hooks" in e for e in entries):
            hooks.setdefault(name, []).extend(_claude_entries(name, entries, problems))
            continue
        for index, entry in enumerate(entries):
            where = f"hooks.{name}[{index}]"
            command = entry.get("command") if isinstance(entry, dict) else None
            if (
                not isinstance(command, list)
                or not command
                or not all(isinstance(part, str) and part for part in command)
            ):
                problems.append(f"{where}: command must be a non-empty argv list")
                continue
            try:
                timeout_s = float(entry.get("timeout_s", DEFAULT_TIMEOUT_S))
            except (TypeError, ValueError):
                problems.append(f"{where}: timeout_s must be a number")
                continue
            if timeout_s <= 0:
                problems.append(f"{where}: timeout_s must be positive")
                continue
            hooks.setdefault(name, []).append(Hook(name, tuple(command), timeout_s))
    return hooks, problems


def _tail(text: str, limit: int = MAX_OUTPUT) -> str:
    raw = (text or "").strip()
    if len(raw) <= limit:
        return raw
    return "…" + raw[-limit:]


def _failure(event: str, name: str, reason: str, output: str) -> str:
    line = f"[hook {event}] {name} {reason}"
    return f"{line}: {output}" if output else line


def run(
    cfg: dict[str, Any],
    event: str,
    payload: dict[str, Any] | None = None,
    *,
    cwd: str | os.PathLike[str] = ".",
) -> dict[str, Any]:
    """Run one event's hooks and report, without ever raising for a hook.

    `blocked` is true only for a failing ``pre`` event; `message` is then the
    refusal sentence and carries the hook's own words.
    """
    if event not in EVENTS:
        raise ValueError(f"unknown hook event {event!r}; known: {', '.join(EVENTS)}")
    hooks, problems = read(cfg)
    notices = list(problems)
    failures: list[str] = []
    ran = 0
    body = {"event": event, **(payload or {})}
    tool = str(body.get("tool_name") or "")
    tool_input = body.get("tool_input")
    for hook in hooks.get(event, []):
        if not hook.matches(tool, tool_input):
            continue
        ran += 1
        name = shlex.join(hook.argv)[:120]
        try:
            completed = subprocess.run(
                list(hook.argv),
                cwd=str(cwd),
                input=json.dumps(body, default=str),
                capture_output=True,
                text=True,
                timeout=hook.timeout_s,
                env={**childenv.scrubbed(), "FARADAY_HOOK_EVENT": event},
                check=False,
            )
        except subprocess.TimeoutExpired:
            failures.append(_failure(event, name, f"timed out after {hook.timeout_s:g}s", ""))
            continue
        except (OSError, ValueError) as exc:
            failures.append(_failure(event, name, f"could not start ({exc})", ""))
            continue
        output = _tail((completed.stdout or "") + (completed.stderr or ""))
        if hook.claude and completed.returncode not in (0, 2):
            # Claude semantics: only exit 2 blocks; other failures are notices.
            notices.append(_failure(event, name, f"exited {completed.returncode} (not blocking)", output))
            continue
        if completed.returncode != 0:
            failures.append(_failure(event, name, f"exited {completed.returncode}", output))
        elif output:
            notices.append(f"[hook {event}] {name}: {output}")
    notices.extend(failures)
    blocked = bool(failures) and event in BLOCKING
    return {
        "event": event,
        "ran": ran,
        "ok": not failures,
        "blocked": blocked,
        "notices": notices,
        "failures": failures,
        "message": ("refused by hook " + "; ".join(failures)) if blocked else "",
    }
