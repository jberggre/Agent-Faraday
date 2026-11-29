"""A live, private log for each helper run, plus the views over it.

The log is the one source of truth: `faraday watch` and the optional terminal
window only read it. Everything written here is sanitized and run through the
same secret redaction list the offload transcript uses, so a long-lived viewer
cannot become a place where a customer prompt or an API key accumulates.
"""
from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO
from uuid import uuid4

from . import config as config_mod

MODES = ("off", "log", "window")
DEFAULT_LINGER_S = 20
DEFAULT_MAX_WINDOWS = 4
TITLE_LIMIT = 60
FOOTER_RE = re.compile(r"^\[faraday: exit=(\S+) duration=(\S+)\]\s*$")
WINDOWTERMINAL = "gnome-terminal"

_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x9b[0-?]*[ -/]*[@-~]")
_OSC_RE = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|"
    r"\x1b\][^\x07\x1b]*(?:\x1b\\)|"
    r"\x9d[^\x07\x9c]*(?:\x07|\x9c)"
)
_ESC_RE = re.compile(r"\x1b[ -~]")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


class WatchLogError(RuntimeError):
    """The log could not be created safely; the helper run carries on without it."""


def mode(cfg: dict[str, Any]) -> str:
    value = str(config_mod.get(cfg, "offload", "watch", default="off")).strip().lower()
    return value if value in MODES else "off"


def linger_s(cfg: dict[str, Any]) -> int:
    try:
        return max(0, int(config_mod.get(cfg, "offload", "watch_linger_s", default=DEFAULT_LINGER_S)))
    except (TypeError, ValueError):
        return DEFAULT_LINGER_S


def max_windows(cfg: dict[str, Any]) -> int:
    try:
        return max(0, int(config_mod.get(cfg, "offload", "watch_max_windows", default=DEFAULT_MAX_WINDOWS)))
    except (TypeError, ValueError):
        return DEFAULT_MAX_WINDOWS


def watch_dir(cfg: dict[str, Any], *, data_dir: str | os.PathLike[str] | None = None) -> Path:
    root = Path(data_dir) if data_dir is not None else config_mod.data_dir(cfg)
    return root / "watch"


def clean_line(text: str) -> str:
    """One readable line: escapes and controls gone, whitespace flattened."""
    value = _OSC_RE.sub("", str(text or ""))
    value = _ANSI_RE.sub("", value)
    value = _ESC_RE.sub("", value)
    value = value.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return " ".join(_CONTROL_RE.sub("", value).split())


def sanitize(text: str, limit: int | None = TITLE_LIMIT) -> str:
    value = clean_line(text)
    return value if limit is None else value[:limit]


def redact(
    text: str, cfg: dict[str, Any], *, prompt: str = "", env: dict[str, str] | None = None
) -> str:
    """Replace everything offload refuses to log, using offload's own list."""
    from . import offload

    value = str(text or "")
    sensitive = sorted(
        (str(item) for item in offload.sensitive_values(cfg, prompt=prompt, env=env) if item),
        key=len,
        reverse=True,
    )
    for item in sensitive:
        value = value.replace(item, "[redacted]")
    return value


def _write_all(descriptor: int, payload: str) -> None:
    data = payload.encode("utf-8")
    while data:
        written = os.write(descriptor, data)
        if not written:
            break
        data = data[written:]


def _refuse_symlinks(path: Path) -> None:
    candidate = path
    while True:
        if candidate.is_symlink():
            raise WatchLogError(f"symlink refused: {candidate}")
        if candidate.exists() or candidate == candidate.parent:
            return
        candidate = candidate.parent


@dataclass
class WatchLog:
    """An append-only log with a private descriptor and a completion footer."""

    path: Path
    cfg: dict[str, Any]
    provider: str
    title: str
    descriptor: int
    prompt: str = ""
    env: dict[str, str] | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _pending: str = ""
    _header_open: bool = True
    _finished: bool = False

    def note(self, text: str) -> None:
        """A header note, while no helper output has been written yet."""
        self._write_line(f"[faraday: note={sanitize(text, limit=300)}]")

    def retry(self, attempt: int) -> None:
        self._write_line(f"[faraday: retry attempt={attempt}]")

    def append(self, text: str, *, stream: str = "stdout") -> None:
        with self._lock:
            if self._finished:
                return
            self._pending += str(text or "")
            pieces = self._pending.split("\n")
            self._pending = pieces.pop()
            for piece in pieces:
                self._line(piece, stream=stream)

    def finish(self, result: dict[str, Any]) -> None:
        with self._lock:
            if self._finished:
                return
            if self._pending:
                self._line(self._pending, stream="stdout")
                self._pending = ""
            code = result.get("exit_code")
            exit_text = "none" if code is None else str(code)
            duration = float(result.get("duration_ms") or 0) / 1000.0
            self._write_line(f"[faraday: exit={exit_text} duration={duration:.2f}]")
            self._finished = True

    def _line(self, raw: str, *, stream: str) -> None:
        line = redact(clean_line(raw), self.cfg, prompt=self.prompt, env=self.env)
        if not line:
            return
        if stream == "stderr":
            line = f"[stderr] {line}"
        self._header_open = False
        self._write_line(line)

    def _write_line(self, line: str) -> None:
        if self._finished:
            return
        try:
            _write_all(self.descriptor, line + "\n")
        except OSError:
            self._finished = True


def create_at(
    path: Path,
    cfg: dict[str, Any],
    provider: str,
    title: str,
    *,
    prompt: str = "",
    env: dict[str, str] | None = None,
) -> WatchLog:
    """Create one log with O_EXCL|O_NOFOLLOW, 0600, inside a 0700 directory."""
    directory = path.parent
    _refuse_symlinks(directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(directory, 0o700)
    except OSError as exc:
        raise WatchLogError(f"cannot protect {directory}: {exc}") from exc
    if os.path.lexists(path) and path.is_symlink():
        raise WatchLogError(f"symlink refused: {path}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    flags |= getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(path, flags, 0o600)
    except OSError as exc:
        raise WatchLogError(f"cannot create {path}: {exc}") from exc
    started = datetime.now(UTC).isoformat(timespec="seconds")
    header = (
        f"[faraday: provider={sanitize(provider)} "
        f"title={sanitize(title)} started={started}]\n"
    )
    try:
        _write_all(descriptor, header)
    except OSError as exc:
        with contextlib.suppress(OSError):
            os.close(descriptor)
        raise WatchLogError(f"cannot write {path}: {exc}") from exc
    return WatchLog(
        path=path,
        cfg=cfg,
        provider=sanitize(provider),
        title=sanitize(title),
        descriptor=descriptor,
        prompt=prompt,
        env=env,
    )


def create(
    cfg: dict[str, Any],
    provider: str,
    title: str,
    *,
    data_dir: str | os.PathLike[str] | None = None,
    prompt: str = "",
    env: dict[str, str] | None = None,
) -> WatchLog:
    """Create a uniquely named log under `<data_dir>/watch`."""
    directory = watch_dir(cfg, data_dir=data_dir)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    name = f"{stamp}-{sanitize(provider) or 'helper'}-{uuid4().hex[:8]}.log"
    return create_at(directory / name, cfg, provider, title, prompt=prompt, env=env)


def follow(
    path: str | os.PathLike[str],
    *,
    linger_s: int | None = None,
    stdout: TextIO | None = None,
    sleep: Callable[[float], None] | None = None,
    alive: Callable[[], bool] | None = None,
) -> int:
    """Stream a log to the terminal until its footer or owner goes away."""
    out = stdout if stdout is not None else sys.stdout
    wait = sleep if sleep is not None else time.sleep
    target = Path(path)
    if target.is_symlink() or not target.is_file():
        print(f"[faraday] no watch log at {target}", file=out, flush=True)
        return 1
    waited = 0.0
    pending = ""
    done = False
    with target.open("r", encoding="utf-8", errors="replace") as handle:
        while not done:
            chunk = handle.read()
            if chunk:
                pending += chunk
                lines = pending.splitlines(keepends=True)
                pending = ""
                for line in lines:
                    if not line.endswith("\n"):
                        pending = line
                        continue
                    shown = clean_line(line)
                    print(shown, file=out, flush=True)
                    if FOOTER_RE.match(shown):
                        done = True
                        break
            if not done and alive is not None and not alive():
                break
            if not done:
                wait(0.05)
                waited += 0.05
            if waited > 3600.0:
                break
    print("[faraday: log complete]", file=out, flush=True)
    seconds = DEFAULT_LINGER_S if linger_s is None else max(0, linger_s)
    if seconds:
        wait(seconds)
    return 0


def _watcher_processes() -> list[list[str]]:
    argv: list[list[str]] = []
    proc = Path("/proc")
    if not proc.is_dir():
        return argv
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes().decode("utf-8", "replace").split("\0")
        except OSError:
            continue
        parts = [part for part in raw if part]
        if "faraday_ops" in parts and "watch" in parts and "--file" in parts:
            argv.append(parts)
    return argv


def launch(argv: list[str], **kwargs: Any) -> Any:
    return subprocess.Popen(argv, **kwargs)


def open_window(
    log: WatchLog,
    cfg: dict[str, Any],
    *,
    launcher: Callable[..., Any] | None = None,
) -> str | None:
    """Open a read-only view when the desktop can support one; never raise."""
    if mode(cfg) != "window":
        return None

    def fail(reason: str) -> str:
        with contextlib.suppress(Exception):
            log.note(reason)
        return reason

    try:
        if sys.platform != "linux":
            return fail("window fallback: not Linux")
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return fail("window fallback: no display")
        if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            return fail("window fallback: no session bus")
        terminal = shutil.which(WINDOWTERMINAL)
        if not terminal:
            return fail(f"window fallback: {WINDOWTERMINAL} not on PATH")
        limit = max(0, max_windows(cfg))
        if limit == 0:
            return fail("window fallback: cap is zero")
        running = _watcher_processes()
        mine = str(log.path)
        if any(mine in parts for parts in running):
            return None
        if len(running) >= limit:
            return fail(f"window fallback: cap {limit} reached")
        argv = [
            terminal,
            f"--title={sanitize(log.title)}",
            "--",
            sys.executable,
            "-m",
            "faraday_ops",
            "watch",
            "--file",
            mine,
            "--linger",
            str(linger_s(cfg)),
        ]
        start = launcher if launcher is not None else launch
        start(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return None
    except Exception as exc:  # noqa: BLE001 - a view must not fail a helper
        return fail(f"window fallback: {type(exc).__name__}: {exc}")
