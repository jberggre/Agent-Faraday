"""macOS Seatbelt sandbox for workbench command runs.

This module is only the macOS side. `sandbox.py` keeps Linux/bubblewrap
behaviour and hands off to this module when running on Darwin.
"""

from __future__ import annotations

import functools
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Sequence

from .. import sockpath
from . import sandbox as _sandbox

SANDBOX_EXEC = "/usr/bin/sandbox-exec"

# Interpreter trees we mount read-only (never $HOME or an ancestor of it).
_SYSTEM_READ = (
    "/System",
    "/usr",
    "/bin",
    "/sbin",
    "/Library/Frameworks",
    "/Library/Developer/CommandLineTools",
    "/opt/homebrew",
    "/usr/local",
    "/private/etc",
    "/private/var/select",  # which shell /bin/sh is
    "/private/var/db/timezone",
)

_DEV_FILES = ("/dev/null", "/dev/zero", "/dev/random", "/dev/urandom")

# Runs before the sandbox starts: a command's relative paths are relative to the workspace, as with --chdir on Linux.
# There is no private /tmp on macOS, so a caller that names /tmp as home gets the run's own temporary folder.
_CHDIR = 'cd -- "$1" || exit 126; shift; [ "$HOME" = /tmp ] && export HOME="$TMPDIR"; exec "$@"'


def _escape(value: str) -> str:
    if "\x00" in value or "\n" in value or "\r" in value:
        raise ValueError("sandbox path contains a NUL or newline")
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _lit(path: Path | str) -> str:
    return f'"{_escape(str(path))}"'


def _sub(path: Path | str) -> str:
    return f'(subpath {_lit(path)})'


def _lit_rule(path: Path | str) -> str:
    return f'(literal {_lit(path)})'


def _ancestors(path: Path) -> list[Path]:
    """path and each parent up to and including the filesystem root."""
    out: list[Path] = []
    cur = path
    while True:
        out.append(cur)
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return out


def _private_tmp(workspace: Path) -> Path:
    digest = hashlib.sha256(str(workspace).encode("utf-8")).hexdigest()[:12]
    folder = sockpath.socket_dir() / f"sbx-{digest}"
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    return folder


def _metadata_roots(workspace: Path, tmpdir: Path) -> list[Path]:
    roots: list[Path] = []
    seen: set[str] = set()

    def add(path: Path) -> None:
        key = str(path)
        if key in seen:
            return
        seen.add(key)
        roots.append(path)

    # ancestors of every allowed read root
    allowed_roots: list[Path] = [workspace.resolve(), tmpdir.resolve()]
    allowed_roots += [path.resolve() for path, _env in _plugin_roots(workspace)]
    allowed_roots += _worktree_roots(workspace)
    for raw in _SYSTEM_READ:
        p = Path(raw)
        if p.exists():
            allowed_roots.append(p.resolve())
    for raw in _sandbox._interpreter_roots():
        p = Path(raw)
        if p.exists():
            allowed_roots.append(p.resolve())
    for root in allowed_roots:
        for anc in _ancestors(root):
            add(anc)
    # explicit system metadata roots
    for raw in ("/private/var", "/private/var/db", "/var", "/tmp", "/etc"):
        add(Path(raw))
    return roots


def _plugin_roots(workspace: Path) -> list[tuple[Path, dict[str, str]]]:
    return [
        (path, env)
        for path, env in _sandbox._plugin_binds()
        if not _sandbox._is_dangerous_root(path, workspace)
    ]


def _worktree_roots(workspace: Path) -> list[Path]:
    """A linked worktree's git folders, readable only; `--ro-bind DIR DIR` triples on Linux."""
    return [Path(path) for path in _sandbox._worktree_metadata_binds(workspace)[1::3]]


def profile(
    workspace: Path,
    mode: str,
    *,
    network: bool = False,
    proxy: str | os.PathLike[str] | None = None,
) -> str:
    """Return an SBPL profile string for sandbox-exec."""
    if mode not in _sandbox.MODES:
        raise ValueError(f"sandbox mode must be one of {', '.join(_sandbox.MODES)}")
    workspace = Path(workspace).resolve()
    if workspace == Path("/") or Path.home().resolve().is_relative_to(workspace):
        raise ValueError(
            f"refusing to sandbox {workspace}: the workspace may not be / or contain the home directory"
        )
    tmpdir = _private_tmp(workspace)
    lines: list[str] = ["(version 1)", "(deny default)"]
    # A path it may not read looks missing, as on Linux, so guessing names tells a command nothing.
    lines.append("(deny file-read* (with errno 2))")
    # sysctl name filters do not cover KERN_PROCARGS2 (measured on 12.7.6): this is what hides the
    # arguments and environment of the owner's other processes.
    # Apple's own tools crash unless a process may ask about itself.
    lines.append("(deny process-info*)")
    lines.append("(allow process-info* (target self))")

    # process / mach / ipc
    lines.append("(allow process-exec)")
    lines.append("(allow process-fork)")
    lines.append("(allow signal (target same-sandbox))")
    # User names only. A bare mach-lookup reaches LaunchServices, which starts programs outside the sandbox.
    lines.append('(allow mach-lookup (global-name "com.apple.system.opendirectoryd.libinfo"))')
    lines.append("(allow ipc-posix-sem)")

    # sysctl-read by name only (no kern.proc, no procargs)
    lines.append(
        "(allow sysctl-read"
        ' (sysctl-name-prefix "hw.")'
        ' (sysctl-name-prefix "kern.os")'
        ' (sysctl-name "kern.hostname")'
        ' (sysctl-name "kern.version")'
        ' (sysctl-name "kern.argmax")'
        ' (sysctl-name "kern.maxfilesperproc")'
        ' (sysctl-name "kern.boottime")'
        ' (sysctl-name "sysctl.proc_cputype")'
        ' (sysctl-name "sysctl.proc_translated"))'
    )

    # file-read-metadata only as literals on ancestors/roots
    meta = _metadata_roots(workspace, tmpdir)
    if meta:
        lines.append("(allow file-read-metadata")
        for p in meta:
            lines.append(f"  {_lit_rule(p)}")
        lines.append(")")

    # file-read* allowlist
    lines.append("(allow file-read*")
    for raw in _SYSTEM_READ:
        p = Path(raw)
        if p.exists():
            lines.append(f"  {_sub(p.resolve())}")
    for dev in _DEV_FILES:
        if Path(dev).exists():
            lines.append(f"  {_lit_rule(dev)}")
    for path, _env in _plugin_roots(workspace):
        lines.append(f"  {_sub(path.resolve())}")
    for path in _worktree_roots(workspace):
        lines.append(f"  {_sub(path)}")
    lines.append(f"  {_lit_rule('/private/var/db/xcode_select_link')}")
    for root in _sandbox._interpreter_roots():
        p = Path(root)
        if p.is_dir():
            if not workspace.is_relative_to(p.resolve()):
                lines.append(f"  {_sub(p.resolve())}")
    lines.append(f"  {_sub(workspace)}")
    lines.append(f"  {_sub(tmpdir.resolve())}")
    lines.append(")")

    # file-write*
    if mode == "workspace-write":
        lines.append(f"(allow file-write* {_sub(workspace)})")
    lines.append(f"(allow file-write* {_sub(tmpdir.resolve())})")
    # /dev/null (and other dev files) need write for common tools
    lines.append(f"(allow file-write-data {_lit_rule('/dev/null')})")
    # the command's own open files by name: /dev/stdin, and bash's <(...)
    lines.append(
        '(allow file-read* file-write-data (subpath "/dev/fd")'
        ' (literal "/dev/stdin") (literal "/dev/stdout") (literal "/dev/stderr"))'
    )
    # a terminal of its own, never one that is already open
    lines.append("(allow pseudo-tty)")
    lines.append('(allow file-read* file-write* file-ioctl (literal "/dev/ptmx"))')
    lines.append(
        '(allow file-read* file-write* file-ioctl (require-all (regex #"^/dev/ttys[0-9]+$")'
        ' (extension "com.apple.sandbox.pty")))'
    )

    # protected paths: deny writes after allows; also deny unlink of ancestors up to workspace
    protected = _sandbox._protected_dirs(workspace)
    ws_resolved = workspace
    # both names when .git is a link: the link itself must not be replaced either
    for prot in dict.fromkeys(q for p in protected for q in (p, p.resolve())):
        lines.append(f"(deny file-write* {_sub(prot)})")
        # deny unlink for the protected path itself and its ancestors up to and including workspace
        cur = prot
        while True:
            if cur == ws_resolved or cur.is_relative_to(ws_resolved):
                lines.append(f"(deny file-write-unlink {_lit_rule(cur)})")
            if cur == ws_resolved:
                break
            parent = cur.parent
            if parent == cur:
                break
            cur = parent

    # unix sockets in every mode: bind+connect under workspace and tmp
    ws = str(workspace)
    tm = str(tmpdir.resolve())
    lines.append(
        "(allow network-bind (local unix-socket"
        f" {_sub(ws)}"
        f" {_sub(tm)}))"
    )
    lines.append(
        "(allow network-outbound (remote unix-socket"
        f" {_sub(ws)}"
        f" {_sub(tm)}))"
    )
    # also allow inbound on unix sockets (needed for listen/accept)
    lines.append(
        "(allow network-inbound (local unix-socket"
        f" {_sub(ws)}"
        f" {_sub(tm)}))"
    )

    # network: only via localhost proxy port placeholder
    if network:
        if proxy is None:
            # profile can be generated; wrap() enforces the real rule
            pass
        lines.append(
            '(allow network-outbound (remote tcp "localhost:__FARADAY_PROXY_PORT__"))'
        )

    return "\n".join(lines) + "\n"


def describe(mode: str, network: bool = False) -> str:
    if mode == "off":
        return "no sandbox"
    if not network:
        return f"sandbox: {mode}, no network"
    return f"sandbox: {mode}, network on: loopback proxy only"


def wrap(
    argv: Sequence[str],
    workspace: Path,
    mode: str,
    *,
    network: bool = False,
    proxy: str | os.PathLike[str] | None = None,
) -> list[str]:
    """Build the sandbox-exec command for macOS."""
    if mode not in _sandbox.MODES:
        raise ValueError(f"sandbox mode must be one of {', '.join(_sandbox.MODES)}")
    if mode == "off":
        if network and proxy is not None:
            raise ValueError("the proxy needs the sandbox, which is off")
        return list(argv)
    workspace = Path(workspace).resolve()
    if workspace == Path("/") or Path.home().resolve().is_relative_to(workspace):
        raise ValueError(
            f"refusing to sandbox {workspace}: the workspace may not be / or contain the home directory"
        )
    if network and proxy is None:
        raise ValueError("network access needs an egress proxy")
    if proxy is not None and not network:
        # no proxy without network (matches linux behavior spirit; ignore-like not needed)
        proxy = None
    if proxy is not None:
        if not Path(proxy).is_socket():
            raise ValueError("the proxy's socket is not there, so this command gets no network")
        if Path(proxy).resolve().is_relative_to(workspace):
            raise ValueError("the proxy's socket must be outside the workspace, where a command could replace it")

    settings = [f"{key}={value}" for _path, env in _plugin_roots(workspace) for key, value in env.items()]
    argv = ["/usr/bin/env", *settings, *argv] if settings else list(argv)
    tmpdir = _private_tmp(workspace)
    text = profile(workspace, mode, network=network, proxy=proxy)

    if network and proxy is not None:
        launcher = str(Path(__file__).with_name("sandbox_macos_launch.py"))
        return [
            sys.executable,
            "-I",
            "-S",
            launcher,
            "--proxy",
            str(proxy),
            "--tmpdir",
            str(tmpdir),
            "--chdir",
            str(workspace),
            "--",
            SANDBOX_EXEC,
            "-p",
            text,
            "--",  # so a command that starts with a dash is never read as sandbox-exec's own option
            *list(argv),
        ]

    return [
        "/usr/bin/env",
        f"TMPDIR={tmpdir}",
        "/bin/sh",
        "-c",
        _CHDIR,
        "faraday-sandbox",
        str(workspace),
        SANDBOX_EXEC,
        "-p",
        text,
        "--",
        *list(argv),
    ]


def diagnose() -> tuple[bool, str]:
    """(usable, reason). Runs a real workspace-write probe."""
    binary = SANDBOX_EXEC
    if not Path(binary).exists():
        return False, f"sandbox-exec is not present at {binary}"
    import tempfile

    td: Path | None = None
    try:
        td = Path(tempfile.mkdtemp(prefix="faraday-sb-probe-"))
        ws = td / "ws"
        ws.mkdir()
        outside = td / "outside.txt"
        outside.write_text("secret", encoding="utf-8")

        # write outside ws fails
        r = subprocess.run(
            wrap(["/bin/sh", "-c", f"echo pwned > {outside}"], ws, "workspace-write"),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if r.returncode == 0 or outside.read_text(encoding="utf-8") != "secret":
            return False, "sandbox-exec probe: write outside workspace was not blocked"

        # read outside allowed roots fails
        probe_secret = td / "probe-secret.txt"
        probe_secret.write_text("topsecret", encoding="utf-8")
        r = subprocess.run(
            wrap(["/bin/cat", str(probe_secret)], ws, "workspace-write"),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if r.returncode == 0 and "topsecret" in (r.stdout or ""):
            return False, "sandbox-exec probe: read outside allowed roots was not blocked"

        # ls /Users fails
        r = subprocess.run(
            wrap(["/bin/ls", "/Users"], ws, "workspace-write"),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if r.returncode == 0:
            return False, "sandbox-exec probe: ls /Users was not blocked"

        # write inside ws succeeds
        r = subprocess.run(
            wrap(["/bin/sh", "-c", "echo ok > inside.txt"], ws, "workspace-write"),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if r.returncode != 0 or not (ws / "inside.txt").exists():
            detail = (r.stderr or r.stdout or "").strip()
            return False, f"sandbox-exec probe: write inside workspace failed: {detail}"
        return True, ""
    except subprocess.TimeoutExpired:
        return False, "sandbox-exec did not answer its self-test within 10 seconds"
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"sandbox-exec could not run: {exc}"
    finally:
        if td is not None:
            shutil.rmtree(td, ignore_errors=True)


@functools.cache
def available() -> bool:
    return diagnose()[0]
