"""One interactive turn: mode, approval, budget, checkpoint, failover.

Three separate things get confused in most harnesses, so they are separate here:

* **Mode** is what the session may do at all. `plan` cannot mutate anything; a
  refusal is a return value, not an exception the caller can swallow.
* **Permission tier** is what a mutation costs. `smart` auto-approves edits and
  safe reads, asks about an unknown shell command or a network call. `manual`
  asks about everything but a read. `yolo` is for an unattended run and is still
  bounded by the step and runtime budget and by an immutable deny list.
* **Budget** is the hard stop. `yolo` is not unlimited: it spends steps and
  wall-clock until one runs out, then the turn ends.

The deny list is code, not a prompt. It is checked in every mode, including
`yolo`, because a scheduled run with a spent budget is still a scheduled run.

Session rules (`--allow`, `--deny`, `/allow`, `/deny`) narrow or relax one tier
for one process. A rule is `kind:substring` or a bare substring; deny rules are
checked before allow rules, both after the code deny list and after plan mode,
so no rule can unlock what the harness itself forbids. They arrive from argv
and the console only — never from config, which a daemon can edit.

`undo` is a checkpoint of the files the turn can touch — the dirty files and the
untracked ones — not `git checkout -- .`. Reverting the whole worktree would
throw away edits that were there before the turn, which is not "undo the turn".
"""
from __future__ import annotations

import contextlib
import filecmp
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import journal as journal_mod
from . import memoryfiles as memoryfiles_mod
from . import paths

MODES = ("plan", "build")
PERMISSIONS = ("smart", "manual", "full_access", "yolo")
# The kinds a session rule may name; anything else before a colon is a path or
# command that happens to contain one.
RULE_KINDS = ("read", "write", "shell", "network")
DEFAULT_MAX_STEPS = 25
DEFAULT_RUNTIME_S = 40 * 60.0
CHECKPOINT_DIR = "checkpoints"
MAX_STORED_BYTES = 2_000_000
# One checkpoint copies at most this much; the rest is recorded as skipped, and
# a skipped path is never touched by a restore. A turn in a repo with thousands
# of untracked files must not cost gigabytes of copies on its critical path.
CHECKPOINT_MAX_FILES = 50
CHECKPOINT_MAX_BYTES = 50_000_000
# Older checkpoints are deleted after each new one; `/rewind` reaches this far.
CHECKPOINT_KEEP = 20
CHECKPOINT_ID_RE = re.compile(r"^\d{8}T\d{6}-[0-9a-f]{6}$")
SESSION_FORMAT = 1
SESSION_ID_RE = re.compile(r"^fs-[0-9a-f]{12}$")
SESSION_MAX_MESSAGES = 200
SAFE_SHELL_PREFIXES = (
    "ls",
    "cat",
    "pwd",
    "head",
    "tail",
    "wc",
    "rg",
    "grep",
    "git status",
    "git diff",
    "git log",
    "git show",
    "pytest",
    "python -m pytest",
    "ruff",
    "python -m ruff",
    "python -m faraday_ops",
)

# (rule, reason). The rule names what is refused; the matching is structured
# (argv[0] plus normalised flags, see `denied_reason`) rather than a substring,
# so `rm -fr /` is caught and `grep shutdown log.txt` is not. Checked in every
# mode. Adding a rule is a code change on purpose: a config file a daemon can
# edit is not a safety boundary.
DENY_RULES: tuple[tuple[str, str], ...] = (
    ("rm -rf /", "recursive delete of the filesystem root"),
    ("mkfs", "formatting a filesystem"),
    ("dd if=", "raw disk write"),
    ("dd of=/dev/", "raw disk write"),
    ("shutdown", "powering the machine off"),
    ("reboot", "rebooting the machine"),
    ("poweroff", "powering the machine off"),
    ("chmod -R 777 /", "world-writable filesystem root"),
    (":(){", "fork bomb"),
    ("systemctl", "the system bus; this harness only drives systemctl --user"),
    ("/etc/systemd/", "system units need a human"),
    ("> /dev/sd", "raw disk write"),
    ("curl | sh", "piping a download into a shell"),
    ("wget | sh", "piping a download into a shell"),
    ("git push --force", "rewriting a remote"),
)
_DENY_REASON = dict(DENY_RULES)
# Commands that run the command after them; the deny rules look through them.
_WRAPPERS: dict[str, frozenset[str]] = {
    # wrapper -> its options that take a separate value
    "sudo": frozenset({"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U"}),
    "doas": frozenset({"-u", "-C"}),
    "env": frozenset({"-u", "-C", "-S"}),
    "nohup": frozenset(),
    "nice": frozenset({"-n"}),
    "ionice": frozenset({"-c", "-n", "-p"}),
    "timeout": frozenset({"-s", "-k"}),
    "xargs": frozenset({"-I", "-n", "-P", "-L", "-s", "-d", "-E", "-a"}),
    "exec": frozenset(),
    "command": frozenset(),
    "builtin": frozenset(),
    "time": frozenset(),
    "stdbuf": frozenset({"-i", "-o", "-e"}),
    "watch": frozenset({"-n", "-d"}),
}
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "fish"})
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_PIPE_TO_SHELL = re.compile(
    r"\b(curl|wget)\b[^|;&\n]*\|\s*(?:sudo\s+(?:-\S+\s+)*)?(?:\S*/)?(?:ba|z|da|k|fi)?sh\b"
)
_RAW_DISK_REDIRECT = re.compile(r">\s*/dev/(sd|hd|vd|nvme|mmcblk|xvd)")
_ROOT_TARGETS = frozenset({"/", "/*", "/.", "/./", "//"})


class SessionError(RuntimeError):
    """The session was asked for something it cannot represent."""


def new_session_id() -> str:
    """A short, filename-safe id the owner can type into `--resume`."""
    return f"fs-{uuid.uuid4().hex[:12]}"


def session_path(session_id: str, *, directory: str | os.PathLike[str] | None = None) -> Path:
    """Resolve one session record, refusing anything that is not a session id.

    The id reaches this function from argv, so it is validated before it is
    joined to a path. A traversal attempt is an input error, not a missing file.
    """
    text = str(session_id or "").strip().lower()
    if not SESSION_ID_RE.fullmatch(text):
        raise SessionError(
            f"invalid session id {session_id!r}; ids look like fs-0123456789ab"
        )
    root = Path(directory).expanduser() if directory else paths.sessions_dir()
    return root / f"{text}.json"


def clean_session(record: dict[str, Any]) -> dict[str, Any]:
    """Bound a record before it is written; the newest messages are the useful ones."""
    payload = dict(record)
    messages = list(payload.get("transcript") or [])
    if len(messages) > SESSION_MAX_MESSAGES:
        messages = messages[-SESSION_MAX_MESSAGES:]
        payload["truncated"] = True
    payload["transcript"] = messages
    while messages and len(json.dumps(payload, default=str)) > MAX_STORED_BYTES:
        # Drop the oldest non-system message first. The goal/head is preserved
        # when it is a system message, matching compaction's own invariant.
        index = next(
            (i for i, message in enumerate(messages) if message.get("role") != "system"),
            0,
        )
        messages.pop(index)
        payload["truncated"] = True
    if len(json.dumps(payload, default=str)) > MAX_STORED_BYTES:
        raise SessionError("session record is larger than the persistence budget")
    return payload


def save_session(
    record: dict[str, Any],
    *,
    directory: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Write one session atomically, mode 600, and return its path and id."""
    session_id = str(record.get("id") or "")
    target = session_path(session_id, directory=directory)
    payload = clean_session({**record, "format": SESSION_FORMAT})
    target.parent.mkdir(parents=True, exist_ok=True)
    # A unique 0600 temp per writer: a console and a delegated `repl --exec`
    # saving the same id must not interleave on one shared `.tmp`.
    memoryfiles_mod.write_private(target, json.dumps(payload, indent=2, default=str))
    return {"ok": True, "id": session_id, "path": str(target)}


def load_session(
    session_id: str,
    *,
    directory: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Read one session. A corrupt or missing record is a clear refusal."""
    target = session_path(session_id, directory=directory)
    try:
        record = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SessionError(f"no session {session_id!r} at {target}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise SessionError(f"cannot read session {session_id!r}: {exc}") from exc
    if not isinstance(record, dict) or record.get("id") != session_id:
        raise SessionError(f"session {session_id!r} has an invalid record")
    if int(record.get("format") or 0) != SESSION_FORMAT:
        raise SessionError(f"session {session_id!r} uses an unknown format")
    return record


def latest_session(*, directory: str | os.PathLike[str] | None = None) -> str:
    """The most recently updated id, so `--resume` alone is useful."""
    root = Path(directory).expanduser() if directory else paths.sessions_dir()
    candidates = sorted(root.glob("fs-*.json")) if root.is_dir() else []
    valid = [path for path in candidates if SESSION_ID_RE.fullmatch(path.stem)]
    if not valid:
        raise SessionError(f"no saved sessions in {root}")
    return max(valid, key=lambda path: path.stat().st_mtime).stem


def list_sessions(
    limit: int = 10, *, directory: str | os.PathLike[str] | None = None
) -> list[dict[str, Any]]:
    """Recent sessions, newest first, without leaking their transcripts."""
    root = Path(directory).expanduser() if directory else paths.sessions_dir()
    rows: list[dict[str, Any]] = []
    for path in sorted(root.glob("fs-*.json"), key=lambda item: item.stat().st_mtime, reverse=True)[
        : max(1, limit)
    ]:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        rows.append(
            {
                "id": str(record.get("id") or path.stem),
                "updated_at": record.get("updated_at"),
                "cwd": record.get("cwd"),
                "turns": sum(
                    1
                    for message in record.get("transcript") or []
                    if message.get("role") == "user"
                ),
                "truncated": bool(record.get("truncated")),
            }
        )
    return rows


@dataclass(frozen=True)
class Decision:
    allowed: bool
    ask: bool = False
    reason: str = ""
    rule: str = ""

    @property
    def ok(self) -> bool:
        return self.allowed and not self.ask

    def as_dict(self) -> dict[str, Any]:
        return {"allowed": self.allowed, "ask": self.ask, "reason": self.reason, "rule": self.rule}


def normalize_mode(value: str) -> str:
    lowered = (value or "").strip().lower()
    if lowered in ("plan", "read", "readonly", "read-only"):
        return "plan"
    if lowered in ("build", "write", "edit"):
        return "build"
    raise SessionError(f"mode must be one of {', '.join(MODES)}")


def normalize_rule(value: str) -> str:
    """Lowercase one `kind:substring` rule, refusing an empty pattern.

    A prefix that is not a kind is part of the text (`docs:notes.md` is a path),
    so only a known kind with a colon changes the scope.
    """
    text = (value or "").strip()
    if not text:
        raise SessionError("a rule needs a pattern")
    kind, sep, pattern = text.partition(":")
    if sep and kind.strip().lower() in RULE_KINDS:
        pattern = pattern.strip()
        if not pattern:
            raise SessionError(f"rule {text!r} has no pattern after {kind.strip()!r}:")
        return f"{kind.strip().lower()}:{pattern.lower()}"
    return text.lower()


def normalize_rules(values: Iterable[str]) -> list[str]:
    """Normalize and dedupe in input order; a typo is refused, not dropped."""
    rules: list[str] = []
    for value in values:
        rule = normalize_rule(value)
        if rule not in rules:
            rules.append(rule)
    return rules


def rule_matches(rule: str, kind: str, target: str) -> bool:
    """Whether one rule covers this action: same kind and a substring match."""
    scope, sep, pattern = rule.partition(":")
    text = (target or "").strip().lower()
    if sep and scope in RULE_KINDS:
        return scope == kind and pattern in text
    return rule in text


def normalize_perms(value: str) -> str:
    lowered = (value or "").strip().lower()
    if lowered in ("smart", "auto"):
        return "smart"
    if lowered in ("manual", "ask"):
        return "manual"
    if lowered in ("full_access", "full-access", "full access"):
        return "full_access"
    if lowered in ("yolo", "yes", "danger"):
        return "yolo"
    raise SessionError(f"permissions must be one of {', '.join(PERMISSIONS)}")


@dataclass
class Session:
    mode: str = "build"
    perms: str = "smart"
    persona: str = "FARADAY // TECH"
    provider: str = ""
    max_steps: int = DEFAULT_MAX_STEPS
    runtime_s: float = DEFAULT_RUNTIME_S
    steps: int = 0
    started_at: float = field(default_factory=time.monotonic)
    checkpoint_id: str = ""
    last_prompt: str = ""
    journal: list[dict[str, Any]] = field(default_factory=list)
    # Session rules, in the order the owner typed them. Deny wins over allow.
    allow: list[str] = field(default_factory=list)
    deny: list[str] = field(default_factory=list)
    # The directory a safe shell read may reach; empty means the process cwd.
    workspace: str = ""

    def __post_init__(self) -> None:
        self.mode = normalize_mode(self.mode)
        self.perms = normalize_perms(self.perms)
        self.allow = normalize_rules(self.allow)
        self.deny = normalize_rules(self.deny)
        if self.max_steps <= 0:
            raise SessionError("max_steps must be positive")
        if self.runtime_s <= 0:
            raise SessionError("runtime_s must be positive")

    # -- budget ------------------------------------------------------------
    def elapsed_s(self, now: float | None = None) -> float:
        return max(0.0, (now if now is not None else time.monotonic()) - self.started_at)

    def budget(self, now: float | None = None) -> Decision:
        if self.steps >= self.max_steps:
            return Decision(False, reason=f"step budget spent ({self.max_steps})", rule="budget.steps")
        if self.elapsed_s(now) >= self.runtime_s:
            return Decision(
                False, reason=f"runtime budget spent ({self.runtime_s:.0f}s)", rule="budget.runtime"
            )
        return Decision(True)

    def spend(self, steps: int = 1, now: float | None = None) -> Decision:
        """Grant a step, or refuse it. A granted step is never retro-refused."""
        count = max(1, int(steps))
        decision = self.budget(now)
        if not decision.allowed:
            return decision
        if self.steps + count > self.max_steps:
            return Decision(
                False,
                reason=f"step budget spent ({self.steps}/{self.max_steps})",
                rule="budget.steps",
            )
        self.steps += count
        return Decision(True)

    def reset_budget(self) -> None:
        self.steps = 0
        self.started_at = time.monotonic()

    # -- policy ------------------------------------------------------------
    def check(self, kind: str, target: str = "") -> Decision:
        kind = (kind or "read").strip().lower()
        if kind not in ("read", "write", "shell", "network"):
            raise SessionError(f"unknown action kind {kind!r}")
        text = (target or "").strip()
        denied = denied_reason(text)
        if denied is not None:
            return denied
        for pattern in self.deny:
            if rule_matches(pattern, kind, text):
                return Decision(
                    False, reason=f"refused by session rule {pattern!r}", rule=f"deny.session:{pattern}"
                )
        if self.mode == "plan" and kind != "read":
            return Decision(False, reason="plan mode is read-only; /mode build to mutate", rule="mode.plan")
        budget = self.budget()
        if not budget.allowed:
            return budget
        for pattern in self.allow:
            if rule_matches(pattern, kind, text):
                return Decision(True, rule=f"allow.session:{pattern}")
        if self.perms in ("full_access", "yolo"):
            return Decision(True, rule=f"perms.{self.perms}")
        if kind == "read":
            return Decision(True, rule="perms.read")
        if self.perms == "manual":
            return Decision(True, ask=True, reason=f"manual approval for {kind}: {text[:80]}", rule="perms.manual")
        # smart
        if kind == "write":
            return Decision(True, rule="perms.smart.write")
        if kind == "shell" and _safe_shell(text, self.workspace or None):
            return Decision(True, rule="perms.smart.safe-shell")
        return Decision(True, ask=True, reason=f"smart approval for {kind}: {text[:80]}", rule="perms.smart.ask")


_SEGMENT_SPLIT = re.compile(r"\$\(|&&|\|\||[;|&\n()`]")


def _segments(command: str) -> list[str]:
    """Split a shell line at the points where a second command can start.

    The deny list is checked per segment, including the inside of `$(...)` and
    backticks. Checking the joined line let one `systemctl --user` exempt every
    `systemctl` after an `&&`, which is the opposite of a rule: the exception
    must belong to the command it excuses.
    """
    return [part.strip() for part in _SEGMENT_SPLIT.split(command) if part.strip()]


def _split(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def _commands(tokens: list[str], depth: int = 0) -> list[list[str]]:
    """Every argv a token list runs: itself, through wrappers and `find -exec`."""
    if depth > 4:
        return []
    index = 0
    while index < len(tokens) and _ASSIGNMENT.match(tokens[index]):
        index += 1
    if index >= len(tokens):
        return []
    name = os.path.basename(tokens[index])
    if name in _WRAPPERS:
        takes_value = _WRAPPERS[name]
        cursor = index + 1
        while cursor < len(tokens):
            token = tokens[cursor]
            if token == "--":
                cursor += 1
                break
            if name == "env" and _ASSIGNMENT.match(token):
                cursor += 1
                continue
            if token.startswith("-") and len(token) > 1:
                cursor += 2 if token in takes_value else 1
                continue
            break
        if name == "timeout" and cursor < len(tokens):
            cursor += 1  # the duration
        return _commands(tokens[cursor:], depth + 1)
    argv = tokens[index:]
    found = [argv]
    if name == "find":
        for position, token in enumerate(argv):
            if token in ("-exec", "-execdir", "-ok", "-okdir"):
                found += _commands(argv[position + 1 :], depth + 1)
    return found


def _short_flags(args: list[str]) -> set[str]:
    letters: set[str] = set()
    for arg in args:
        if arg == "--":
            break
        if arg.startswith("-") and not arg.startswith("--"):
            letters.update(arg[1:])
    return letters


def _operands(args: list[str]) -> list[str]:
    out: list[str] = []
    ended = False
    for arg in args:
        if not ended and arg == "--":
            ended = True
            continue
        if not ended and arg.startswith("-") and len(arg) > 1:
            continue
        out.append(arg)
    return out


# git options that come before the subcommand and take a separate value; the value must not be
# read as the subcommand (`git -C . push --force` was not seen as a push, 2026-11-28).
_GIT_VALUE_OPTIONS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env", "--exec-path"})


def _git_subcommand(args: list[str]) -> tuple[str, list[str]]:
    """The git subcommand and the arguments after it, skipping global options and their values."""
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in _GIT_VALUE_OPTIONS:
            index += 2
        elif arg.startswith("-"):
            index += 1
        else:
            return arg, args[index + 1 :]
    return "", []


def _argv_rule(argv: list[str]) -> str | None:
    """The deny rule one argv breaks, by its command name and normalised flags."""
    name = os.path.basename(argv[0])
    args = argv[1:]
    long_flags = {arg.split("=", 1)[0] for arg in args if arg.startswith("--")}
    if name == "rm":
        recursive = bool(_short_flags(args) & {"r", "R"}) or "--recursive" in long_flags
        roots = [arg for arg in _operands(args) if arg in _ROOT_TARGETS]
        if "--no-preserve-root" in long_flags or (recursive and roots):
            return "rm -rf /"
    if name.startswith("mkfs"):
        return "mkfs"
    if name == "dd":
        if any(arg.startswith("of=/dev/") for arg in args):
            return "dd of=/dev/"
        if any(arg.startswith("if=") for arg in args):
            return "dd if="
    if name in ("shutdown", "halt"):
        return "shutdown"
    if name == "reboot":
        return "reboot"
    if name == "poweroff":
        return "poweroff"
    if name == "chmod":
        recursive = "R" in _short_flags(args) or "--recursive" in long_flags
        if recursive and "777" in args and any(arg in _ROOT_TARGETS for arg in _operands(args)):
            return "chmod -R 777 /"
    if name == "systemctl" and "--user" not in args:
        return "systemctl"
    if name == "git":
        sub, rest = _git_subcommand(args)
        operands = ([sub] if sub else []) + _operands(rest)
        if operands[:1] == ["push"]:
            short = _short_flags(args)
            forced = (
                "--force" in long_flags
                or "--force-with-lease" in long_flags
                or "f" in short
                or "-f" in args
                or "--mirror" in long_flags
                or "--delete" in long_flags
                or "--prune" in long_flags
            )
            if forced or any(arg.startswith("+") for arg in operands[1:]):
                return "git push --force"
    if name in _SHELLS:
        for position, arg in enumerate(args):
            if arg == "--" or not arg.startswith("-"):
                break
            if not arg.startswith("--") and "c" in arg[1:] and position + 1 < len(args):
                inner = denied_reason(args[position + 1])
                if inner is not None:
                    return inner.rule.removeprefix("deny:")
    return None


def _decision(rule: str) -> Decision:
    return Decision(False, reason=f"refused: {_DENY_REASON[rule]}", rule=f"deny:{rule}")


def denied_reason(command: str) -> Decision | None:
    text = command or ""
    # Whole-line rules: a pipe or a redirect is gone once the line is split.
    download = _PIPE_TO_SHELL.search(text.lower())
    if download:
        return _decision(f"{download.group(1)} | sh")
    if ":(){" in text.replace(" ", ""):
        return _decision(":(){")
    if _RAW_DISK_REDIRECT.search(text):
        return _decision("> /dev/sd")
    for segment in _segments(text):
        if "/etc/systemd/" in segment:
            return _decision("/etc/systemd/")
        for argv in _commands(_split(segment)):
            rule = _argv_rule(argv)
            if rule is not None:
                return _decision(rule)
    return None


# Flags that turn a read into a write or a program run (`rg --pre sh`,
# `git diff --output=FILE`, `pytest -o addopts=...`).
_UNSAFE_FLAGS = ("--output", "--pre", "--exec", "-o")


def _outside(arg: str, workspace: Path) -> bool:
    """Whether a path-like argument reaches outside the workspace."""
    if arg.startswith("~"):
        return True
    if not (arg.startswith("/") or ".." in arg.split("/")):
        return False
    try:
        resolved = (workspace / arg).resolve()
    except (OSError, RuntimeError):
        return True
    return not resolved.is_relative_to(workspace)


def _safe_shell(command: str, workspace: str | os.PathLike[str] | None = None) -> bool:
    text = command.strip()
    if not text:
        return False
    # A pipeline, a redirect, a background job or an expansion can turn a safe
    # prefix into an unsafe command.
    if any(token in text for token in ("|", ">", "<", "`", "$", "&", ";", "\n")):
        return False
    try:
        argv = shlex.split(text)
    except ValueError:
        return False
    if not argv:
        return False
    lowered = [part.lower() for part in argv]
    prefix = next(
        (
            candidate.split()
            for candidate in SAFE_SHELL_PREFIXES
            if lowered[: len(candidate.split())] == candidate.split()
        ),
        None,
    )
    if prefix is None:
        return False
    root = Path(workspace or os.getcwd()).resolve()
    for arg in argv[len(prefix) :]:
        flag = arg.split("=", 1)[0]
        if any(flag == bad or (bad != "-o" and flag.startswith(bad)) for bad in _UNSAFE_FLAGS):
            return False
        if flag.startswith("-o") and not flag.startswith("--"):
            return False
        value = arg.split("=", 1)[1] if arg.startswith("-") and "=" in arg else arg
        if _outside(value, root):
            return False
    return True


def check_command(session: Session, command: str | Sequence[str], *, kind: str = "shell") -> Decision:
    text = command if isinstance(command, str) else shlex.join(str(part) for part in command)
    return session.check(kind, text)


# --------------------------------------------------------------------------
# Checkpoints
# --------------------------------------------------------------------------
def checkpoint_root() -> Path:
    return paths.subdir("state") / CHECKPOINT_DIR


_GIT_WRITES = frozenset({"checkout", "restore", "reset", "add", "commit", "apply", "stash", "clean", "rm", "mv"})


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    # The project folder is untrusted: its own git config must not get to run a program (fsmonitor,
    # hooks, filters), so this goes through the hardened runner. `core.quotepath=off` and
    # `--literal-pathspecs`: a non-ASCII name comes back as itself, and a name with `*` or `:` in
    # it is a path, not a pattern.
    from .workbench import gitsafe  # imported here: the workbench package imports this module

    argv = [
        "git",
        *gitsafe.SAFE_OPTIONS,
        "-c",
        "core.quotepath=off",
        "--literal-pathspecs",
        "-C",
        str(root),
        *args,
    ]
    return gitsafe.run(argv, root, timeout=120, write=bool(args) and args[0] in _GIT_WRITES)


def _is_repo(root: Path) -> bool:
    result = _git(root, "rev-parse", "--is-inside-work-tree")
    return result.returncode == 0 and result.stdout.strip() == "true"


def _names(result: subprocess.CompletedProcess[str]) -> list[str]:
    """NUL-separated paths from a `-z` listing, in order, without duplicates."""
    if result.returncode != 0:
        return []
    return [name for name in dict.fromkeys(result.stdout.split("\0")) if name]


def _changed(root: Path) -> list[str]:
    """Tracked paths that differ from HEAD (modified, deleted, staged)."""
    return _names(_git(root, "diff", "--name-only", "-z", "HEAD"))


def _untracked(root: Path) -> list[str]:
    return _names(_git(root, "ls-files", "-z", "--others", "--exclude-standard"))


def _dirty(root: Path) -> list[str]:
    return list(dict.fromkeys([*_changed(root), *_untracked(root)]))


def _prune_checkpoints(keep: int, *, current: str = "") -> list[str]:
    """Delete all but the newest `keep` checkpoint directories; never `current`."""
    base = checkpoint_root()
    if not base.is_dir():
        return []

    def age(directory: Path) -> tuple[int, str]:
        manifest = directory / "manifest.json"
        try:
            stamp = (manifest if manifest.exists() else directory).stat().st_mtime_ns
        except OSError:
            stamp = 0
        return (stamp, directory.name)

    directories = sorted(
        (item for item in base.iterdir() if item.is_dir() and not item.is_symlink()), key=age
    )
    removed: list[str] = []
    excess = len(directories) - max(1, keep)
    for directory in directories:
        if excess <= 0:
            break
        if directory.name == current:
            continue
        shutil.rmtree(directory, ignore_errors=True)
        removed.append(directory.name)
        excess -= 1
    return removed


def checkpoint(
    root: str | os.PathLike[str] = ".",
    *,
    label: str = "turn",
    now: datetime | None = None,
    messages: int | None = None,
    session_id: str = "",
) -> dict[str, Any]:
    """Store the current bytes of every file a turn could change.

    Only dirty and untracked files are copied: a clean file is recoverable from
    HEAD, and copying the whole worktree to undo three edits is how a checkpoint
    becomes slower than the work. `messages` is the transcript length at this
    moment, so `/rewind` can put the conversation back with the files; a path
    that is already deleted is recorded as deleted rather than skipped, because
    restoring it means deleting it again.
    """
    work = Path(root).resolve()
    if not _is_repo(work):
        return {"ok": False, "reason": f"{work} is not a git work tree"}
    head = _git(work, "rev-parse", "HEAD")
    if head.returncode != 0:
        return {"ok": False, "reason": "no HEAD to return to"}
    moment = now or datetime.now(UTC)
    identifier = f"{moment.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"
    directory = checkpoint_root() / identifier
    (directory / "files").mkdir(parents=True, exist_ok=True)
    stored: dict[str, dict[str, Any]] = {}
    skipped: list[dict[str, str]] = []
    absent: list[str] = []
    untracked = _untracked(work)
    copied_bytes = 0
    # Tracked edits first: they are the owner's work in progress, and the
    # budget should be spent on them before on untracked build output.
    for name in dict.fromkeys([*_changed(work), *untracked]):
        source = work / name
        if source.is_symlink() or (source.exists() and not source.is_file()):
            skipped.append({"path": name, "reason": "not a regular file"})
            continue
        if not source.exists():
            absent.append(name)
            continue
        try:
            info = source.stat()
        except OSError as exc:
            skipped.append({"path": name, "reason": str(exc)})
            continue
        size = info.st_size
        # A skipped path keeps a fingerprint, so `/rewind` can tell whether the
        # turn changed it (refuse) or left it as it was (nothing to restore).
        mark = {"size": size, "mtime_ns": info.st_mtime_ns}
        if size > MAX_STORED_BYTES:
            skipped.append(
                {"path": name, "reason": f"{size} bytes exceeds the copy limit", **mark}
            )
            continue
        if len(stored) >= CHECKPOINT_MAX_FILES or copied_bytes + size > CHECKPOINT_MAX_BYTES:
            skipped.append(
                {
                    "path": name,
                    "reason": (
                        f"over the checkpoint budget ({CHECKPOINT_MAX_FILES} files, "
                        f"{CHECKPOINT_MAX_BYTES} bytes)"
                    ),
                    **mark,
                }
            )
            continue
        target = directory / "files" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copyfile(source, target)
        except OSError as exc:
            skipped.append({"path": name, "reason": str(exc)})
            continue
        stored[name] = {"size": size}
        copied_bytes += size
    manifest = {
        "id": identifier,
        "root": str(work),
        "head": head.stdout.strip(),
        "label": label,
        "created_at": moment.isoformat(),
        "files": stored,
        "skipped": skipped,
        "absent": absent,
        # Every untracked path that existed now, copied or not: a restore only
        # deletes an untracked file that is not in this list.
        "untracked": untracked,
        "messages": messages,
        "session": session_id,
    }
    (directory / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8"
    )
    _prune_checkpoints(CHECKPOINT_KEEP, current=identifier)
    return {
        "ok": True,
        "id": identifier,
        "path": str(directory),
        "files": len(stored),
        "skipped": skipped,
        "absent": absent,
        "messages": messages,
    }


def list_checkpoints() -> list[dict[str, Any]]:
    base = checkpoint_root()
    if not base.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for manifest in sorted(base.glob("*/manifest.json"), key=lambda item: item.stat().st_mtime):
        try:
            out.append(json.loads(manifest.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue
    return out


def latest_checkpoint() -> dict[str, Any] | None:
    items = list_checkpoints()
    return items[-1] if items else None


def skipped_changed(
    root: str | os.PathLike[str], manifest: dict[str, Any]
) -> list[dict[str, Any]]:
    """Skipped rows whose path may have changed since the checkpoint.

    A restore never touches a skipped path, so a rewind that claims the files
    are back must refuse when one of them moved. A row with a fingerprint is
    compared by size and mtime; a row without one (an older manifest, a stat
    that failed) counts as changed whenever the path is dirty.
    """
    work = Path(root).resolve()
    dirty = set(_dirty(work))
    changed: list[dict[str, Any]] = []
    for row in manifest.get("skipped") or []:
        name = str(row.get("path") or "")
        if not name:
            continue
        if "size" not in row or "mtime_ns" not in row:
            if name in dirty:
                changed.append(row)
            continue
        try:
            info = (work / name).stat()
        except OSError:
            changed.append(row)
            continue
        if info.st_size != row["size"] or info.st_mtime_ns != row["mtime_ns"]:
            changed.append(row)
    return changed


def _inside_project(work: Path, name: str) -> bool:
    """False for a name that is absolute, climbs with `..`, or sits under a symlinked directory.

    A directory in the project can be replaced by a symlink after a checkpoint; copying or deleting
    through it would touch files outside the project. The last component may itself be a symlink:
    the restore replaces or removes that link, never what it points at.
    """
    relative = Path(name)
    if relative.is_absolute() or ".." in relative.parts:
        return False
    current = work
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink():
            return False
    return True


def _apply_manifest(work: Path, manifest: dict[str, Any]) -> dict[str, list[Any]]:
    """Put the worktree back to one manifest's state; never raises for one file.

    Four classes, because a checkpoint has to answer all of them to be an
    undo: copied bytes are copied back (even when the turn left the file clean,
    because a revert to HEAD loses the owner's edit too), a path that was
    already deleted is deleted again, a tracked path that was clean is reset to
    HEAD, and a file created since the checkpoint is removed. A path the
    checkpoint skipped, and an untracked path that already existed, are never
    touched: nothing was copied, so a change there cannot be undone safely.
    A file that fails is named in `failures` and the rest still land, so the
    caller can report the partial tree instead of pretending it is whole.
    """
    directory = checkpoint_root() / str(manifest["id"])
    stored = manifest.get("files") or {}
    absent = set(manifest.get("absent") or [])
    skipped = {str(row.get("path")) for row in manifest.get("skipped") or [] if row.get("path")}
    existing = set(manifest.get("untracked") or [])
    restored: list[str] = []
    removed: list[str] = []
    failures: list[str] = []
    for name in dict.fromkeys([*stored, *sorted(absent), *_dirty(work)]):
        if name in skipped:
            continue
        if not _inside_project(work, name):
            failures.append(f"{name}: the path leaves the project, so it was not touched")
            continue
        source = work / name
        try:
            if name in stored:
                copy = directory / "files" / name
                if not copy.is_file():
                    failures.append(f"{name}: the stored copy is gone")
                    continue
                if (
                    source.is_file()
                    and not source.is_symlink()
                    and filecmp.cmp(copy, source, shallow=False)
                ):
                    continue
                source.parent.mkdir(parents=True, exist_ok=True)
                if source.is_symlink():
                    source.unlink()
                shutil.copyfile(copy, source)
                restored.append(name)
                continue
            if name in absent:
                if source.exists() or source.is_symlink():
                    source.unlink()
                    removed.append(name)
                continue
            tracked = _git(work, "ls-files", "--error-unmatch", "--", name)
            if tracked.returncode == 0:
                _git(work, "checkout", "HEAD", "--", name)
                restored.append(name)
            elif name in existing:
                continue
            elif source.is_file() or source.is_symlink():
                source.unlink()
                removed.append(name)
        except OSError as exc:
            failures.append(f"{name}: {exc}")
    return {"restored": restored, "removed": removed, "failures": failures}


def restore_checkpoint(
    root: str | os.PathLike[str], manifest: dict[str, Any]
) -> dict[str, Any]:
    """Restore the worktree to one checkpoint, or refuse before touching it.

    HEAD must still be where it was: restoring across a commit would put bytes
    under a newer commit, which is not the state the checkpoint describes.
    """
    work = Path(root).resolve()
    head = _git(work, "rev-parse", "HEAD")
    if head.returncode != 0:
        return {"ok": False, "reason": "not a git work tree"}
    if head.stdout.strip() != manifest.get("head"):
        return {
            "ok": False,
            "reason": "HEAD moved since the checkpoint; refusing to rewind across a commit",
        }
    untouched = [str(row.get("path")) for row in skipped_changed(work, manifest)]
    outcome = _apply_manifest(work, manifest)
    result: dict[str, Any] = {
        "ok": not outcome["failures"],
        "id": manifest.get("id"),
        "restored": outcome["restored"],
        "removed": outcome["removed"],
        "failures": outcome["failures"],
        "skipped": manifest.get("skipped") or [],
        # Changed since the checkpoint but never copied, so left as they are.
        "not_restored": untouched,
    }
    if outcome["failures"]:
        result["reason"] = "some files could not be restored: " + "; ".join(
            outcome["failures"][:5]
        )
    return result


def session_checkpoints(session_id: str) -> list[dict[str, Any]]:
    """This session's checkpoints, newest first, with their turn boundary."""
    if not session_id:
        return []
    return [
        manifest
        for manifest in reversed(list_checkpoints())
        if manifest.get("session") == session_id
    ]


def fork_session(
    source_id: str, *, directory: str | os.PathLike[str] | None = None
) -> dict[str, Any]:
    """Copy a session under a new id and leave the source exactly as it was.

    An unknown or malformed id raises, and the caller reports it rather than
    inventing an empty session to fork. The copy keeps the transcript, the mode,
    the tier and the allow/deny rules, so the two sessions diverge from one
    history instead of one being a rewrite of the other.
    """
    wanted = str(source_id or "").strip().lower()
    if wanted in ("", "latest"):
        wanted = latest_session(directory=directory)
    record = load_session(wanted, directory=directory)
    forked_id = new_session_id()
    moment = datetime.now(UTC).isoformat()
    forked = {
        **record,
        "id": forked_id,
        "created_at": moment,
        "updated_at": moment,
        "forked_from": wanted,
    }
    forked.pop("truncated", None)
    saved = save_session(forked, directory=directory)
    return {
        "ok": True,
        "id": forked_id,
        "source": wanted,
        "path": saved["path"],
        "messages": len(forked.get("transcript") or []),
        "rules": dict(forked.get("rules") or {}),
    }


def undo(
    root: str | os.PathLike[str] = ".",
    *,
    checkpoint_id: str | None = None,
) -> dict[str, Any]:
    """Restore the checkpointed bytes and remove files the turn created.

    Refuses when HEAD moved: undoing across a commit would rewrite history's
    leftovers into the working tree, which is not an undo.
    """
    work = Path(root).resolve()
    manifest = None
    if checkpoint_id:
        if not CHECKPOINT_ID_RE.fullmatch(str(checkpoint_id)):
            return {
                "ok": False,
                "reason": (
                    f"invalid checkpoint id {checkpoint_id!r}; ids look like "
                    "20261126T120000-0a1b2c"
                ),
            }
        candidate = checkpoint_root() / checkpoint_id / "manifest.json"
        if candidate.is_file():
            try:
                manifest = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                manifest = None
    else:
        manifest = latest_checkpoint()
    if not manifest:
        return {"ok": False, "reason": "no checkpoint to return to"}
    head = _git(work, "rev-parse", "HEAD")
    if head.returncode != 0:
        return {"ok": False, "reason": "not a git work tree"}
    if head.stdout.strip() != manifest.get("head"):
        return {
            "ok": False,
            "reason": "HEAD moved since the checkpoint; refusing to undo across a commit",
        }
    untouched = [str(row.get("path")) for row in skipped_changed(work, manifest)]
    outcome = _apply_manifest(work, manifest)
    return {
        "ok": not outcome["failures"],
        "id": manifest["id"],
        "restored": outcome["restored"],
        "removed": outcome["removed"],
        "failures": outcome["failures"],
        "skipped": manifest.get("skipped") or [],
        # Changed since the checkpoint but never copied, so left as they are.
        "not_restored": untouched,
    }


# --------------------------------------------------------------------------
# A turn
# --------------------------------------------------------------------------
def journal(cfg: dict[str, Any], record: dict[str, Any]) -> Path:
    """One attributed line. A failed retry names the retry, not `error`."""
    return journal_mod.append(cfg, record)


def retry(
    cfg: dict[str, Any],
    prompt: str,
    *,
    need: Iterable[str] = (),
    root: str | os.PathLike[str] = ".",
    runner: Callable[[str, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Checkpoint, then walk the waterfall until one provider answers.

    A writer may have half-applied an edit before it failed, so the checkpoint
    is taken before the first attempt, not between attempts.
    """
    from . import offload as offload_mod
    from . import router as router_mod

    saved = checkpoint(root, label=f"retry: {prompt[:60]}")
    plan = router_mod.plan(cfg, need=need)
    attempts: list[dict[str, Any]] = []
    # The session's repo, not the process cwd: a retry is the same turn again.
    call = runner or (lambda name, text: offload_mod.run(cfg, name, text, cwd=str(root)))
    for name in plan["order"]:
        try:
            result = call(name, prompt)
        except Exception as exc:  # noqa: BLE001 - a provider crash is an attempt, not a turn
            attempts.append({"provider": name, "ok": False, "reason": f"{type(exc).__name__}: {exc}"})
            continue
        attempts.append(
            {
                "provider": name,
                "ok": bool(result.get("ok")),
                "reason": str(result.get("reason") or result.get("blocker") or ""),
                "stdout": str(result.get("stdout") or "")[:2000],
            }
        )
        if result.get("ok"):
            journal(
                cfg,
                {
                    "at": datetime.now(UTC).isoformat(),
                    "kind": "retry",
                    "provider": name,
                    "ok": True,
                    "attempts": len(attempts),
                    "checkpoint": saved.get("id"),
                },
            )
            return {
                "ok": True,
                "provider": name,
                "attempts": attempts,
                "result": result,
                "checkpoint": saved.get("id"),
            }
    journal(
        cfg,
        {
            "at": datetime.now(UTC).isoformat(),
            "kind": "retry",
            "provider": "",
            "ok": False,
            "attempts": len(attempts),
            "checkpoint": saved.get("id"),
        },
    )
    return {
        "ok": False,
        "attempts": attempts,
        "checkpoint": saved.get("id"),
        "reason": "every eligible provider failed",
    }


def delegate(
    cfg: dict[str, Any],
    provider: str,
    task: str,
    *,
    py: str | None = None,
    mode: str | None = None,
    perms: str | None = None,
    allow: Iterable[str] = (),
    deny: Iterable[str] = (),
    cwd: str | None = None,
) -> dict[str, Any]:
    """Run one delegated turn in a transient user unit and report its status.

    No tmux: systemd owns the cgroup, so stopping the unit stops the whole tree.
    `--wait --pipe` makes the child's exit status the delegate's; launching
    without it would report success for a turn that failed a second later. The
    `--config` root option goes before the `repl` subcommand — argparse rejects
    it after one.
    """
    binary = shutil.which("systemd-run")
    if binary is None:
        return {"ok": False, "reason": "systemd-run is not installed; no detached delegation"}
    from . import offload as offload_mod

    try:
        offload_mod.providers(cfg)
    except offload_mod.OffloadError as exc:
        return {"ok": False, "reason": str(exc)}
    unit = f"faraday-delegate-{uuid.uuid4().hex[:8]}"
    python = py or sys.executable
    source = str(config_mod.get(cfg, "_source_path", default="") or "")
    timeout_s = float(config_mod.get(cfg, "delegate", "timeout_s", default=1800.0))
    # The unit is a fresh process: it does not inherit this one's sys.path, so a
    # source checkout is not importable there unless the package is installed.
    # Pointing PYTHONPATH at the directory that *contains* faraday_ops resolves
    # a checkout and an installed distribution alike, with the same interpreter.
    package_parent = str(Path(__file__).resolve().parent.parent)
    argv = [
        binary,
        "--user",
        "--quiet",
        "--wait",
        "--pipe",
        f"--unit={unit}",
        "--collect",
        f"--setenv=FARADAY_DATA_DIR={config_mod.data_dir(cfg)}",
        f"--setenv=PYTHONPATH={package_parent}",
        python,
        "-m",
        "faraday_ops",
    ]
    if source:
        argv += ["--config", source]
    # JSON, so the child's own usage report can be folded into the parent's
    # session totals instead of vanishing when the unit exits.
    argv += ["repl", "--exec", task, "--provider", provider, "--format", "json"]
    if cwd:
        # A delegated turn works on the session's repo, not the unit's default.
        argv += ["--cwd", str(cwd)]
    if mode:
        argv += ["--mode", mode]
    if perms:
        argv += ["--perms", perms]
    # A delegated turn inherits the rules, so narrowing the parent narrows it.
    for rule in allow:
        argv += ["--allow", rule]
    for rule in deny:
        argv += ["--deny", rule]
    try:
        result = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                ["systemctl", "--user", "stop", unit],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        return {
            "ok": False,
            "unit": unit,
            "provider": provider,
            "returncode": -1,
            "reason": f"the delegated turn exceeded {timeout_s:g}s; the unit was stopped",
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
    ok = result.returncode == 0
    journal(
        cfg,
        {
            "at": datetime.now(UTC).isoformat(),
            "kind": "delegate",
            "provider": provider,
            "unit": unit,
            "ok": ok,
            "returncode": result.returncode,
            "task": task[:200],
        },
    )
    payload: dict[str, Any] = {
        "ok": ok,
        "unit": unit,
        "provider": provider,
        "task": task,
        "returncode": result.returncode,
        "stdout": (result.stdout or "")[-2000:],
        "stderr": (result.stderr or "")[-2000:],
    }
    with contextlib.suppress(ValueError, TypeError):
        child = json.loads(result.stdout or "")
        if isinstance(child, dict):
            payload["session_id"] = child.get("session_id")
            if isinstance(child.get("usage"), dict):
                payload["usage"] = child["usage"]
    if not ok:
        payload["reason"] = (
            result.stderr or result.stdout or "the delegated turn failed"
        ).strip()[:400]
    return payload


