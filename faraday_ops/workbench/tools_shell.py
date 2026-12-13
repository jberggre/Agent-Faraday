"""Shell execution, test runner and background process tools for the workbench."""

from __future__ import annotations

import contextlib
import os
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import paths
from .. import session as session_mod
from . import cache_env, egress_run
from . import sandbox as sandbox_mod
from .procs import BoundedCapture, ProcessTable, ProcError, stop_process_group
from .tools_base import ToolContext, ToolError, ToolResult, _bounded_ends, _fail, test_timeout_s

SAFE_ENV_NAMES = ("PATH", "LANG", "LC_ALL", "TERM", "TZ")

SHELLS = frozenset({"sh", "bash", "dash", "zsh", "ksh", "mksh", "ash", "fish", "busybox"})

_SHELL_BUILTINS = frozenset({
    "cd", "export", "source", "alias", "unalias", "set", "unset", "eval", "exec", "shift",
    "readonly", "typeset", "declare", "local", "trap", "return", "exit", "break", "continue",
    "read", "wait", "bg", "fg", "jobs", "kill", "hash", "type", "ulimit", "umask",
})
# The only built-ins that still do their job as a separate program (macOS ships /usr/bin/cd too, which changes nothing).
_BUILTINS_THAT_WORK_AS_PROGRAMS = frozenset({"kill", "type"})
_SHELL_OPERATORS = frozenset({"&&", "||", "|", ";", ">", ">>", "<", "2>&1"})
# Programs that take `;`, `|` and friends as DATA: `find ... -exec rm {} ;`, `grep -e "|"`.
_OPERATORS_AS_DATA = frozenset({
    "find", "xargs", "grep", "egrep", "fgrep", "rg", "git", "sed", "awk", "echo", "printf",
    "test", "[", "expr", "tr", "jq", "python", "python3", "node", "perl", "ruby", "curl", "wget",
})

# A quiet process (a long test suite) returns nothing for minutes. Waiting a little for output
# and saying so, with the time, keeps each result different; identical empty reads were taken
# for a stuck loop and killed a run (2026-11-28).
PROC_READ_WAIT_S = 15.0


def _tools_mod() -> Any:
    return sys.modules.get(f"{__package__}.tools")


def _argv(args: dict[str, Any]) -> list[str]:
    if args.get("shell") is True:
        raise ToolError("shell=True is refused; provide argv")
    raw = args.get("argv")
    if raw is None and args.get("command"):
        raw = shlex.split(str(args["command"]))
    if (
        not isinstance(raw, list)
        or not raw
        or not all(isinstance(part, str) and part for part in raw)
    ):
        raise ToolError(
            'argv must be a list such as ["python3", "-c", "print(1)"], not text that looks like one'
            if isinstance(raw, str) else "argv must be a non-empty list of strings"
        )
    return [str(part) for part in raw]


def _shell_env(ctx: ToolContext) -> dict[str, str]:
    facade = _tools_mod()
    sys_mod = getattr(facade, "sys", sys)
    env = {name: os.environ[name] for name in SAFE_ENV_NAMES if name in os.environ}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    # The interpreter test_run uses, so `python3 -m pytest` in a shell sees the
    # same packages (measured: the system python3 had no pytest).
    interpreter = Path(sys_mod.executable).parent
    if interpreter.is_dir():
        env["PATH"] = f"{interpreter}{os.pathsep}{env['PATH']}"
    env["HOME"] = str(ctx.workspace)
    env.update(PYTHONUNBUFFERED="1", **cache_env.cache_env())
    return env


def _run_argv(
    ctx: ToolContext, argv: Sequence[str], *, network: bool = False, proxy: Path | None = None
) -> ToolResult:
    facade = _tools_mod()
    unscanned_fn = getattr(facade, "_run_argv_unscanned", _run_argv_unscanned)
    scan = ctx.sandbox == "workspace-write"
    before = sandbox_mod.planted_entries(ctx.workspace) if scan else set()
    result = unscanned_fn(ctx, argv, network=network, proxy=proxy)
    if not scan:
        return result
    from . import convtree

    new = sandbox_mod.planted_entries(ctx.workspace) - before
    # Another conversation's worktree can appear while this command runs.
    moved = _quarantine(ctx, {entry for entry in new if not convtree.made_here(ctx.workspace, entry)})
    if not moved:
        return result
    note = (
        "quarantined files the command created that git or Python would run on "
        f"the owner's side: {', '.join(moved)} (moved to {_quarantine_root()})"
    )
    return ToolResult(
        False,
        output=result.output,
        error=f"{result.error}; {note}" if result.error else note,
        exit_code=result.exit_code,
        duration_ms=result.duration_ms,
        truncated=result.truncated,
        data={**result.data, "quarantined": moved},
    )


def _quarantine_root() -> Path:
    return paths.workbench_trash_dir() / "quarantine"


def _quarantine(ctx: ToolContext, found: set[Path]) -> list[str]:
    """Move planted entries out of the workspace; the relative paths moved."""
    if not found:
        return []
    facade = _tools_mod()
    shutil_mod = getattr(facade, "shutil", shutil)
    batch = _quarantine_root() / f"{time.strftime('%Y%m%dT%H%M%S')}-{os.urandom(4).hex()}"
    moved: list[str] = []
    for entry in sorted(found):
        if not entry.exists() and not entry.is_symlink():
            continue  # inside an entry already moved
        relative = entry.relative_to(ctx.workspace)
        destination = batch / relative
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil_mod.move(str(entry), str(destination))
        except OSError:
            # Could not move it: remove it rather than leave it in place.
            with contextlib.suppress(OSError):
                if entry.is_dir() and not entry.is_symlink():
                    shutil_mod.rmtree(entry)
                else:
                    entry.unlink()
        moved.append(str(relative))
    return moved


def _capture_text(capture: BoundedCapture) -> str:
    """What a command printed, kept to its head and tail; says how much was dropped from the middle."""
    capture.wait(2.0)
    data, dropped = capture.result()
    text = data.decode("utf-8", errors="replace")
    if dropped:
        text = f"[output cut: {dropped} bytes dropped from the middle]\n{text}"
    return text


def _run_argv_unscanned(
    ctx: ToolContext, argv: Sequence[str], *, network: bool = False, proxy: Path | None = None
) -> ToolResult:
    facade = _tools_mod()
    subproc_mod = getattr(facade, "subprocess", subprocess)
    started = time.perf_counter()
    try:
        argv = sandbox_mod.wrap(argv, ctx.workspace, ctx.sandbox, network=network, proxy=proxy)
    except ValueError as exc:
        return ToolResult(False, error=str(exc))
    if ctx.cancel is not None and ctx.cancel.is_set():
        return ToolResult(
            False, error="cancelled", duration_ms=0, data={"cancelled": True}
        )
    try:
        process = subproc_mod.Popen(
            list(argv),
            cwd=ctx.workspace,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=_shell_env(ctx),
            start_new_session=True,
        )
    except (OSError, ValueError) as exc:
        return ToolResult(
            False,
            error=f"command failed to start: {exc}",
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
    capture = BoundedCapture(process.stdout)
    deadline = time.monotonic() + ctx.timeout_s
    while True:
        if ctx.cancel is not None and ctx.cancel.is_set():
            stop_process_group(process)
            return ToolResult(
                False,
                output=_capture_text(capture),
                error="cancelled",
                duration_ms=int((time.perf_counter() - started) * 1000),
                data={"cancelled": True},
            )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            stop_process_group(process)
            return ToolResult(
                False,
                output=_capture_text(capture),
                error=f"command exceeded {ctx.timeout_s:g}s",
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
        try:
            process.wait(timeout=min(0.2, remaining))
            break
        except subprocess.TimeoutExpired:
            continue
    combined = _capture_text(capture)
    bounded, truncated = _bounded_ends(combined, ctx.max_output)
    return ToolResult(
        process.returncode == 0,
        output=bounded,
        error="" if process.returncode == 0 else f"exit status {process.returncode}",
        exit_code=process.returncode,
        duration_ms=int((time.perf_counter() - started) * 1000),
        truncated=truncated,
    )


def _shell_with_command(argv: Sequence[str]) -> bool:
    """True for `bash -c ...`, `sh -ec ...`, `env zsh -lc ...` and the like."""
    parts = list(argv)
    if parts and os.path.basename(parts[0]) == "env":
        parts = parts[1:]
        while parts and (parts[0].startswith("-") or "=" in parts[0]):
            parts = parts[1:]
    if not parts or os.path.basename(parts[0]) not in SHELLS:
        return False
    for arg in parts[1:]:
        if arg == "--" or not arg.startswith("-"):
            return False
        if not arg.startswith("--") and "c" in arg[1:]:
            return True
    return False


def _refuse_shell_syntax_in_argv(ctx: ToolContext, argv: Sequence[str]) -> None:
    """argv runs ONE program with no shell. Say so when the model passed shell syntax.

    Built-ins are refused, except kill and type when a program of that name exists
    (`/bin/kill` is a real program; macOS's `/usr/bin/cd` changes nothing for the caller). A standalone operator is refused unless the program takes such
    tokens as data or the token is the value of an option (`grep -e "|" f`).
    """
    facade = _tools_mod()
    shutil_mod = getattr(facade, "shutil", shutil)
    program = os.path.basename(argv[0])
    hint = (
        'pass a bash "script" for cd, &&, pipes and redirects'
        if ctx.sandbox != "off"
        else "scripts need the sandbox, which is off for this run: run each program on its own"
    )
    if program in _SHELL_BUILTINS and (program not in _BUILTINS_THAT_WORK_AS_PROGRAMS or shutil_mod.which(argv[0]) is None):
        raise ToolError(f'argv runs one program with no shell, so "{argv[0]}" is not available; {hint}')
    for index, part in enumerate(argv):
        if part not in _SHELL_OPERATORS:
            continue
        if index > 0 and (program in _OPERATORS_AS_DATA or argv[index - 1].startswith("-")):
            continue
        raise ToolError(f'argv runs one program with no shell, so "{part}" is not available; {hint}')


def _shell_argv(ctx: ToolContext, args: dict[str, Any]) -> list[str]:
    """argv for shell_run: a list, or a `script` for bash inside the sandbox.

    A script can use pipes, `&&` and redirection, so it is only accepted when
    the sandbox bounds what it can touch; `argv: ["bash", "-c", ...]` is the
    same thing and follows the same rule.
    """
    script = args.get("script")
    if script is not None:
        if not isinstance(script, str) or not script.strip():
            raise ToolError("script must be a non-empty string")
        if ctx.sandbox == "off":
            raise ToolError("script needs the sandbox; pass argv instead")
        return ["bash", "-c", script]
    argv = _argv(args)
    _refuse_shell_syntax_in_argv(ctx, argv)
    if ctx.sandbox == "off" and _shell_with_command(argv):
        raise ToolError("a shell with -c needs the sandbox; pass the command's own argv instead")
    return argv


def _shell_run(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    facade = _tools_mod()
    run_argv_fn = getattr(facade, "_run_argv", _run_argv)
    argv = _shell_argv(ctx, args)
    joined = argv[2] if argv[:2] == ["bash", "-c"] else shlex.join(argv)
    denied = session_mod.denied_reason(joined)
    if denied is not None:
        return _fail(denied.reason)
    try:
        with egress_run.during(egress_run.for_call(ctx.cfg, "shell_run", args), ctx.run_id, ctx.cfg) as limited:
            if limited is None:
                return run_argv_fn(ctx, argv, network=bool(args.get("network")))
            result = run_argv_fn(ctx, argv, network=True, proxy=limited.socket)
    except ValueError as exc:
        return _fail(str(exc))
    note = limited.note()  # after it is closed, so the last connection is in it
    return replace(
        result, output=f"{result.output}{note}", data={**result.data, "network": limited.seen[:50]}
    ) if limited.seen else result


def _sys_executable() -> str:
    return getattr(_tools_mod(), "sys", sys).executable


TEST_COMMANDS: dict[str, Callable[[ToolContext], list[str]]] = {
    "pytest": lambda _ctx: [_sys_executable(), "-m", "pytest", "-q"],
    "ruff": lambda _ctx: [_sys_executable(), "-m", "ruff", "check", "."],
    "compileall": lambda _ctx: [_sys_executable(), "-m", "compileall", "-q", "."],
}


def _test_run(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    facade = _tools_mod()
    run_argv_fn = getattr(facade, "_run_argv", _run_argv)
    commands = getattr(facade, "TEST_COMMANDS", TEST_COMMANDS)
    check = str(args.get("check") or "").strip()
    command = commands.get(check)
    if command is None:
        return _fail(
            f"unknown test check {check!r}; use {', '.join(sorted(commands))}"
        )
    return run_argv_fn(replace(ctx, timeout_s=test_timeout_s(ctx)), command(ctx))


def _procs(ctx: ToolContext) -> ProcessTable:
    if ctx.procs is None:
        object.__setattr__(ctx, "procs", ProcessTable())
    return ctx.procs


def _proc_start(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    argv = _shell_argv(ctx, args)
    joined = argv[2] if argv[:2] == ["bash", "-c"] else shlex.join(argv)
    denied = session_mod.denied_reason(joined)
    if denied is not None:
        return _fail(denied.reason)
    try:
        found = egress_run.for_call(ctx.cfg, "proc_start", args)
        limited = egress_run.start(found, ctx.run_id, ctx.cfg) if found is not None else None
        try:
            wrapped = sandbox_mod.wrap(
                argv, ctx.workspace, ctx.sandbox, network=bool(args.get("network")),
                proxy=limited.socket if limited is not None else None,
            )
            pid = _procs(ctx).start(
                wrapped, ctx.workspace, _shell_env(ctx), on_end=limited.close if limited is not None else None
            )
        except BaseException:
            if limited is not None:
                limited.close()
            raise
    except (ValueError, ProcError) as exc:
        return _fail(str(exc))
    return ToolResult(True, output=f"started {pid}", data={"id": pid})


def _proc_read(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    facade = _tools_mod()
    wait_s = float(getattr(facade, "PROC_READ_WAIT_S", PROC_READ_WAIT_S))
    pid = str(args.get("id") or "")
    since = int(args.get("since") or 0)
    deadline = time.monotonic() + wait_s
    try:
        while True:
            text, offset, truncated, code = _procs(ctx).read(pid, since)
            if text or code is not None or time.monotonic() >= deadline:
                break
            time.sleep(0.25)
    except ProcError as exc:
        return _fail(str(exc))
    state = "running" if code is None else f"exited {code}"
    if not text and code is None:
        text = (
            f"[still running at {datetime.now().strftime('%H:%M:%S')}; no new output in the last "
            f"{wait_s:g}s. Read again later, or stop it with proc_stop.]"
        )
    return ToolResult(
        True,
        output=text,
        truncated=truncated,
        data={"next": offset, "state": state, "exit_code": code},
    )


def _proc_stop(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    try:
        code = _procs(ctx).stop(str(args.get("id") or ""))
    except ProcError as exc:
        return _fail(str(exc))
    return ToolResult(True, output=f"stopped; exit {code}", data={"exit_code": code})
