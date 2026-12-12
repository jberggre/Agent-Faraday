"""A bubblewrap sandbox for the commands the workbench agent runs.

Approval decides *whether* a command runs; the sandbox decides *what it can
reach*. Modes use the vocabulary people already know from other harnesses:

- ``read-only``: the workspace is mounted read-only;
- ``workspace-write``: the workspace is writable, nothing else is;
- ``off``: no sandbox (the command runs as the owner, as before).

In both sandboxed modes the home directory and every other user path are not
mounted at all, system directories are read-only, ``/tmp`` is private, and the
network namespace is empty unless the approved call asked for network. A
network-enabled call shares the host network namespace: where Landlock ABI 6+
exists, a scope blocks abstract Unix sockets (the X display, session buses),
but loopback TCP services stay reachable and the approval says so. The
interpreter running Faraday is mounted read-only so `test_run` keeps working
when the virtualenv lives outside the workspace.
"""

from __future__ import annotations

import functools
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

MODES = ("off", "read-only", "workspace-write")
SYSTEM_RO = ("/usr", "/etc", "/opt", "/nix", "/snap")


def _on_darwin() -> bool:
    return sys.platform == "darwin"


FIX_COMMAND = "bash tools/fix_sandbox.sh"
_NAMESPACE_DENIED = ("rtm_newaddr", "uid map", "operation not permitted", "permission denied", "no permissions to create")


def diagnose() -> tuple[bool, str]:
    """(usable, plain reason when not). Not cached: it is the self-test itself."""
    if _on_darwin():
        from . import sandbox_macos

        return sandbox_macos.diagnose()
    binary = shutil.which("bwrap")
    if not binary:
        return False, "bubblewrap is not installed. Install it with: sudo apt install bubblewrap"
    try:
        probe = subprocess.run(
            [binary, "--ro-bind", "/", "/", "--unshare-all", "--", "true"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, "bubblewrap did not answer its self-test within 10 seconds"
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"bubblewrap could not run: {exc}"
    if probe.returncode == 0:
        return True, ""
    detail = (probe.stderr or "").strip()
    if any(word in detail.lower() for word in _NAMESPACE_DENIED):
        return False, (
            "bubblewrap is installed, but this system does not let it create the namespaces it needs "
            "(Ubuntu's AppArmor restriction on user namespaces). Fix it once with: " + FIX_COMMAND
        )
    return False, f"bubblewrap failed its self-test: {detail.splitlines()[-1] if detail else 'no output'}"


@functools.cache
def available() -> bool:
    """True when a sandbox backend is usable on this platform."""
    if _on_darwin():
        from . import sandbox_macos

        return sandbox_macos.available()
    return diagnose()[0]


# Landlock (kernel 6.12+, ABI 6) can stop a process connecting to abstract
# Unix sockets outside its own domain. `--share-net` keeps the host network
# namespace, which holds those sockets (the X display's `@/tmp/.X11-unix/X0`,
# session buses), so a network-enabled command gets this scope applied.
LANDLOCK_SCOPE_ABI = 6
_SYS_LANDLOCK_CREATE_RULESET = 444
_LANDLOCK_CREATE_RULESET_VERSION = 1


@functools.cache
def landlock_abi() -> int:
    """The kernel's Landlock ABI version, 0 when Landlock is unavailable."""
    if not sys.platform.startswith("linux"):
        return 0
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        version = int(
            libc.syscall(
                _SYS_LANDLOCK_CREATE_RULESET, None, 0, _LANDLOCK_CREATE_RULESET_VERSION
            )
        )
    except (OSError, AttributeError, ValueError):
        return 0
    return max(0, version)


# Runs inside the sandbox before the command: restrict this process (and so
# everything it execs) with a Landlock abstract-Unix-socket scope, then exec.
# It is passed with `-c` so nothing outside the sandbox's mounts is needed.
_LANDLOCK_LAUNCHER = """\
import ctypes, os, sys
libc = ctypes.CDLL(None, use_errno=True)
class Attr(ctypes.Structure):
    _fields_ = [("fs", ctypes.c_uint64), ("net", ctypes.c_uint64), ("scoped", ctypes.c_uint64)]
attr = Attr(0, 0, 1)  # LANDLOCK_SCOPE_ABSTRACT_UNIX_SOCKET
fd = libc.syscall(444, ctypes.byref(attr), ctypes.c_size_t(ctypes.sizeof(attr)), 0)
if fd < 0:
    sys.stderr.write("faraday sandbox: landlock ruleset refused: %s\\n" % os.strerror(ctypes.get_errno()))
    sys.exit(126)
if libc.prctl(38, 1, 0, 0, 0) != 0 or libc.syscall(446, fd, 0) != 0:
    sys.stderr.write("faraday sandbox: landlock restrict failed: %s\\n" % os.strerror(ctypes.get_errno()))
    sys.exit(126)
os.close(fd)
try:
    os.execvp(sys.argv[1], sys.argv[1:])
except OSError as exc:
    sys.stderr.write("faraday sandbox: %s: %s\\n" % (sys.argv[1], exc.strerror))
    sys.exit(127)
"""


def _launcher() -> list[str]:
    """argv prefix that applies the Landlock scope, or [] when unavailable."""
    if landlock_abi() < LANDLOCK_SCOPE_ABI:
        return []
    python = Path(sys.executable).resolve()
    if not python.is_file():
        return []
    return [str(python), "-I", "-S", "-c", _LANDLOCK_LAUNCHER]


# Runs inside the sandbox before the command, which has a network of its own with nothing in it: listen on
# that network's loopback, hand every connection to the proxy's socket, then become the command.
PROXY_SOCKET = "/run/faraday-egress/proxy.sock"
_FORWARDER = """\
# faraday-egress-forward
import os, signal, socket, sys, threading, time
SOCK, MAX = sys.argv[1], 64
listener = socket.socket()
listener.bind(("127.0.0.1", 0))
listener.listen(64)
where = "http://127.0.0.1:%d" % listener.getsockname()[1]
def copy(a, b):
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    try:
        b.shutdown(socket.SHUT_WR)
    except OSError:
        pass
def serve(client, places):
    try:
        with client, socket.socket(socket.AF_UNIX) as up:
            up.connect(SOCK)
            back = threading.Thread(target=copy, args=(up, client), daemon=True)
            back.start()
            copy(client, up)
            back.join()
    except OSError:
        pass
    finally:
        places.release()
pid = os.fork()
if pid == 0:
    if os.fork():  # not the command's child: a command may wait for its own; the sandbox's end ends it
        os._exit(0)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    null = os.open("/dev/null", os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(null, fd)
    places = threading.BoundedSemaphore(MAX)
    while True:
        try:
            client, _ = listener.accept()
        except OSError:
            time.sleep(0.1)
            continue
        if not places.acquire(blocking=False):
            client.close()
            continue
        try:
            threading.Thread(target=serve, args=(client, places), daemon=True).start()
        except RuntimeError:
            client.close()
            places.release()
os.waitpid(pid, 0)
listener.close()
for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
    os.environ[name] = where
os.environ["NODE_USE_ENV_PROXY"] = "1"  # newer Node reads the variables above only when told to
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "localhost,127.0.0.1"
try:
    os.execvp(sys.argv[2], sys.argv[2:])
except OSError as exc:
    sys.stderr.write("faraday sandbox: %s: %s\\n" % (sys.argv[2], exc.strerror))
    sys.exit(127)
"""


def _forwarder() -> list[str]:
    python = Path(sys.executable).resolve()
    if not python.is_file():
        raise ValueError("the proxy's forwarder needs a Python that is not here")
    return [str(python), "-I", "-S", "-c", _FORWARDER, PROXY_SOCKET]


def describe(mode: str, network: bool = False) -> str:
    if _on_darwin():
        from . import sandbox_macos

        return sandbox_macos.describe(mode, network=network)
    if mode == "off":
        return "no sandbox"
    if not network:
        return f"sandbox: {mode}, no network"
    if landlock_abi() >= LANDLOCK_SCOPE_ABI:
        return (
            f"sandbox: {mode}, network on: shares the host network; loopback services "
            "(127.0.0.1) are reachable, abstract sockets and the X display are not"
        )
    return (
        f"sandbox: {mode}, network on: shares the host network (local services and "
        "the X display are reachable)"
    )


def _plugin_binds() -> list[tuple[Path, dict[str, str]]]:
    """Return (path, env) pairs from registered plugin sandbox binds."""
    from .. import plugin_api
    result = []
    for entry in plugin_api.active().sandbox_binds.values():
        if entry.path.is_dir():
            result.append((entry.path, entry.env))
    return result


def _pth_roots(roots_to_scan: list[str]) -> list[str]:
    """Directories referenced by .pth files in site-packages, excluding $HOME and its ancestors.

    A .pth file can point to a directory outside the interpreter prefix (editable installs,
    path installs, etc.). Those directories must be mounted read-only in the sandbox, but
    never $HOME or any ancestor of it, which would expose private files.
    """
    home = Path.home().resolve()
    roots: list[str] = []
    ver = f"python{sys.version_info.major}.{sys.version_info.minor}"
    for prefix in roots_to_scan:
        site_packages = Path(prefix) / "lib" / ver / "site-packages"
        if not site_packages.is_dir():
            continue
        for pth_file in sorted(site_packages.glob("*.pth")):
            try:
                lines = pth_file.read_text(encoding="utf-8", errors="ignore").splitlines()
            except (OSError, UnicodeDecodeError):
                continue
            for raw in lines:
                line = raw.strip()
                if not line or line.startswith("#") or line.startswith("import "):
                    continue
                target = Path(line)
                if not target.is_absolute():
                    target = site_packages / target
                for candidate in (target.absolute(), target.resolve()):
                    if not candidate.is_dir():
                        continue
                    if home.is_relative_to(candidate) or home.is_relative_to(candidate.resolve()):
                        continue
                    path = str(candidate)
                    if path not in roots and not any(path.startswith(root + "/") for root in SYSTEM_RO):
                        roots.append(path)
    return roots


def _interpreter_roots() -> list[str]:
    """Interpreter trees to mount read-only, never the home directory itself.

    A root equal to `$HOME`, or above it, would mount every private file
    (`~/.ssh` included) into the sandbox, so it is skipped.
    """
    home = Path.home().resolve()
    roots: list[str] = []
    for value in (sys.prefix, sys.base_prefix, str(Path(sys.executable).parent.parent)):
        candidate = Path(value).absolute()
        for path_candidate in (candidate, candidate.resolve()):
            path = str(path_candidate)
            if home.is_relative_to(path_candidate):
                continue
            if path not in roots and not any(path.startswith(root + "/") for root in SYSTEM_RO):
                roots.append(path)
    # Add directories referenced by .pth files in site-packages.
    roots.extend(_pth_roots([sys.prefix, sys.base_prefix]))
    return roots


PLANTED_LIMIT = 200_000

# Directory names that are huge and never on Python's import path, pruned before they use
# the entry budget. Virtualenvs (.venv, .tox) and build folders are not pruned: the walk
# must see a virtualenv to protect it, and a .pth file can be planted anywhere else.
_IGNORED_DIRS = frozenset(("node_modules",))


class PlantedLimitExceeded(Exception):
    """Raised when the pre-scan walk exceeds PLANTED_LIMIT entries."""


def _walk_protected(workspace: Path) -> tuple[list[Path], set[Path]]:
    """(protected paths, planted entries) found anywhere in the workspace.

    Protected: every `.git` (directory or gitfile) and every virtualenv
    directory, at any depth. Planted: those plus loose `pyvenv.cfg` and `*.pth`
    files, the set compared before and after a command to find new ones.

    The walk does not descend into a `.git`, a virtualenv, or any directory
    whose name is in ``_IGNORED_DIRS``.  It stops after PLANTED_LIMIT entries;
    when that limit is hit the function raises ``PlantedLimitExceeded`` rather
    than silently truncating (fail-closed). Every call walks again: the scan
    after a command must see what the command planted.
    """
    protected: list[Path] = []
    planted: set[Path] = set()
    seen = 0
    stack = [workspace] if workspace.is_dir() else []
    ci = sys.platform == "darwin"

    def _name(name: str) -> str:
        return name.lower() if ci else name

    while stack and seen < PLANTED_LIMIT:
        directory = stack.pop()
        try:
            entries = list(os.scandir(directory))
        except OSError:
            continue
        if directory != workspace and any(_name(e.name) == "pyvenv.cfg" for e in entries):
            protected.append(Path(directory))
            cfg = next((e for e in entries if _name(e.name) == "pyvenv.cfg"), None)
            planted.add(Path(cfg.path) if cfg is not None else Path(directory) / "pyvenv.cfg")
            continue
        for entry in entries:
            seen += 1
            path = Path(entry.path)
            ename = _name(entry.name)
            if ename == ".git":
                protected.append(path)
                planted.add(path)
                continue
            if ename == "pyvenv.cfg" or ename.endswith(".pth"):
                planted.add(path)
                continue
            if entry.is_dir(follow_symlinks=False):
                # Prune known-bloated directories by name before they consume the budget.
                if entry.name in _IGNORED_DIRS:
                    continue
                stack.append(path)
    # Fail closed: if we stopped because of the limit (stack still has work),
    # raise rather than silently truncating.
    if seen >= PLANTED_LIMIT and stack:
        raise PlantedLimitExceeded(
            f"pre-scan walked {seen} entries without visiting the whole workspace; "
            "a planted file may have been missed"
        )
    return sorted(protected), planted


def _protected_dirs(workspace: Path) -> list[Path]:
    """Paths inside the workspace that run code outside the sandbox later.

    `.git` (config, hooks, fsmonitor) at any depth and a virtualenv (`.pth`
    files) are executed by git and Python on the owner's side, so a sandboxed
    command may read them but never change them.
    """
    return _walk_protected(workspace)[0]


def planted_entries(workspace: Path) -> set[Path]:
    """Every `.git`, `pyvenv.cfg` and `*.pth` entry in the workspace.

    Compared before and after a workspace-write command; new ones are
    quarantined by the tool layer.
    """
    return _walk_protected(Path(workspace).resolve())[1]


def _resolver_binds() -> list[str]:
    """/etc/resolv.conf is often a symlink into /run, which is not mounted."""
    target = Path("/etc/resolv.conf")
    try:
        real = target.resolve(strict=True)
    except OSError:
        return []
    if real.is_relative_to("/etc"):
        return []
    return ["--ro-bind", str(real.parent), str(real.parent)]


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="strict").strip()
    except (OSError, UnicodeDecodeError):
        return ""


def _is_dangerous_root(path: Path, workspace: Path) -> bool:
    """`/`, the home directory or any ancestor of it, or an ancestor of the workspace."""
    home = Path.home().resolve()
    return (
        path == Path(path.anchor)
        or home == path
        or home.is_relative_to(path)
        or workspace.is_relative_to(path)
    )


def _worktree_metadata_binds(workspace: Path) -> list[str]:
    """Read-only binds for a linked worktree's git directories, only when they prove it.

    The workspace's `.git` FILE is written by whoever can write the workspace, so it
    names a place; it does not prove one. A bind is made only when the named directory
    is a real worktree record of exactly this workspace: it sits directly under
    `<common>/worktrees/`, holds a `HEAD`, a `commondir` naming a repository with a
    `HEAD` and `objects`, and a `gitdir` file pointing back at this workspace's `.git`.
    Anything else (a planted `gitdir: ~`, `gitdir: /`, another project's repository)
    binds nothing, so git simply does not work in that sandbox.
    """
    workspace = workspace.resolve()
    dotgit = workspace / ".git"
    if not dotgit.is_file():
        return []
    text = _read_text(dotgit)
    if not text.lower().startswith("gitdir:"):
        return []
    raw = text[len("gitdir:"):].strip()
    if not raw:
        return []
    gitdir = (workspace / raw).resolve(strict=False)
    if not gitdir.is_dir() or _is_dangerous_root(gitdir, workspace):
        return []
    common_raw = _read_text(gitdir / "commondir")
    if not common_raw or not (gitdir / "HEAD").is_file():
        return []
    common = (gitdir / common_raw).resolve(strict=False)
    if (
        not common.is_dir()
        or _is_dangerous_root(common, workspace)
        or gitdir.parent != common / "worktrees"
        or not (common / "HEAD").is_file()
        or not (common / "objects").is_dir()
    ):
        return []
    back = _read_text(gitdir / "gitdir")
    if not back or Path(back).resolve(strict=False) != dotgit.resolve(strict=False):
        return []
    result: list[str] = []
    for directory in dict.fromkeys([gitdir, common]):
        result += ["--ro-bind", str(directory), str(directory)]
    return result


def wrap(
    argv: Sequence[str], workspace: Path, mode: str, *, network: bool = False, proxy: Path | None = None
) -> list[str]:
    """The argv that runs `argv` inside the sandbox (unchanged when off).

    `proxy` is an egress proxy's socket: a networked command then has no network but that socket. A socket
    that is not there is an error; it never means the host's network instead.
    """
    if mode not in MODES:
        raise ValueError(f"sandbox mode must be one of {', '.join(MODES)}")
    if mode == "off":
        if network and proxy is not None:
            raise ValueError("the proxy needs the sandbox, which is off")
        return list(argv)
    workspace = workspace.resolve()
    if workspace == Path("/") or Path.home().resolve().is_relative_to(workspace):
        raise ValueError(f"refusing to sandbox {workspace}: the workspace may not be / or contain the home directory")
    if _on_darwin():
        from . import sandbox_macos

        return sandbox_macos.wrap(argv, workspace, mode, network=network, proxy=proxy)
    binary = shutil.which("bwrap") or "bwrap"
    command = [binary, "--die-with-parent", "--new-session", "--unshare-all"]
    if network and proxy is not None:
        if not proxy.is_socket():
            raise ValueError("the proxy's socket is not there, so this command gets no network")
        if proxy.resolve().is_relative_to(workspace):
            raise ValueError("the proxy's socket must be outside the workspace, where a command could replace it")
    elif network:
        command.append("--share-net")
        command += _resolver_binds()
    for path in SYSTEM_RO:
        if os.path.isdir(path):
            command += ["--ro-bind", path, path]
    for link in ("bin", "lib", "lib64", "sbin"):
        target = Path("/") / link
        if target.is_symlink():
            command += ["--symlink", os.readlink(target), f"/{link}"]
        elif target.is_dir():
            command += ["--ro-bind", str(target), str(target)]
    command += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for root in _interpreter_roots():
        if os.path.isdir(root) and not workspace.is_relative_to(root):
            command += ["--ro-bind", root, root]
    for bind_path, bind_env in _plugin_binds():
        if not _is_dangerous_root(bind_path, workspace):
            if not bind_path.is_relative_to(workspace):
                command += ["--ro-bind", str(bind_path), str(bind_path)]
            for key, value in bind_env.items():
                command += ["--setenv", key, value]
    bind = "--bind" if mode == "workspace-write" else "--ro-bind"
    command += [bind, str(workspace), str(workspace)]
    for protected in _protected_dirs(workspace):
        command += ["--ro-bind", str(protected), str(protected)]
    command += _worktree_metadata_binds(workspace)
    if network and proxy is not None:
        command += ["--perms", "0755", "--dir", "/run/faraday-egress", "--ro-bind", str(proxy), PROXY_SOCKET]
    command += ["--chdir", str(workspace), "--"]
    if network and proxy is not None:
        command += _forwarder()
    elif network:
        command += _launcher()
    return command + list(argv)
