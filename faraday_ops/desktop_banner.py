"""A banner on screen while Faraday has control of the computer.

While a desktop grant is live, Faraday can move the pointer and type, and
nothing on screen says so. This module shows a small always-on-top window with
the time left and a Stop button, so the owner — or anyone else at the machine —
can see that Faraday has control and end it there and then, without the hub, a
terminal or the STOP file.

It uses Tk, which ships with python.org Python on Linux, macOS and Windows, so
the same code works on all three. The banner is a separate process: it is
started detached by `desktop.grant` and closes itself when the grant expires or
the Stop button is pressed.

Set `FARADAY_NO_BANNER=1` in the environment, or `desktop.banner: false` in
config, to suppress it.
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import desktop as desktop_mod

BANNER_PID_NAME = "desktop-banner.pid"


def seconds_left(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
) -> int | None:
    """Whole seconds until the live grant expires, or None when there is none."""
    moment = now or datetime.now(UTC)
    record = desktop_mod.active_grant(cfg, now=moment, path=path)
    if record is None:
        return None
    expires = desktop_mod._stamp(record.get("expires_at"))
    if expires is None:
        return None
    remaining = (expires - moment).total_seconds()
    return max(0, int(remaining))


def format_left(seconds: int) -> str:
    """`"M:SS"` — `format_left(239) == "3:59"`, `format_left(5) == "0:05"`."""
    seconds = max(0, int(seconds))
    minutes, secs = divmod(seconds, 60)
    return f"{minutes}:{secs:02d}"


class Banner:
    """The on-screen banner: a topmost Tk window with a countdown and a Stop button."""

    def __init__(
        self,
        cfg: dict[str, Any],
        *,
        tk_module: Any,
        now_fn: Any = None,
        path: str | os.PathLike[str] | None = None,
    ) -> None:
        self.cfg = cfg
        self.tk_module = tk_module
        self.now_fn = now_fn or (lambda: datetime.now(UTC))
        self.path = path
        self.root = tk_module.Tk()
        self.root.attributes("-topmost", True)
        self.root.title("Faraday")
        self.label = tk_module.Label(self.root, text="Faraday has control of this computer")
        self.label.pack()
        self.button = tk_module.Button(self.root, text="Stop", command=self.stop)
        self.button.pack()
        self.root.protocol("WM_DELETE_WINDOW", self.stop)

    def tick(self) -> bool:
        """Re-read the grant. True while it is live (and reschedules), False when done."""
        seconds = seconds_left(self.cfg, now=self.now_fn(), path=self.path)
        if seconds is None:
            self.root.destroy()
            return False
        self.label.config(text=f"Faraday has control of this computer - {format_left(seconds)} left")
        self.root.after(1000, self.tick)
        return True

    def stop(self) -> None:
        """Revoke the grant, then close the window. The window closes even if revoke raises."""
        try:
            desktop_mod.revoke(self.cfg, actor="banner", path=self.path)
        except Exception:  # noqa: BLE001, S110
            pass
        self.root.destroy()


def _pid_path(cfg: dict[str, Any]) -> Path:
    return config_mod.data_dir(cfg) / BANNER_PID_NAME


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    except OSError:
        return False
    return True


def start(cfg: dict[str, Any], *, path: str | os.PathLike[str] | None = None) -> str:
    """Start the banner as a detached process. Returns `"shown"` or a reason."""
    if os.environ.get("FARADAY_NO_BANNER"):
        return "not shown: FARADAY_NO_BANNER is set"
    if not bool(config_mod.get(cfg, "desktop", "banner", default=True)):
        return "not shown: desktop.banner is off"
    if sys.platform == "linux" and not (
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    ):
        return "not shown: no display"
    pid_file = _pid_path(cfg)
    try:
        existing = int(pid_file.read_text(encoding="utf-8").strip())
        if _pid_alive(existing):
            return "not shown: already showing"
    except (OSError, ValueError):
        pass
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS
    else:
        kwargs["start_new_session"] = True
    try:
        # The banner process loads the default config, so hand it the grants file this
        # grant was written to; a grant made under another config would be missed.
        grants = str(Path(path)) if path is not None else str(desktop_mod.grants_path(cfg))
        proc = subprocess.Popen(
            [sys.executable, "-m", "faraday_ops.desktop_banner", "--grants", grants], **kwargs
        )
    except OSError as error:
        return "not shown: " + str(error)
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    pid_file.write_text(str(proc.pid), encoding="utf-8")
    return "shown"


def main(argv: list[str] | None = None) -> int:
    """Entry point for `python -m faraday_ops.desktop_banner`."""
    import argparse

    parser = argparse.ArgumentParser(prog="python -m faraday_ops.desktop_banner")
    parser.add_argument("--grants", default=None, help="the grants file to watch")
    args = parser.parse_args(argv)
    cfg = config_mod.load()
    if desktop_mod.active_grant(cfg, path=args.grants) is None:
        return 0
    import tkinter as tk_module

    banner = Banner(cfg, tk_module=tk_module, path=args.grants)
    banner.tick()
    banner.root.mainloop()
    return 0


if __name__ == "__main__":  # pragma: no cover - the banner runs as -m
    raise SystemExit(main())