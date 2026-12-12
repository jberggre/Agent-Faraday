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
)

_DEV_FILES = ("/dev/null", "/dev/zero", "/dev/random", "/dev/urandom", "/dev/tty")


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

    # process / mach / ipc
    lines.append("(allow process-exec)")
    lines.append("(allow process-fork)")
    lines.append("(allow signal (target self))")
    lines.append("(allow mach-lookup)")
    lines.append("(allow ipc-posix-shm)")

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
    for dev in _DEV_FILES:
        if Path(dev).exists():
            lines.append(f"(allow file-write* {_lit_rule(dev)})")

    # protected paths: deny writes after allows; also deny unlink of ancestors up to workspace
    protected = _sandbox._protected_dirs(workspace)
    ws_resolved = workspace
    for prot in protected:
        prot = prot.resolve()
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
            "--",
            SANDBOX_EXEC,
            "-p",
            text,
            *list(argv),
        ]

    return [
        "/usr/bin/env",
        f"TMPDIR={tmpdir}",
        SANDBOX_EXEC,
        "-p",
        text,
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
