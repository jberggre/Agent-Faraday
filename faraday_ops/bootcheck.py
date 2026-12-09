"""After a restart: is everything that should be running actually running?

systemd starts the enabled units on its own (with `linger` on, even before anyone logs in). This is
the check that follows: it waits for the slow ones, restarts a service that came up failed (twice at
most), confirms the model server answers and the GPU can be read, writes a report, and, if
anything is still wrong, leaves one item for the owner instead of failing quietly.

Nothing here needs a model or the GPU. It only runs `systemctl --user`, asks the model server a
question, and reads the card.
"""

from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config as config_mod
from . import memoryfiles, needs_owner, paths

Runner = Callable[[Sequence[str]], Any]
POLL_S = 10
RESTART_TRIES = 2
RESTART_SETTLE_S = 15
SELF = "faraday-bootcheck.service"
TITLE = "The boot check found something not running"


def _default_runner(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(list(argv), capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(list(argv), 127, "", str(exc))


def _systemctl(runner: Runner, *args: str) -> Any:
    return runner(["systemctl", "--user", *args])


def expected_units(runner: Runner) -> tuple[list[str], list[str]]:
    """(always-on services, timers). A service that has a timer is a one-shot job and is not expected up."""
    result = _systemctl(runner, "list-unit-files", "faraday*", "--no-legend")
    services: list[str] = []
    timers: list[str] = []
    for line in str(getattr(result, "stdout", "") or "").splitlines():
        parts = line.split()
        if len(parts) < 2 or parts[1] != "enabled":
            continue
        (timers if parts[0].endswith(".timer") else services).append(parts[0])
    timer_bases = {name.removesuffix(".timer") for name in timers}
    services = [
        name
        for name in services
        if name.endswith(".service")
        and name.removesuffix(".service") not in timer_bases
        and name != SELF  # still "activating" while it checks, so it would wait for itself
    ]
    return sorted(services), sorted(timers)


def unit_state(runner: Runner, name: str) -> str:
    result = _systemctl(runner, "is-active", name)
    return str(getattr(result, "stdout", "") or "").strip() or "unknown"


def _ollama_answers(cfg: dict[str, Any]) -> bool:
    host = str(config_mod.get(cfg, "models", "local_ollama_host", default="http://127.0.0.1:11434")).rstrip("/")
    try:
        with urllib.request.urlopen(f"{host}/api/tags", timeout=3) as response:
            return 200 <= int(response.status) < 300
    except (OSError, urllib.error.URLError, ValueError):
        return False


def _llama_answers(cfg: dict[str, Any]) -> bool:
    raw = str(config_mod.get(cfg, "models", "local_llama_host", default="") or "").strip().rstrip("/")
    if not raw:
        return True
    root = raw[:-3] if raw.endswith("/v1") else raw
    for path in ("/running", "/health", "/v1/models"):
        try:
            with urllib.request.urlopen(f"{root}{path}", timeout=3) as response:
                if 200 <= int(response.status) < 300:
                    return True
        except (OSError, urllib.error.URLError, ValueError):
            pass
    return False


def _service_sandbox() -> tuple[bool, str]:
    """Can a build start in the context the services run in? Asked from a transient user unit, not this shell.

    A terminal or an app may carry permissions a service does not (Ubuntu's AppArmor allows user
    namespaces for some programs only), so a check from here can pass while the control server
    refuses every build. Where the answer cannot be had, say it is fine rather than raise an alarm.
    """
    import os as _os
    import sys

    if not sys.platform.startswith("linux") or _os.environ.get("FARADAY_ALLOW_NO_SANDBOX") == "1":
        return True, ""
    code = (
        "import json;from faraday_ops.workbench import sandbox;ok,why=sandbox.diagnose();print(json.dumps([ok,why]))"
    )
    try:
        result = subprocess.run(
            ["systemd-run", "--user", "--wait", "--pipe", "--quiet", f"--working-directory={config_mod.REPO_ROOT}",
             "--", sys.executable, "-c", code],
            capture_output=True, text=True, timeout=60, check=False,
        )
        ok, why = json.loads(result.stdout.strip().splitlines()[-1])
        return bool(ok), str(why)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return True, ""


def _gpu_readable() -> bool:
    from . import budget

    sample = budget.sample_gpu()
    # A machine with no GPU driver has nothing to read; only a driver that is silent is a problem.
    return bool(sample.measured) or not getattr(sample, "driver_present", False)


def run(
    cfg: dict[str, Any],
    *,
    runner: Runner | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    ollama: Callable[[], bool] | None = None,
    gpu: Callable[[], bool] | None = None,
    sandbox: Callable[[], tuple[bool, str]] | None = None,
    state_path: str | Path | None = None,
    wait_s: float = 240.0,
    restart: bool = True,
    record: bool = True,
) -> dict[str, Any]:
    runner = runner or _default_runner
    ollama = ollama or (lambda: _ollama_answers(cfg))
    gpu = gpu or _gpu_readable
    # With a runner injected (a test) the real probe would start a transient unit; skip it there.
    sandbox = sandbox or (_service_sandbox if runner is None else (lambda: (True, "")))
    services, timers = expected_units(runner)
    names = [*services, *timers]
    states = {name: unit_state(runner, name) for name in names}
    model_up = ollama()

    # Slow units are given time: only a unit that is still not active after the wait is restarted.
    waited = 0.0
    while waited < wait_s and (not model_up or any(state != "active" for state in states.values())):
        sleeper(POLL_S)
        waited += POLL_S
        states = {name: unit_state(runner, name) for name in names}
        model_up = model_up or ollama()

    units: list[dict[str, Any]] = []
    problems: list[str] = []
    for name in names:
        restarted = False
        tries = 0
        while restart and states[name] != "active" and tries < RESTART_TRIES:
            _systemctl(runner, "restart", name)
            restarted = True
            tries += 1
            sleeper(RESTART_SETTLE_S)
            states[name] = unit_state(runner, name)
        units.append({"name": name, "kind": "timer" if name.endswith(".timer") else "service", "state": states[name], "restarted": restarted})
        if states[name] != "active":
            problems.append(f"{name} is {states[name]}" + (f" after {tries} restarts" if restarted else ""))
    if not model_up:
        problems.append("the model server (ollama) is not answering; run `sudo systemctl restart ollama`")
    llama_up = _llama_answers(cfg)
    if not llama_up:
        problems.append("llama-swap is not answering; run `systemctl --user restart faraday-llama.service`")
    gpu_ok = gpu()
    if not gpu_ok:
        problems.append("the GPU cannot be read (nvidia-smi is silent), so local models stay off")

    sandbox_ok, sandbox_why = sandbox()
    if not sandbox_ok:
        problems.append(f"Build runs will be refused: {sandbox_why}")
    report = {
        "ok": not problems,
        "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "units": units,
        "ollama": model_up,
        "llama_cpp": llama_up,
        "gpu_readable": gpu_ok,
        "sandbox": sandbox_ok,
        "problems": problems,
    }
    if record:  # a read-only look (the chat's status tool) writes no report and raises no owner item
        target = Path(state_path) if state_path else paths.subdir("state") / "bootcheck.json"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            memoryfiles.write_private(target, json.dumps(report, indent=2) + "\n")
        except OSError:
            report["report_error"] = f"could not write {target}"
        _tell_the_owner(cfg, problems)
    return report


def _tell_the_owner(cfg: dict[str, Any], problems: list[str]) -> None:
    """One open item while something is wrong; closed again when a later check is clean."""
    try:
        if problems:
            needs_owner.record(cfg, title=TITLE, detail="; ".join(problems), kind="blocker", source="bootcheck")
            return
        for item in needs_owner.open_items(cfg):
            if item.get("source") == "bootcheck":
                needs_owner.resolve(cfg, str(item.get("id")))
    except (OSError, ValueError, KeyError):
        return  # the report file still says what happened


# -- `faraday ok`: the one command to run after a restart -----------------------------
CAMPAIGN_SCRIPT = config_mod.REPO_ROOT / "tools" / "campaign_cycle.sh"
CAMPAIGN_TREE = config_mod.REPO_ROOT / ".worktrees" / "campaign"


def minutes_left_today(cfg: dict[str, Any]) -> float:
    from . import budget

    state = budget.load_state(cfg)
    return max(0.0, float(budget.daily_cap(cfg)) - float(budget.spent_minutes(state, budget.local_day(cfg))))


def campaign_is_running() -> bool:
    try:
        found = subprocess.run(["pgrep", "-f", "tools/campaign_cycle.sh"], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return found.returncode == 0 and bool(found.stdout.strip())


def start_campaign() -> str:
    """Start the validation loop in the background; returns a plain sentence about what happened."""
    if not CAMPAIGN_SCRIPT.exists() or not CAMPAIGN_TREE.exists():
        return "the campaign is not set up here (no tools/campaign_cycle.sh or .worktrees/campaign)"
    if campaign_is_running():
        return "the campaign is already running"
    log = CAMPAIGN_TREE / "campaign" / "start.log"
    (CAMPAIGN_TREE / "STOP").unlink(missing_ok=True)  # starting it again is the owner's yes
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "ab") as handle:
            process = subprocess.Popen(
                [str(CAMPAIGN_SCRIPT)], stdout=handle, stderr=handle, stdin=subprocess.DEVNULL, start_new_session=True,
            )
    except OSError as exc:
        return f"could not start the campaign: {exc}"
    return f"started the campaign (pid {process.pid}); it logs to {log}"


def all_good(
    cfg: dict[str, Any],
    *,
    gpu_minutes_left: float | None = None,
    campaign_running: bool | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """The check plus a plain-words verdict. `lines` is what a person reads."""
    kwargs.setdefault("wait_s", 90.0)
    report = run(cfg, **kwargs)
    minutes = minutes_left_today(cfg) if gpu_minutes_left is None else float(gpu_minutes_left)
    running = campaign_is_running() if campaign_running is None else bool(campaign_running)
    services = [u for u in report["units"]]
    up = sum(1 for u in services if u["state"] == "active")
    fixed = sum(1 for u in services if u["restarted"] and u["state"] == "active")
    lines = ["Faraday check after restart", ""]
    lines.append(f"  services   {up} of {len(services)} running" + (f" ({fixed} restarted by this check)" if fixed else ""))
    lines.append(f"  model      {'answering' if report['ollama'] else 'NOT answering'}")
    if report["gpu_readable"]:
        left = f"{minutes:.0f} minutes of local-model time left today"
        lines.append(f"  GPU        readable, {left}" + ("; it resets at local midnight" if minutes < 1 else ""))
    else:
        lines.append("  GPU        cannot be read")
    items = [i for i in needs_owner.open_items(cfg) if i.get("source") != "bootcheck"]
    if items:
        lines.append(f"  needs you  {len(items)} waiting:")
        lines.extend(f"               - {i.get('title')}" for i in items[:6])
    else:
        lines.append("  needs you  nothing")
    lines.append("  builds     " + ("can start (the sandbox works where the services run)" if report["sandbox"] else "REFUSED (no sandbox for the services; see below)"))
    if CAMPAIGN_SCRIPT.exists():
        lines.append("  campaign   " + ("running" if running else "not running (start it with: faraday ok --campaign)"))
    lines.append("")
    if report["ok"]:
        lines.append("ALL GOOD")
    else:
        lines.append("NOT ALL GOOD")
        for problem in report["problems"]:
            lines.append(f"  - {problem}")
            name = problem.split(" ", 1)[0]
            if name.startswith("faraday-"):
                lines.append(f"    look: journalctl --user -u {name} -n 30")
    return {"ok": report["ok"], "lines": lines, "report": report, "gpu_minutes_left": minutes, "owner_items": len(items), "campaign_running": running}

