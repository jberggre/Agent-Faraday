"""Starting and stopping the eye alongside the console.

The console never waits on the eye and never fails because of it: any problem
becomes a notice. `cells` and `off` need no process (the cells backend is the
console's own art column).
"""
from __future__ import annotations

import atexit
import contextlib
import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from faraday_ops import childenv
from faraday_ops.eye.choose import Probes, choose
from faraday_ops.eye import run as eye_run
from faraday_ops.eye.run import RealProbes, eye_settings

NO_PROCESS = ("cells", "off")


@dataclass
class EyeHandle:
    backend: str = "off"
    reason: str = ""
    notice: str = ""
    proc: Any = field(default=None, repr=False)

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        with contextlib.suppress(Exception):
            atexit.unregister(self.stop)
        if proc is None:
            return
        with contextlib.suppress(Exception):
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()


def start(
    cfg: Mapping[str, Any],
    *,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    probes: Probes | None = None,
    popen: Callable[..., Any] = subprocess.Popen,
) -> EyeHandle:
    settings = eye_settings(cfg)
    if not settings["enabled"]:
        return EyeHandle("off", "disabled in config")
    try:
        choice = choose(
            os.environ if env is None else env,
            sys.platform if platform is None else platform,
            probes or RealProbes(query=False),
            settings["backend"],
            available=lambda name: eye_run.factory_for(name) is not None,
        )
    except Exception as exc:  # noqa: BLE001 - never crash the console
        return EyeHandle("cells", "", f"eye backend choice failed: {exc}")
    if choice.backend == "image":
        # A detached child cannot draw on the console's terminal without racing
        # Textual's own output, so the console never starts one.
        return EyeHandle("cells", "image layer under the console is planned")
    if choice.backend in NO_PROCESS:
        return EyeHandle(choice.backend, choice.reason)
    command = [sys.executable, "-m", "faraday_ops", "eye", "--backend", choice.backend,
               "--parent-pid", str(os.getpid())]
    # The console holds every hydrated provider key; the eye needs a display
    # and FARADAY_HOME, not those.
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "env": childenv.scrubbed({**os.environ, **(env or {})}),
    }
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
        )
    else:
        kwargs["start_new_session"] = True
    try:
        proc = popen(command, **kwargs)
    except Exception as exc:  # noqa: BLE001 - a missing interpreter is a notice
        return EyeHandle("cells", choice.reason, f"eye did not start: {exc}")
    handle = EyeHandle(choice.backend, choice.reason, proc=proc)
    atexit.register(handle.stop)
    return handle
