"""The node side: dial out to the hub, run the one job it hands back.

This is what runs on the Mac. It opens no port for the hub to reach, keeps no
repository and needs nothing but this package and PyYAML. The only work it
accepts is a static site: `deploy` writes files under the node's own home and
starts Python's own `http.server`; `stop` stops that server; `sites` lists them;
`ping` answers with the measured platform.

A deploy never carries a command. The file list is validated (relative paths
only, bounded count and size) and the server is started from a fixed argv, so a
compromised hub cannot turn a node into a remote shell.
"""
from __future__ import annotations

import base64
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .. import paths
from . import identity

MAX_FILES = 400
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 40 * 1024 * 1024
PORT_BASE = 8800
PORT_COUNT = 100


class NodeError(RuntimeError):
    """A node job that cannot be done. The message is safe to print."""


def _stamp() -> str:
    return datetime.now(UTC).isoformat()


# --------------------------------------------------------------------------
# Site hosting
# --------------------------------------------------------------------------


# Never shipped to a device: hidden files and folders (.env, .git, .ssh), build
# folders nobody serves, and names that usually hold keys. A site is the files a
# browser asks for, not the project's secrets.
_SKIP_DIRS = frozenset({"node_modules", "__pycache__", "venv", "env"})
_SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore", ".jks", ".sqlite", ".db")
_SECRET_NAMES = ("id_rsa", "id_ed25519", "id_ecdsa", "credentials", "secrets", "secret")


def _is_secret_name(name: str) -> bool:
    lowered = name.lower()
    if lowered.endswith(_SECRET_SUFFIXES):
        return True
    stem = lowered.split(".", 1)[0]
    return stem in _SECRET_NAMES


def collect_files(directory: Path) -> list[dict[str, str]]:
    """The servable files under a site directory, text or base64, within deploy limits.

    Hidden files, links and key-like names are left out, so publishing a project
    folder never carries its .env, .git or keys to another device. The same limits
    the node enforces are applied here, on the owner's side, so a too-large folder is
    refused before any bytes cross the network.
    """
    if not directory.is_dir() or directory.is_symlink():
        raise NodeError(f"{directory} is not a directory")
    root = directory.resolve()
    files: list[dict[str, str]] = []
    total = 0
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(current)
        dirnames[:] = sorted(
            name
            for name in dirnames
            if not name.startswith(".")
            and name not in _SKIP_DIRS
            and not (here / name).is_symlink()
        )
        for filename in sorted(filenames):
            path = here / filename
            if filename.startswith(".") or _is_secret_name(filename):
                continue
            if path.is_symlink() or not path.is_file():
                continue
            relative = path.relative_to(root).as_posix()
            if len(files) >= MAX_FILES:
                raise NodeError(f"this site has more than {MAX_FILES} files")
            data = path.read_bytes()
            if len(data) > MAX_FILE_BYTES:
                raise NodeError(f"{relative} is larger than a deploy may carry")
            total += len(data)
            if total > MAX_TOTAL_BYTES:
                raise NodeError("this site is larger than a deploy may carry")
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                files.append({"path": relative, "base64": base64.b64encode(data).decode("ascii")})
            else:
                files.append({"path": relative, "text": text})
    if not files:
        raise NodeError(f"{directory} has no files to deploy")
    return files


def sites_root(home: Path | None = None) -> Path:
    return (home or paths.home()) / "sites"


def _state_path(home: Path | None = None) -> Path:
    return paths.subdir("state", home) / "sites.json"


def load_sites(home: Path | None = None) -> dict[str, dict[str, Any]]:
    try:
        payload = json.loads(_state_path(home).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    sites = payload.get("sites") if isinstance(payload, dict) else None
    return sites if isinstance(sites, dict) else {}


def save_sites(sites: dict[str, dict[str, Any]], home: Path | None = None) -> None:
    target = _state_path(home)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps({"sites": sites}, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temporary, target)


def _alive(pid: Any) -> bool:
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError, TypeError):
        return False
    return True


def _stop_pid(pid: Any, wait_s: float = 2.0) -> bool:
    """Terminate *pid*, reap it if it is a direct child, and wait until it is gone."""
    try:
        numeric = int(pid)
    except (TypeError, ValueError):
        return False
    if numeric <= 0 or not _alive(numeric):
        return False
    try:
        os.kill(numeric, signal.SIGTERM)
    except OSError:
        return False
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        try:
            done_pid, _ = os.waitpid(numeric, os.WNOHANG)
            if done_pid == numeric:
                return True
        except ChildProcessError:
            pass
        if not _alive(numeric):
            return True
        time.sleep(0.05)
    try:
        os.kill(numeric, signal.SIGKILL)
        os.waitpid(numeric, 0)
    except (OSError, ChildProcessError):
        pass
    return True


def _safe_relative(path: str) -> str:
    raw = str(path or "").strip().replace("\\", "/")
    if not raw or raw.startswith(("/", "~")):
        raise NodeError(f"refusing absolute or empty path {path!r}")
    if "\x00" in raw:
        raise NodeError("refusing a path with a NUL byte")
    pieces = [piece for piece in raw.split("/") if piece]
    if any(piece in {".", ".."} for piece in pieces):
        raise NodeError(f"refusing a path that escapes the site: {path!r}")
    if any(":" in piece for piece in pieces):
        raise NodeError(f"refusing a path with a drive or stream separator: {path!r}")
    return "/".join(pieces)


def _decode(files: Any) -> list[tuple[str, bytes]]:
    if not isinstance(files, list) or not files:
        raise NodeError("a deploy needs at least one file")
    if len(files) > MAX_FILES:
        raise NodeError(f"{len(files)} files is more than the {MAX_FILES} a deploy may carry")
    out: list[tuple[str, bytes]] = []
    total = 0
    for entry in files:
        if not isinstance(entry, dict):
            raise NodeError("each file must be an object")
        relative = _safe_relative(str(entry.get("path") or ""))
        if "text" in entry and entry["text"] is not None:
            data = str(entry["text"]).encode("utf-8")
        elif "base64" in entry and entry["base64"] is not None:
            try:
                data = base64.b64decode(str(entry["base64"]), validate=True)
            except (ValueError, TypeError) as exc:
                raise NodeError(f"{relative}: base64 did not decode") from exc
        else:
            raise NodeError(f"{relative}: a file needs text or base64")
        if len(data) > MAX_FILE_BYTES:
            raise NodeError(f"{relative}: {len(data)} bytes is over the per-file limit")
        total += len(data)
        if total > MAX_TOTAL_BYTES:
            raise NodeError("the deploy is over the total size limit")
        out.append((relative, data))
    return out


def _free_port(bind: str, preferred: int | None = None) -> int:
    offset = os.getpid() % PORT_COUNT
    ring = [PORT_BASE + ((offset + i) % PORT_COUNT) for i in range(PORT_COUNT)]
    candidates = ([preferred] if preferred else []) + ring
    for port in candidates:
        if not isinstance(port, int) or port <= 0:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind((bind, port))
            except OSError:
                continue
        return port
    raise NodeError(f"no free port in {PORT_BASE}-{PORT_BASE + PORT_COUNT - 1}")


def _start_server(directory: Path, port: int, bind: str) -> int:
    # Fixed argv, no shell, no user-supplied command.
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "http.server",
            str(port),
            "--bind",
            bind,
            "--directory",
            str(directory),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    probe_host = bind if bind not in ("", "0.0.0.0", "::") else "127.0.0.1"
    family = socket.AF_INET6 if ":" in probe_host else socket.AF_INET
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise NodeError(f"the static server exited with {process.returncode}")
        with socket.socket(family, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.3)
            if probe.connect_ex((probe_host, port)) == 0:
                return int(process.pid)
        time.sleep(0.1)
    try:
        os.kill(process.pid, signal.SIGTERM)
    except OSError:
        pass
    raise NodeError(f"the static server did not answer on port {port}")


def deploy_site(
    *,
    site: str,
    files: Any,
    port: int | None = None,
    bind: str = "127.0.0.1",
    home: Path | None = None,
) -> dict[str, Any]:
    """Write the files and make sure a static server is serving them."""
    name = identity.clean_name(site)
    if not name:
        raise NodeError("a site needs a name")
    decoded = _decode(files)
    root = sites_root(home)
    directory = root / name
    resolved_dir = directory.resolve()
    for relative, _data in decoded:
        if not (directory / relative).resolve().is_relative_to(resolved_dir):
            raise NodeError(f"{relative}: escapes the site directory")
    if not any(relative == "index.html" for relative, _ in decoded):
        raise NodeError("a site needs an index.html at its root")

    root.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(dir=root, prefix=f".{name}-stage-"))
    written = 0
    try:
        resolved_stage = stage.resolve()
        for relative, data in decoded:
            target = (stage / relative).resolve()
            if not target.is_relative_to(resolved_stage):
                raise NodeError(f"{relative}: escapes the site directory")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            written += len(data)
        if not (stage / "index.html").is_file():
            raise NodeError("a site needs an index.html at its root")
        if directory.exists():
            shutil.rmtree(directory)
        stage.rename(directory)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise

    sites = load_sites(home)
    previous = sites.get(name) or {}
    restarted = False
    # A server started under another bind keeps listening on it: reusing it would make the
    # record claim an address it does not serve, so a changed bind always restarts.
    same_bind = str(previous.get("bind") or "0.0.0.0") == bind
    if previous.get("pid") and _alive(previous.get("pid")) and not port and same_bind:
        # Reuse the port the owner may have opened in a browser already.
        chosen = int(previous.get("port") or 0) or _free_port(bind)
        if chosen != int(previous.get("port") or 0):
            restarted = True
    else:
        restarted = True
        chosen = int(port) if port else 0
    if restarted and previous.get("pid") and _alive(previous.get("pid")):
        _stop_pid(previous["pid"])
    if not restarted and _alive(previous.get("pid")):
        pid = int(previous.get("pid") or 0)
    elif port:
        chosen = int(port)
        pid = _start_server(directory, chosen, bind)
    else:
        last_err: NodeError | None = None
        pid = 0
        for _ in range(5):
            chosen = _free_port(bind)
            try:
                pid = _start_server(directory, chosen, bind)
                break
            except NodeError as exc:
                last_err = exc
        else:
            assert last_err is not None
            raise last_err
    # Advertise an address that answers: loopback for a loopback bind, the machine's
    # LAN address only when the server listens on every interface.
    if bind in ("127.0.0.1", "::1", "localhost"):
        address = "127.0.0.1"
    elif bind in ("0.0.0.0", "::", ""):
        address = identity.local_address()
    else:
        address = bind
    record = {
        "site": name,
        "dir": str(directory),
        "port": chosen,
        "pid": pid,
        "bind": bind,
        "url": f"http://{address}:{chosen}/",
        "files": len(decoded),
        "bytes": written,
        "started_at": previous.get("started_at") if not restarted else _stamp(),
        "updated_at": _stamp(),
    }
    sites[name] = record
    save_sites(sites, home)
    return {**record, "restarted": restarted}


def stop_site(*, site: str, home: Path | None = None) -> dict[str, Any]:
    name = identity.clean_name(site)
    sites = load_sites(home)
    record = sites.get(name)
    if record is None:
        raise NodeError(f"no site named {name!r} on this node")
    stopped = False
    pid = record.get("pid")
    if pid and _alive(pid):
        stopped = _stop_pid(pid)
    record["pid"] = None
    record["stopped_at"] = _stamp()
    sites[name] = record
    save_sites(sites, home)
    return {"site": name, "stopped": stopped, "files_kept": True, "dir": record.get("dir")}


def list_sites(home: Path | None = None) -> list[dict[str, Any]]:
    out = []
    for name, record in sorted(load_sites(home).items()):
        out.append({**record, "site": name, "running": _alive(record.get("pid"))})
    return out


# --------------------------------------------------------------------------
# The agent
# --------------------------------------------------------------------------
class Agent:
    """Register with the hub, long-poll for one job, run it, report it."""

    def __init__(
        self,
        hub_url: str,
        token: str,
        *,
        name: str | None = None,
        home: Path | None = None,
        poll_wait: float = 25.0,
        request_timeout: float = 45.0,
        cfg: dict[str, Any] | None = None,
    ) -> None:
        self.hub_url = str(hub_url).rstrip("/")
        self.token = token
        self.name = identity.clean_name(name, identity.default_node_name())
        self.home = home
        self.node_id = self.name
        self.poll_wait = max(0.0, min(float(poll_wait), 30.0))
        self.request_timeout = float(request_timeout)
        self.jobs_run = 0
        self.last_error = ""
        self.registered: dict[str, Any] | None = None
        self.cfg: dict[str, Any] = cfg if cfg is not None else {}

    # -- transport -----------------------------------------------------
    def _call(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = Request(f"{self.hub_url}{path}", data=data, method=method)
        request.add_header("Accept", "application/json")
        request.add_header("Authorization", f"Bearer {self.token}")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        with urlopen(request, timeout=self.request_timeout) as response:  # the owner's own hub
            raw = response.read()
        if not raw:
            return {}
        return json.loads(raw)

    def register(self) -> dict[str, Any]:
        record = self._call(
            "POST",
            "/node/register",
            {
                "name": self.name,
                "node_id": self.name,
                "platform": platform.system(),
                "machine": platform.machine(),
                "arch": platform.machine(),
                "python": platform.python_version(),
                "hostname": socket.gethostname(),
                "address": identity.local_address(),
                "capabilities": ["static-site"],
            },
        )
        self.registered = record.get("node") or None
        return record

    def poll_once(self) -> bool:
        job = (self._call("GET", f"/node/jobs?node={self.node_id}&wait={int(self.poll_wait)}").get("job")) or None
        if not job:
            return False
        job_id = str(job.get("id") or "")
        try:
            result = self.handle(job)
        except NodeError as exc:
            self.last_error = str(exc)
            self._call("POST", f"/node/jobs/{job_id}/result", {"ok": False, "error": str(exc)})
            return True
        except Exception as exc:  # noqa: BLE001 - a bad job must not kill the loop
            self.last_error = f"{type(exc).__name__}: {exc}"
            self._call("POST", f"/node/jobs/{job_id}/result", {"ok": False, "error": self.last_error})
            return True
        self.jobs_run += 1
        self._call("POST", f"/node/jobs/{job_id}/result", {"ok": True, "result": result})
        return True

    # -- work ----------------------------------------------------------
    def handle(self, job: dict[str, Any]) -> dict[str, Any]:
        kind = str(job.get("kind") or "")
        payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
        if kind == "ping":
            return self.ping()
        if kind == "deploy":
            return deploy_site(
                site=str(payload.get("site") or ""),
                files=payload.get("files"),
                port=int(payload["port"]) if payload.get("port") else None,
                bind=str(payload.get("bind") or "127.0.0.1"),
                home=self.home,
            )
        if kind == "sites":
            return {"sites": list_sites(self.home)}
        if kind == "stop":
            return stop_site(site=str(payload.get("site") or ""), home=self.home)
        if kind == "desktop":
            from . import desktop_job
            return desktop_job.run(payload, self.cfg)
        raise NodeError(f"this node does not run job kind {kind!r}")

    def ping(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "platform": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "hostname": socket.gethostname(),
            "address": identity.local_address(),
            "sites": len(load_sites(self.home)),
            "jobs_run": self.jobs_run,
            "at": _stamp(),
        }

    def run(self, *, iterations: int | None = None, stop_event: Any = None, on_error: Any = None) -> int:
        """Poll until stopped. Network failures back off; they do not exit."""
        delay = 1.0
        ran = 0
        while stop_event is None or not stop_event.is_set():
            if iterations is not None and ran >= iterations:
                break
            try:
                if self.registered is None:
                    self.register()
                did = self.poll_once()
                self.last_error = ""
                delay = 1.0
                ran += 1 if did else 0
            except (URLError, OSError, json.JSONDecodeError) as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                self.registered = None
                if on_error is not None:
                    on_error(self.last_error)
                if stop_event is not None:
                    stop_event.wait(delay)
                else:
                    time.sleep(delay)
                delay = min(delay * 2, 30.0)
            except HTTPError as exc:
                self.last_error = f"the hub answered {exc.code}"
                self.registered = None
                if on_error is not None:
                    on_error(self.last_error)
                if stop_event is not None:
                    stop_event.wait(delay)
                else:
                    time.sleep(delay)
                delay = min(delay * 2, 30.0)
        return ran


__all__ = [
    "Agent",
    "NodeError",
    "deploy_site",
    "list_sites",
    "load_sites",
    "sites_root",
    "stop_site",
]
