"""Declarative daemons, rendered into systemd --user units.

`~/.faraday/daemons.json` is the source of truth; `~/.faraday/units/` is a build
output. That direction matters. A hand-edited unit is overwritten on the next
apply and shows up as drift, so the operator edits one file and the dashboard
edits the same file, never the units.

The generated-and-installed split also keeps this module testable: rendering and
diffing are pure functions, and every `systemctl` call goes through an injectable
runner. Nothing here writes outside the units directory, and nothing restarts a
unit that did not change.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from . import paths

SCHEMA_VERSION = 1
CADENCES = (
    "continuous",
    "daily_light",
    "weekly_heavy",
    "interval",
    "on_demand",
    "cron",
)
APPROVALS = ("smart", "manual", "yolo")
GPU_POLICIES = (
    "free_subagent_first",
    "cpu_only",
    "local_gpu_shared",
    "local_gpu_exclusive",
)
# What systemd calls "enabled enough" to start at boot. `linked` is not: the
# file is in the search path but nothing pulls it in.
MANAGER_ENABLED = ("enabled", "static", "alias", "generated")
# A unit that is doing its job. A restart that is still landing is not drift.
LIVE_STATES = ("active", "activating", "reloading")
NAME_RE = re.compile(r"^[a-z][a-z0-9-]{1,40}$")
MODEL_RE = re.compile(r"^[A-Za-z0-9_.:/@+\-]+$")
DEFAULT_TIMEOUT_S = 900
Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def _use_launchd() -> bool:
    """Return True when the launchd backend should be used.

    The env var FARADAY_UNIT_BACKEND overrides the platform: "systemd" forces
    the systemd path, "launchd" forces the launchd path. When unset, the
    platform decides (darwin -> launchd, everything else -> systemd).
    """
    backend = os.environ.get("FARADAY_UNIT_BACKEND", "")
    if backend == "systemd":
        return False
    if backend == "launchd":
        return True
    return sys.platform == "darwin"


class UnitError(ValueError):
    """A daemon spec, or the request to write it, is not usable."""


@dataclass(frozen=True)
class Cadence:
    tier: str
    at: str = "02:30"
    interval: str = "15min"
    on_calendar: str = ""

    def as_dict(self) -> dict[str, str]:
        payload = {"tier": self.tier, "at": self.at, "interval": self.interval}
        if self.on_calendar:
            payload["on_calendar"] = self.on_calendar
        return payload


@dataclass(frozen=True)
class DaemonSpec:
    name: str
    command: tuple[str, ...]
    cwd: str = ""
    description: str = ""
    enabled: bool = True
    cadence: Cadence = field(default_factory=lambda: Cadence("continuous"))
    approval: str = "smart"
    gpu_policy: str = "cpu_only"
    timeout_s: int = DEFAULT_TIMEOUT_S
    restart: str = "always"
    env: dict[str, str] = field(default_factory=dict)
    model: str = ""
    # When set, the declared unit body is this directory's `<unit>.service` and
    # `<unit>.timer` instead of a render. The deployed units carry directives
    # the renderer does not model (EnvironmentFile, append logs, timer cadences),
    # and copying them here would be a second source of truth that drifts.
    template_dir: str = ""

    @property
    def unit(self) -> str:
        return f"faraday-{self.name}"

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "command": list(self.command),
            "cwd": self.cwd,
            "description": self.description,
            "enabled": self.enabled,
            "cadence": self.cadence.as_dict(),
            "approval": self.approval,
            "gpu_policy": self.gpu_policy,
            "timeout_s": self.timeout_s,
            "restart": self.restart,
            "env": dict(self.env),
            "template_dir": self.template_dir,
        }
        if self.model:
            data["model"] = self.model
        return data


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------
def _text(value: Any, label: str, default: str = "") -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise UnitError(f"{label} must be a string")
    text = value.strip()
    if any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise UnitError(f"{label} must be a single line with no control characters")
    return text


def _command(value: Any, label: str) -> tuple[str, ...]:
    if isinstance(value, str):
        try:
            parts = tuple(shlex.split(value))
        except ValueError as exc:
            raise UnitError(f"{label} is not a valid command line: {exc}") from exc
    elif isinstance(value, (list, tuple)):
        parts = tuple(str(part) for part in value)
    else:
        raise UnitError(f"{label} must be a list of arguments or a string")
    if not parts:
        raise UnitError(f"{label} is empty")
    for part in parts:
        if any(character in part for character in ("\n", "\r", "\0")):
            raise UnitError(f"{label} must not contain a newline or NUL byte")
    return parts


ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _env_map(value: Any, label: str) -> dict[str, str]:
    """A unit's environment, validated as names and single-line values.

    A newline in either half would render a second `Environment=` line (or worse,
    a `[Service]` directive), so it is refused here rather than quoted around.
    """
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise UnitError(f"{label} must be a mapping")
    env: dict[str, str] = {}
    for key, raw in value.items():
        name = str(key)
        body = str(raw)
        if not ENV_KEY_RE.match(name):
            raise UnitError(f"{label}: {name!r} is not a valid environment name")
        if any(character in body for character in ("\n", "\r", "\0")):
            raise UnitError(f"{label}.{name} must be a single line")
        env[name] = body
    return env


def parse_env(value: Any) -> dict[str, str]:
    """`KEY=VALUE` lines (or a mapping) to a validated environment.

    The dashboard's editor hands its text here so a malformed line is a named
    refusal from this module, not a parse error in the UI.
    """
    if value is None:
        return {}
    if isinstance(value, dict):
        return _env_map(value, "env")
    if not isinstance(value, str):
        raise UnitError("env must be KEY=VALUE lines or a mapping")
    pairs: dict[str, str] = {}
    for number, line in enumerate(value.splitlines(), start=1):
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        if "=" not in text:
            raise UnitError(f"env line {number} is not KEY=VALUE: {text!r}")
        key, separating, body = text.partition("=")
        key = key.strip()
        if not key or not separating:
            raise UnitError(f"env line {number} has no name")
        pairs[key] = body.strip()
    return _env_map(pairs, "env")


def _clock(value: Any, label: str, default: str) -> str:
    text = _text(value, label, default) or default
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", text):
        raise UnitError(f"{label} must be HH:MM in 24-hour local time")
    return text


def _interval(value: Any, label: str, default: str) -> str:
    text = _text(value, label, default) or default
    if not re.fullmatch(r"\d{1,4}(s|min|h|d)", text):
        raise UnitError(f"{label} must be a systemd duration such as 15min or 6h")
    return text


def _on_calendar(value: Any, label: str) -> str:
    text = _text(value, label, "")
    if not text:
        raise UnitError(f"{label} is required for the cron cadence")
    if any(character in text for character in ("\n", "\r", "\0")):
        raise UnitError(f"{label} must be a single line")
    if len(text) > 200:
        raise UnitError(f"{label} is too long")
    return text


def parse_daemon(payload: Any) -> DaemonSpec:
    if not isinstance(payload, dict):
        raise UnitError("each daemon must be a mapping")
    name = _text(payload.get("name"), "daemon name")
    if not NAME_RE.match(name):
        raise UnitError(
            f"daemon name {name!r} must be lower-case words separated by hyphens"
        )
    cadence_raw = payload.get("cadence")
    if isinstance(cadence_raw, str):
        cadence_raw = {"tier": cadence_raw}
    if cadence_raw is None:
        cadence_raw = {}
    if not isinstance(cadence_raw, dict):
        raise UnitError(f"{name}.cadence must be a mapping or a tier name")
    tier = (
        _text(cadence_raw.get("tier"), f"{name}.cadence.tier", "continuous")
        or "continuous"
    )
    if tier not in CADENCES:
        raise UnitError(f"{name}.cadence.tier must be one of {', '.join(CADENCES)}")
    cadence = Cadence(
        tier=tier,
        at=_clock(cadence_raw.get("at"), f"{name}.cadence.at", "02:30"),
        interval=_interval(
            cadence_raw.get("interval"), f"{name}.cadence.interval", "15min"
        ),
        on_calendar=(
            _on_calendar(cadence_raw.get("on_calendar"), f"{name}.cadence.on_calendar")
            if tier == "cron"
            else ""
        ),
    )
    approval = _text(payload.get("approval"), f"{name}.approval", "smart") or "smart"
    if approval not in APPROVALS:
        raise UnitError(f"{name}.approval must be one of {', '.join(APPROVALS)}")
    policy = (
        _text(payload.get("gpu_policy"), f"{name}.gpu_policy", "cpu_only") or "cpu_only"
    )
    if policy not in GPU_POLICIES:
        raise UnitError(f"{name}.gpu_policy must be one of {', '.join(GPU_POLICIES)}")
    env = _env_map(payload.get("env") or {}, f"{name}.env")
    try:
        timeout_s = int(payload.get("timeout_s", DEFAULT_TIMEOUT_S))
    except (TypeError, ValueError) as exc:
        raise UnitError(f"{name}.timeout_s must be an integer") from exc
    if timeout_s <= 0:
        raise UnitError(f"{name}.timeout_s must be positive")
    restart = _text(payload.get("restart"), f"{name}.restart", "always") or "always"
    if restart not in ("always", "on-failure", "no"):
        raise UnitError(f"{name}.restart must be always, on-failure or no")
    template_dir = _text(payload.get("template_dir"), f"{name}.template_dir", "")
    if template_dir and ".." in Path(template_dir).parts:
        raise UnitError(f"{name}.template_dir must not contain '..'")
    model_raw = payload.get("model")
    model = _text(model_raw, f"{name}.model", "")
    if model and not MODEL_RE.fullmatch(model):
        raise UnitError(
            rf"{name}.model must match A-Za-z0-9_.:/@+- (no spaces or newlines)"
        )
    return DaemonSpec(
        name=name,
        command=_command(payload.get("command"), f"{name}.command"),
        cwd=_text(payload.get("cwd"), f"{name}.cwd"),
        description=_text(payload.get("description"), f"{name}.description")
        or f"Faraday {name}",
        enabled=bool(payload.get("enabled", True)),
        cadence=cadence,
        approval=approval,
        gpu_policy=policy,
        timeout_s=timeout_s,
        restart=restart,
        env=env,
        template_dir=template_dir,
        model=model,
    )


def parse_document(payload: Any) -> list[DaemonSpec]:
    if not isinstance(payload, dict):
        raise UnitError("daemons.json must be a mapping")
    daemons = payload.get("daemons")
    if daemons is None:
        raise UnitError("daemons.json has no 'daemons' list")
    if not isinstance(daemons, list):
        raise UnitError("daemons must be a list")
    specs = [parse_daemon(entry) for entry in daemons]
    names = [spec.name for spec in specs]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise UnitError(f"duplicate daemon names: {', '.join(duplicates)}")
    return specs


def document(specs: Iterable[DaemonSpec]) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "daemons": [spec.as_dict() for spec in specs],
    }


def document_text(specs: Iterable[DaemonSpec]) -> str:
    """The exact bytes `save` writes, for previews and stale checks."""
    return json.dumps(document(specs), indent=2, sort_keys=False) + "\n"


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------
def _quote(parts: Iterable[str]) -> str:
    return " ".join(shlex.quote(part) for part in parts)


def exec_start(spec: DaemonSpec) -> str:
    """An absolute ExecStart, because systemd refuses a relative one.

    A declaration may say `.venv/bin/python` as long as it also names an absolute
    `cwd`; resolving here means the unit file is usable by the manager and the
    error names the field, rather than systemd failing at load time.
    """
    first, *rest = spec.command
    if not os.path.isabs(first):
        if not spec.cwd or not os.path.isabs(spec.cwd):
            raise UnitError(
                f"{spec.name}.command[0] must be absolute, or {spec.name}.cwd must be absolute"
            )
        first = str(Path(spec.cwd) / first)
    return _quote([first, *rest])


def _template_body(spec: DaemonSpec, filename: str) -> str | None:
    """The declared unit body, or None when this spec renders its own."""
    if not spec.template_dir:
        return None
    base = Path(spec.template_dir)
    if not base.is_absolute():
        base = Path(__file__).resolve().parent.parent / base
    target = base / filename
    try:
        return target.read_text(encoding="utf-8")
    except OSError as exc:
        raise UnitError(f"cannot read {target}: {exc}") from exc


def render_service(spec: DaemonSpec) -> str:
    declared = _template_body(spec, f"{spec.unit}.service")
    if declared is not None:
        return declared
    one_shot = spec.cadence.tier != "continuous"
    lines = [
        "[Unit]",
        f"Description={spec.description}",
        "After=network-online.target",
        "Wants=network-online.target",
        "",
        "[Service]",
        # A one-shot job that a timer triggers must exit and stay exited:
        # `Restart=always` would run `refresh` in a loop and is invalid for
        # Type=oneshot anyway.
        "Type=oneshot" if one_shot else "Type=simple",
    ]
    if spec.cwd:
        lines.append(f"WorkingDirectory={spec.cwd}")
    lines.append("Environment=PYTHONUNBUFFERED=1")
    lines.append("Environment=FARADAY_APPROVAL=" + spec.approval)
    lines.append("Environment=FARADAY_GPU_POLICY=" + spec.gpu_policy)
    for key, value in sorted(spec.env.items()):
        lines.append(f"Environment={key}={value}")
    lines.append(f"ExecStart={exec_start(spec)}")
    lines.append(f"TimeoutStartSec={spec.timeout_s}")
    if one_shot:
        lines.append("Restart=no")
    else:
        lines.append(f"Restart={spec.restart}")
        lines.append("RestartSec=15")
    if spec.gpu_policy != "local_gpu_exclusive":
        lines.append("Nice=10")
    lines.append("")
    lines.append("[Install]")
    lines.append("WantedBy=default.target")
    return "\n".join(lines) + "\n"


def _systemd_calendar(spec: DaemonSpec) -> str:
    if spec.cadence.tier == "cron":
        return spec.cadence.on_calendar
    hour, minute = spec.cadence.at.split(":")
    if spec.cadence.tier == "weekly_heavy":
        return f"Sun *-*-* {int(hour)}:{minute}:00"
    return f"*-*-* {int(hour)}:{minute}:00"


def calendar_expression(spec: DaemonSpec) -> str:
    """The OnCalendar value for a calendar-driven cadence."""
    return _systemd_calendar(spec)


def render_timer(spec: DaemonSpec) -> str:
    declared = _template_body(spec, f"{spec.unit}.timer")
    if declared is not None:
        return declared
    lines = ["[Unit]", f"Description=Timer for {spec.name}", ""]
    if spec.cadence.tier == "interval":
        lines += [
            "[Timer]",
            f"OnUnitActiveSec={spec.cadence.interval}",
            "OnBootSec=2min",
        ]
    elif spec.cadence.tier in ("weekly_heavy", "cron"):
        lines += ["[Timer]", f"OnCalendar={_systemd_calendar(spec)}", "Persistent=true"]
    else:
        lines += ["[Timer]", f"OnCalendar={_systemd_calendar(spec)}", "Persistent=true"]
    lines += [
        "Unit=" + spec.unit + ".service",
        "",
        "[Install]",
        "WantedBy=timers.target",
    ]
    return "\n".join(lines) + "\n"


def dropin_files(spec: DaemonSpec) -> dict[str, str]:
    """Drop-in that sets FARADAY_MODEL for a spec with a model."""
    if not spec.model:
        return {}
    name = f"{spec.unit}.service.d/model.conf"
    body = "[Service]\nEnvironment=FARADAY_MODEL=" + spec.model + "\n"
    return {name: body}


def units_for(spec: DaemonSpec) -> dict[str, str]:
    """Every file this spec owns. `continuous` is a service; the rest add a timer."""
    files = {f"{spec.unit}.service": render_service(spec)}
    # `on_demand` keeps the service so it can be started, but installs no timer.
    if spec.cadence.tier not in ("continuous", "on_demand"):
        files[f"{spec.unit}.timer"] = render_timer(spec)
    return files


def expected_files(specs: Iterable[DaemonSpec]) -> dict[str, str]:
    out: dict[str, str] = {}
    for spec in specs:
        out.update(units_for(spec))
        out.update(dropin_files(spec))
    return out


# --------------------------------------------------------------------------
# Files
# --------------------------------------------------------------------------


def load(path: str | os.PathLike[str] | None = None) -> list[DaemonSpec]:
    target = Path(path) if path else paths.daemons_file()
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, json.JSONDecodeError) as exc:
        raise UnitError(f"cannot read {target}: {exc}") from exc
    return parse_document(payload)


def save(
    specs: Iterable[DaemonSpec],
    path: str | os.PathLike[str] | None = None,
) -> Path:
    target = Path(path) if path else paths.daemons_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    body = document_text(specs)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(body, encoding="utf-8")
    os.replace(temporary, target)
    return target


def _inside(path: Path, directory: Path) -> bool:
    try:
        path.resolve().relative_to(directory.resolve())
    except ValueError:
        return False
    return True


def systemctl_command() -> tuple[str, ...]:
    """The user manager to ask.

    `FARADAY_SYSTEMCTL` exists so a drill (or a container with its own bus) can
    point at a stand-in without teaching the renderer a second code path. The
    default is the owner's own manager, never a system-wide one.
    """
    override = os.environ.get("FARADAY_SYSTEMCTL")
    if override:
        return tuple(shlex.split(override))
    return ("systemctl", "--user")


def _default_runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
        check=False,
    )


# --------------------------------------------------------------------------
# Apply
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class ApplyReport:
    written: tuple[str, ...] = ()
    unchanged: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    linked: tuple[str, ...] = ()
    reloaded: bool = False
    restarted: tuple[str, ...] = ()
    started: tuple[str, ...] = ()
    enabled: tuple[str, ...] = ()
    disabled: tuple[str, ...] = ()
    failed: tuple[dict[str, str], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "written": list(self.written),
            "unchanged": list(self.unchanged),
            "removed": list(self.removed),
            "linked": list(self.linked),
            "reloaded": self.reloaded,
            "restarted": list(self.restarted),
            "started": list(self.started),
            "enabled": list(self.enabled),
            "disabled": list(self.disabled),
            "failed": list(self.failed),
        }


def systemd_user_dir() -> Path:
    """Where the user manager actually looks, which is not `~/.faraday/units`."""
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(
        os.path.expanduser("~"), ".config"
    )
    return Path(base) / "systemd" / "user"


def service_unit(spec: DaemonSpec) -> str:
    return f"{spec.unit}.service"


def wants_enabled(spec: DaemonSpec) -> bool:
    """Whether the declaration asks the manager to keep this unit enabled.

    An on-demand unit is installed but not enabled: nothing pulls it in at boot,
    only an explicit `systemctl start`. A disabled unit is not installed at all.
    """
    return spec.enabled and spec.cadence.tier != "on_demand"


def managed_unit(spec: DaemonSpec) -> str:
    """The unit the manager is asked to keep active.

    A scheduled job is driven by its timer; restarting its one-shot service would
    *run the job*, which is not what a declaration edit means.
    """
    if spec.cadence.tier in ("continuous", "on_demand"):
        return service_unit(spec)
    return f"{spec.unit}.timer"


def _show(call: Runner, systemctl: tuple[str, ...], unit: str) -> dict[str, str]:
    result = call(
        [
            *systemctl,
            "show",
            unit,
            "-p",
            "LoadState",
            "-p",
            "UnitFileState",
            "-p",
            "ActiveState",
        ]
    )
    state: dict[str, str] = {}
    if result.returncode != 0:
        return state
    for line in (result.stdout or "").splitlines():
        key, _, value = line.partition("=")
        if key:
            state[key.strip()] = value.strip()
    return state


def apply(
    specs: Iterable[DaemonSpec],
    *,
    unit_dir: str | os.PathLike[str] | None = None,
    user_dir: str | os.PathLike[str] | None = None,
    run: bool = True,
    reconcile: bool = False,
    only: Iterable[str] | None = None,
    runner: Runner | None = None,
    systemctl: tuple[str, ...] | None = None,
) -> ApplyReport:
    """Render, install, reload once, then touch only the units that need it.

    The render directory is a build output; the manager only reads
    `~/.config/systemd/user`, so each file is exposed there as a symlink. An
    injected `unit_dir` is an isolated render and does not install anything
    unless `user_dir` is given explicitly.

    `only` limits enable/disable/start/restart actions to those declarations
    while still rendering and linking the rest; a single owner switch must not
    start an unrelated service.
    """
    # On macOS, dispatch to launchd
    if _use_launchd():
        from . import launchd
        return launchd.apply(specs, agents_dir=user_dir, run=run, only=only, runner=runner)

    specs = list(specs)
    scope = set(only) if only is not None else None
    action_specs = [spec for spec in specs if scope is None or spec.name in scope]
    command = tuple(systemctl) if systemctl else systemctl_command()
    directory = Path(unit_dir) if unit_dir else paths.units_dir()
    # One render pass: `expected` is what belongs in the build output,
    # `linkable` the subset the manager may see. A disabled unit stays rendered
    # (so its declaration can be inspected and re-enabled) but is not exposed;
    # a stale link to it is removed below, so a retired poller cannot be started
    # by name even before the next reconcile.
    expected: dict[str, str] = {}
    linkable: set[str] = set()
    for spec in specs:
        files = units_for(spec)
        expected.update(files)
        if spec.enabled:
            linkable.update(files)
        dropins = dropin_files(spec)
        expected.update(dropins)
        if spec.enabled and dropins:
            linkable.update(dropins)
    if user_dir is not None:
        install_dir: Path | None = Path(user_dir)
    elif unit_dir is None:
        install_dir = systemd_user_dir()
    else:
        install_dir = None
    directory.mkdir(parents=True, exist_ok=True)

    written: list[str] = []
    unchanged: list[str] = []
    removed: list[str] = []
    linked: list[str] = []
    changed_files: set[str] = set()

    for name, body in expected.items():
        target = (directory / name).resolve()
        if not _inside(target, directory):
            raise UnitError(f"refusing to write {target}: outside {directory}")
        # Drop-ins live in a sub-directory of the render directory.
        if ".service.d/" in name:
            target.parent.mkdir(parents=True, exist_ok=True)
        existing = target.read_text(encoding="utf-8") if target.is_file() else None
        if existing == body:
            unchanged.append(name)
            continue
        temporary = target.with_suffix(target.suffix + ".tmp")
        temporary.write_text(body, encoding="utf-8")
        os.replace(temporary, target)
        written.append(name)
        changed_files.add(name)

    managed = set(expected)
    for candidate in sorted(directory.glob("faraday-*.service")):
        if candidate.name not in managed:
            candidate.unlink()
            removed.append(candidate.name)
    for candidate in sorted(directory.glob("faraday-*.timer")):
        if candidate.name not in managed:
            candidate.unlink()
            removed.append(candidate.name)

    # Clean stale drop-ins in the render directory.
    for candidate in sorted(directory.glob("**/model.conf")):
        if "faraday-" not in str(candidate):
            continue
        parent = candidate.parent
        unit_name = parent.name
        if not unit_name.endswith(".service.d"):
            continue
        # Check if any managed spec still wants this drop-in.
        has_unit = any(
            key.startswith(unit_name + "/") for key in managed
        )
        if not has_unit:
            # No managed unit owns this drop-in directory: stale.
            candidate.unlink()
            removed.append(candidate.name)
            if not any(parent.iterdir()):
                parent.rmdir()
        else:
            # The unit is still managed but this spec has no model: remove it.
            spec_for = next(
                (s for s in specs if f"{s.unit}.service.d" == unit_name), None
            )
            if spec_for and not spec_for.model:
                candidate.unlink()
                removed.append(candidate.name)
                if not any(parent.iterdir()):
                    parent.rmdir()

    # `--dry-run` renders only: exposing files to the manager is a mutation.
    if install_dir is not None and run:
        install_dir.mkdir(parents=True, exist_ok=True)
        for name in sorted(linkable):
            link = install_dir / name
            target = (directory / name).resolve()
            if link.is_symlink() and Path(os.readlink(link)) == target:
                continue
            if link.exists() and not link.is_symlink():
                raise UnitError(
                    f"{link} exists and is not a symlink; refusing to replace a hand-written unit"
                )
            temporary = install_dir / f".{name}.tmp"
            if temporary.is_symlink() or temporary.exists():
                temporary.unlink()
            # Drop-in names like `faraday-x.service.d/model.conf` need their
            # parent directory created before the symlink can land.
            temporary.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(target, temporary)
            # The target path may live in a sub-directory (drop-in names like
            # `faraday-x.service.d/model.conf`).  Create that directory so
            # `os.replace` can land the symlink there.
            link.parent.mkdir(parents=True, exist_ok=True)
            os.replace(temporary, link)
            linked.append(name)

        # Expose drop-ins: create a real folder and symlink model.conf inside it.
        for spec in specs:
            if not spec.model:
                continue
            dropin_name = f"{spec.unit}.service.d/model.conf"
            if dropin_name not in linkable:
                continue
            dir_name = f"{spec.unit}.service.d"
            dropin_dir = install_dir / dir_name
            dropin_link = dropin_dir / "model.conf"
            rendered = (directory / dropin_name).resolve()
            if dropin_link.is_symlink() and Path(os.readlink(dropin_link)) == rendered:
                continue
            if not dropin_dir.exists():
                dropin_dir.mkdir(parents=True, exist_ok=True)
            if dropin_link.is_symlink() or dropin_link.exists():
                dropin_link.unlink()
            temporary = install_dir / f".{dir_name}.tmp"
            if temporary.is_symlink() or temporary.exists():
                temporary.unlink()
            # The temp path lives in a hidden directory (e.g. `.faraday-x.service.d/`)
            # that may not exist yet; create it before the symlink lands.
            temporary.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(rendered, temporary)
            os.replace(temporary, dropin_link)
            linked.append(dropin_name)

        # Clean stale drop-ins in the install directory.
        for candidate in sorted(install_dir.glob("**/model.conf")):
            if "faraday-" not in str(candidate):
                continue
            parent = candidate.parent
            unit_name = parent.name
            if not unit_name.endswith(".service.d"):
                continue
            # Check if any spec still wants this drop-in.
            has_model = any(
                s.model and f"{s.unit}.service.d" == unit_name for s in specs
            )
            if not has_model:
                candidate.unlink()
                removed.append(candidate.name)
                if not any(parent.iterdir()):
                    parent.rmdir()
            else:
                # The unit is still managed but this link points elsewhere.
                rel = candidate.relative_to(install_dir)
                rendered = (directory / rel).resolve()
                if candidate.is_symlink() and Path(os.readlink(candidate)) != rendered:
                    candidate.unlink()
                    removed.append(candidate.name)

        for link in sorted(install_dir.glob("faraday-*")):
            # Only links into this render directory are ours to remove; another
            # tool's unit in the same directory is not.
            if (
                not link.is_symlink()
                or Path(os.readlink(link)).parent != directory.resolve()
            ):
                continue
            if link.name not in linkable:
                link.unlink()
                if link.name not in removed:
                    removed.append(link.name)

    if not (written or removed or linked or reconcile):
        # A no-op apply touches neither the files nor the manager: stopping a
        # unit is the owner's decision, not something apply silently reverses.
        return ApplyReport(
            written=tuple(written), unchanged=tuple(unchanged), removed=tuple(removed)
        )

    reloaded = False
    restarted: list[str] = []
    started: list[str] = []
    enabled: list[str] = []
    disabled: list[str] = []
    failed: list[dict[str, str]] = []
    if run:
        call = runner or _default_runner
        if written or removed or linked:
            reload = call([*command, "daemon-reload"])
            reloaded = reload.returncode == 0
            if not reloaded:
                failed.append(
                    {"unit": "daemon-reload", "reason": (reload.stderr or "").strip()}
                )
        for spec in action_specs:
            unit = managed_unit(spec)
            state = _show(call, command, unit)
            active = state.get("ActiveState") in LIVE_STATES
            file_state = state.get("UnitFileState", "")
            # `enabled: false` is a declaration, not a suggestion: a reconcile
            # disables a unit the declaration retired. It does not stop a unit
            # the owner started by hand; that remains their call.
            if wants_enabled(spec) and file_state not in MANAGER_ENABLED:
                result = call([*command, "enable", unit])
                if result.returncode == 0:
                    enabled.append(unit)
                else:
                    failed.append(
                        {"unit": unit, "reason": (result.stderr or "").strip()}
                    )
            elif not wants_enabled(spec) and file_state in (
                "enabled",
                "enabled-runtime",
            ):
                result = call([*command, "disable", unit])
                if result.returncode == 0:
                    disabled.append(unit)
                else:
                    failed.append(
                        {"unit": unit, "reason": (result.stderr or "").strip()}
                    )
            if wants_enabled(spec) and unit in changed_files and active:
                action = "restart"
            elif wants_enabled(spec) and not active:
                action = "start"
            else:
                action = ""
            if not action:
                continue
            result = call([*command, action, unit])
            if result.returncode == 0:
                (restarted if action == "restart" else started).append(unit)
            else:
                failed.append({"unit": unit, "reason": (result.stderr or "").strip()})
    return ApplyReport(
        written=tuple(written),
        unchanged=tuple(unchanged),
        removed=tuple(removed),
        linked=tuple(linked),
        reloaded=reloaded,
        restarted=tuple(restarted),
        started=tuple(started),
        enabled=tuple(enabled),
        disabled=tuple(disabled),
        failed=tuple(failed),
    )


def drift(
    specs: Iterable[DaemonSpec],
    *,
    unit_dir: str | os.PathLike[str] | None = None,
    user_dir: str | os.PathLike[str] | None = None,
    shipped_dir: str | os.PathLike[str] | None = None,
    check_manager: bool = False,
    check_shipped: bool = False,
    runner: Runner | None = None,
    systemctl: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Compare the declaration with the files and, optionally, the manager.

    File drift is pure and cheap, so it is the default. `check_manager` adds the
    three classes only systemd can answer: an enabled/disabled mismatch, a unit
    that should be running and is not (including `failed`), and an orphaned
    manager entry. An unavailable user manager is reported as a reason, not a
    traceback, and makes the report not-clean because it could not be verified.

    `check_shipped` compares every `faraday-*.service`/`.timer` that ships in
    `deploy/systemd` with the links in the user manager, in two classes. A unit
    the declaration still wants (`enabled: true`) but that has no link is
    `shipped.unlinked`: genuine drift. A unit the declaration marks
    `enabled: false` is `shipped.deferred`: it is not installed by design, so it
    is listed with its reason as an owner action rather than called missing.
    Both are separate from `check_manager` so the cheap dashboard path stays
    cheap.
    """
    # On macOS, dispatch to launchd
    if _use_launchd():
        from . import launchd
        return launchd.drift(specs, agents_dir=user_dir, check_manager=check_manager, runner=runner)

    specs = list(specs)
    directory = Path(unit_dir) if unit_dir else paths.units_dir()
    expected = expected_files(specs)
    present = (
        {
            candidate.name: candidate.read_text(encoding="utf-8")
            for candidate in sorted(directory.glob("faraday-*.service"))
            + sorted(directory.glob("faraday-*.timer"))
            if candidate.is_file()
        }
        if directory.is_dir()
        else {}
    )
    missing = sorted(name for name in expected if name not in present)
    stale_details: list[dict[str, Any]] = []
    for name, body in expected.items():
        installed_body = present.get(name)
        if installed_body is None or installed_body == body:
            continue
        expected_lines = body.splitlines()
        installed_lines = installed_body.splitlines()
        directives: set[str] = set()
        matcher = SequenceMatcher(a=installed_lines, b=expected_lines)
        for operation, installed_start, installed_end, expected_start, expected_end in matcher.get_opcodes():
            if operation == "equal":
                continue
            changed_lines = installed_lines[installed_start:installed_end] + expected_lines[expected_start:expected_end]
            for line in changed_lines:
                if "=" not in line or line.lstrip().startswith("#"):
                    continue
                directive = line.split("=", 1)[0].strip()
                if directive:
                    directives.add(directive)
        stale_details.append(
            {
                "unit": name,
                "directives": sorted(directives),
            }
        )
    stale = sorted(item["unit"] for item in stale_details)
    orphaned = sorted(name for name in present if name not in expected)
    shipped_unlinked: list[str] = []
    shipped: dict[str, Any] = {
        "checked": False,
        "dir": "",
        "available": None,
        "unlinked": [],
        "deferred": [],
    }
    if check_shipped:
        shipped_root = (
            Path(shipped_dir)
            if shipped_dir
            else Path(__file__).resolve().parent.parent / "deploy" / "systemd"
        )
        user = Path(user_dir) if user_dir else systemd_user_dir()
        shipped_units = sorted(
            candidate.name
            for candidate in shipped_root.glob("faraday-*")
            if candidate.is_file() and candidate.suffix in (".service", ".timer")
        )
        installed = (
            {candidate.name for candidate in user.glob("faraday-*")}
            if user.is_dir()
            else set()
        )
        declared = {
            name: spec
            for spec in specs
            for name in (service_unit(spec), f"{spec.unit}.timer")
        }
        # A shipped unit with no link is only drift when the declaration still
        # wants it. `enabled: false` means "not installed at all" (see
        # `wants_enabled`), so those are a deliberate class with their own
        # reason. Calling them "missing" claimed the file was absent while all
        # four sat in deploy/systemd.
        unlinked_all = [name for name in shipped_units if name not in installed]
        deferred = [
            {
                "unit": name,
                "enabled": False,
                "description": declared[name].description,
                "reason": (
                    "declared enabled: false"
                    + (
                        f" ({declared[name].description})"
                        if declared[name].description
                        else ""
                    )
                    + "; enable it and run `faraday units apply` when you want it installed"
                ),
            }
            for name in unlinked_all
            if name in declared and not declared[name].enabled
        ]
        deferred_units = {item["unit"] for item in deferred}
        shipped_unlinked = [
            name for name in unlinked_all if name not in deferred_units
        ]
        shipped = {
            "checked": True,
            "dir": str(shipped_root),
            "available": shipped_root.is_dir(),
            "unlinked": shipped_unlinked,
            "deferred": deferred,
        }
    enabled_mismatch: list[dict[str, str]] = []
    not_running: list[dict[str, Any]] = []
    manager: dict[str, Any] = {
        "checked": False,
        "available": None,
        "detail": "not checked",
    }

    if check_manager:
        call = runner or _default_runner
        command = tuple(systemctl) if systemctl else systemctl_command()
        user = Path(user_dir) if user_dir else systemd_user_dir()
        # A unit in the manager's own directory that this declaration does not
        # own is the same drift as an unowned render file. Only links into our
        # render directory (and plain files) count; another tool's unit is not.
        if user.is_dir():
            for candidate in sorted(user.glob("faraday-*")):
                if candidate.name in expected:
                    continue
                if candidate.is_symlink():
                    if Path(os.readlink(candidate)).parent != directory.resolve():
                        continue
                elif not candidate.is_file():
                    continue
                if candidate.name not in orphaned:
                    orphaned.append(candidate.name)
            orphaned.sort()
        try:
            probe = call([*command, "show-environment"])
            available = probe.returncode == 0
            # The success path's stdout is the manager's whole environment;
            # report a failure reason, never a dump of the owner's variables.
            detail = (
                "" if available else (probe.stderr or probe.stdout or "").strip()[:400]
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            available, detail = False, str(exc)
        manager = {"checked": True, "available": available, "detail": detail}
        if available:
            for spec in specs:
                unit = managed_unit(spec)
                if unit in missing or service_unit(spec) in missing:
                    continue
                state = _show(call, command, unit)
                if not state:
                    # A disabled unit is deliberately not installed, so the
                    # manager may have no record of it. That is clean.
                    if not spec.enabled:
                        continue
                    not_running.append(
                        {
                            "unit": unit,
                            "active": "unknown",
                            "failed": False,
                            "reason": "systemctl show returned nothing (unit not loaded?)",
                        }
                    )
                    continue
                file_state = state.get("UnitFileState", "")
                active_state = state.get("ActiveState", "")
                if wants_enabled(spec) and file_state not in MANAGER_ENABLED:
                    enabled_mismatch.append(
                        {
                            "unit": unit,
                            "file_state": file_state or "unknown",
                            "expected": "enabled",
                        }
                    )
                elif not spec.enabled and file_state in (
                    "enabled",
                    "enabled-runtime",
                    "linked",
                ):
                    enabled_mismatch.append(
                        {
                            "unit": unit,
                            "file_state": file_state,
                            "expected": "not installed",
                        }
                    )
                elif not wants_enabled(spec) and file_state in (
                    "enabled",
                    "enabled-runtime",
                ):
                    enabled_mismatch.append(
                        {"unit": unit, "file_state": file_state, "expected": "disabled"}
                    )
                # A retired or on-demand unit is allowed to be inactive. A unit
                # the declaration wants is not, and `failed` is always named.
                if not spec.enabled or spec.cadence.tier == "on_demand":
                    continue
                if active_state not in LIVE_STATES:
                    not_running.append(
                        {
                            "unit": unit,
                            "active": active_state or "unknown",
                            "failed": active_state == "failed",
                            "reason": "failed"
                            if active_state == "failed"
                            else "not active",
                        }
                    )

    ok = not (
        missing
        or stale
        or orphaned
        or shipped_unlinked
        or enabled_mismatch
        or not_running
    )
    if check_manager and not manager["available"]:
        ok = False
    if check_shipped and not shipped["available"]:
        ok = False
    result: dict[str, Any] = {
        "ok": ok,
        "unit_dir": str(directory),
        "missing": missing,
        "stale": stale,
        "stale_details": stale_details,
        "orphaned": orphaned,
        "shipped_unlinked": shipped_unlinked,
        "shipped": shipped,
        "enabled_mismatch": enabled_mismatch,
        "not_running": not_running,
        "systemd": manager,
    }
    if stale_details:
        detail = "; ".join(
            f"{item['unit']} (changed directives: {', '.join(item['directives']) or 'unit content'})"
            for item in stale_details
        )
        result["detail"] = (
            "Installed unit files differ from the current declaration render: "
            f"{detail}. Run `faraday units apply` to regenerate them."
        )
    if check_manager and not manager["available"]:
        result["reason"] = (
            f"the user manager is unavailable: {manager['detail'] or 'no detail'}"
        )
    elif check_shipped and not shipped["available"]:
        result["reason"] = f"shipped unit directory is missing: {shipped['dir']}"
    return result


# Resolved from this file, not written down: a seed on another checkout must
# render units that point at that checkout.
REPO_ROOT_TEXT = str(Path(__file__).resolve().parent.parent)

DEFAULT_DAEMONS: tuple[dict[str, Any], ...] = (
    {
        "name": "daemon",
        # The service entry point the plan names, not a bare venv invocation.
        "command": ["bin/faraday-daemon"],
        "cwd": REPO_ROOT_TEXT,
        "description": "Faraday daemon (queue tick, goals, budget, leased sprints)",
        "cadence": {"tier": "continuous"},
        "gpu_policy": "cpu_only",
        "approval": "smart",
    },
    {
        "name": "daily-refresh",
        "command": [".venv/bin/python", "-m", "faraday_ops", "refresh"],
        "cwd": REPO_ROOT_TEXT,
        "description": "Daily upkeep: WAL checkpoint, optimize, bounded prune",
        "cadence": {"tier": "daily_light", "at": "02:30"},
        "gpu_policy": "cpu_only",
        "approval": "smart",
    },
)

# A separate declaration because the night shift is a one-shot planning pass
# with its own switch, not part of the always-on daemon. It ships disabled: the
# owner turns it on after choosing to review the morning plan.
DEFAULT_NIGHTSHIFT: dict[str, Any] = {
    "name": "nightshift",
    "command": [
        ".venv/bin/python",
        "-m",
        "faraday_ops",
        "self-build",
        "--no-commit",
        "--items",
        "2",
    ],
    "cwd": REPO_ROOT_TEXT,
    "description": "Faraday night shift (bounded no-commit planning pass)",
    "enabled": False,
    "cadence": {"tier": "daily_light", "at": "02:30"},
    "approval": "smart",
    "gpu_policy": "cpu_only",
    "timeout_s": 1800,
    "restart": "no",
}
# The weekly heavy pass is `faraday weekly` (it has its own 7-day gate), and the
# thermal watchdog ships with `deploy/systemd` and is already running outside
# this declaration. Declaring either here would give it a second owner.


def seed(
    path: str | os.PathLike[str] | None = None,
    *,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Write the default declaration once. Never replaces an existing file."""
    target = Path(path) if path else paths.daemons_file()
    if target.exists() and not overwrite:
        return {
            "ok": True,
            "written": False,
            "reason": f"{target} already exists; pass --force to replace it",
            "path": str(target),
        }
    specs = parse_document({"daemons": list(DEFAULT_DAEMONS)})
    save(specs, target)
    return {
        "ok": True,
        "written": True,
        "path": str(target),
        "daemons": [spec.name for spec in specs],
    }


def upsert(specs: list[DaemonSpec], spec: DaemonSpec) -> list[DaemonSpec]:
    out = [existing for existing in specs if existing.name != spec.name]
    out.append(spec)
    return sorted(out, key=lambda item: item.name)


def ensure(specs: list[DaemonSpec], spec: DaemonSpec) -> list[DaemonSpec]:
    """Add a declaration once; never overwrite an owner's version."""
    if any(existing.name == spec.name for existing in specs):
        return specs
    return upsert(specs, spec)


def set_enabled(
    specs: list[DaemonSpec], name: str, enabled: bool
) -> list[DaemonSpec]:
    """Toggle one declaration without rewriting its command or cadence."""
    target = find(specs, name)
    return upsert(specs, replace(target, enabled=bool(enabled)))


def stop(
    spec: DaemonSpec,
    *,
    runner: Runner | None = None,
    systemctl: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Stop a declared unit and its timer; used by an explicit owner toggle.

    `apply(..., reconcile=True)` removes a disabled unit from the manager but
    deliberately does not stop a unit already running. Turning the night shift
    off is an explicit stop, so this is a separate operation with its own report.
    """
    if _use_launchd():
        from . import launchd
        return launchd.stop(spec, runner=runner)

    call = runner or _default_runner
    command = tuple(systemctl) if systemctl else systemctl_command()
    results: list[dict[str, Any]] = []
    for unit in (f"{spec.unit}.timer", service_unit(spec)):
        try:
            if _show(call, command, unit).get("LoadState") == "not-found":
                # Turning off a shift that was never installed is not a failure,
                # and `systemctl stop` on an unknown unit exits non-zero. An
                # unavailable manager returns no state at all, which is not
                # "not-found": that stop is attempted and its error reported.
                results.append(
                    {"unit": unit, "ok": True, "reason": "not installed; nothing to stop"}
                )
                continue
            result = call([*command, "stop", unit])
        except (OSError, subprocess.SubprocessError) as exc:
            results.append({"unit": unit, "ok": False, "reason": str(exc)})
            continue
        results.append(
            {
                "unit": unit,
                "ok": result.returncode == 0,
                "reason": (result.stderr or "").strip() if result.returncode else "",
            }
        )
    return {"ok": all(item["ok"] for item in results), "units": results}


# --------------------------------------------------------------------------
# manager truth
# --------------------------------------------------------------------------
# `state_view` used to call the daemon "running" only while it held the daemon
# lock. That is true for one process and wrong for every service. These helpers
# ask systemd, which is the thing actually supervising the unit.
_RUNTIME_CACHE: dict[str, tuple[float, tuple[dict[str, Any], ...]]] = {}
_RUNTIME_LOCK = threading.Lock()


def _show_runtime(
    call: Runner, systemctl: tuple[str, ...], unit: str
) -> dict[str, str]:
    props = (
        "ActiveState,SubState,MainPID,ActiveEnterTimestamp,UnitFileState,"
        "NextElapseUSecRealtime,Result"
    )
    try:
        result = call([*systemctl, "show", unit, "-p", props])
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ActiveState": "unknown", "detail": str(exc)}
    if result.returncode != 0:
        return {
            "ActiveState": "unknown",
            "detail": (
                result.stderr or result.stdout or "systemctl show failed"
            ).strip(),
        }
    values: dict[str, str] = {}
    for line in (result.stdout or "").splitlines():
        key, separator, value = line.partition("=")
        if separator:
            values[key.strip()] = value.strip()
    return values


def runtime(
    specs: Iterable[DaemonSpec],
    *,
    runner: Runner | None = None,
    systemctl: tuple[str, ...] | None = None,
    cache_s: float = 2.0,
) -> list[dict[str, Any]]:
    """Real ActiveState/MainPID for every declared unit.

    A timer's own state is not the job's state: both are returned so the page can
    say "timer waiting" without hiding the fact that the last run failed.
    """
    specs = list(specs)
    if _use_launchd():
        from . import launchd
        return launchd.runtime(specs, runner=runner)

    command = tuple(systemctl) if systemctl else systemctl_command()
    key = "\0".join([*command, *(spec.unit for spec in specs)])
    now = time.monotonic()
    if cache_s > 0:
        with _RUNTIME_LOCK:
            cached = _RUNTIME_CACHE.get(key)
            if cached and now - cached[0] <= cache_s:
                return [dict(row) for row in cached[1]]
    call = runner or _default_runner
    rows: list[dict[str, Any]] = []
    for spec in specs:
        managed = managed_unit(spec)
        state = _show_runtime(call, command, managed)
        service = f"{spec.unit}.service"
        service_state = (
            state if managed == service else _show_runtime(call, command, service)
        )
        pid_raw = state.get("MainPID", "0") or "0"
        try:
            pid = int(pid_raw)
        except ValueError:
            pid = 0
        rows.append(
            {
                "name": spec.name,
                "unit": spec.unit,
                "managed_unit": managed,
                "active": state.get("ActiveState") or "unknown",
                "sub": state.get("SubState") or "",
                "pid": pid or None,
                "since": state.get("ActiveEnterTimestamp") or None,
                "file_state": state.get("UnitFileState") or "",
                "installed": state.get("UnitFileState") in MANAGER_ENABLED,
                "next_run": state.get("NextElapseUSecRealtime") or None,
                "service_active": service_state.get("ActiveState") or "unknown",
                "service_result": service_state.get("Result") or "",
                "detail": state.get("detail") or service_state.get("detail") or "",
            }
        )
    with _RUNTIME_LOCK:
        _RUNTIME_CACHE[key] = (now, tuple(dict(row) for row in rows))
    return rows


def sync_site(
    cfg: dict[str, Any],
    *,
    dry_run: bool = True,
    daemons_path: str | os.PathLike[str] | None = None,
    run: bool = True,
    runner: Runner | None = None,
    systemctl: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Make daemons.json and the rendered site unit agree with config.

    The repo's `deploy/systemd/faraday-site.service` used to be authoritative
    through `template_dir`; it pointed at a directory that no longer exists and
    carried the old public hostname. This derives the declaration from
    `operator.site` and the public URL setting instead, and drops the template
    override so the generated unit is the one the manager sees.
    """
    from . import config as config_mod

    specs = load(daemons_path)
    site = config_mod.get(cfg, "operator", "site", default={})
    if not isinstance(site, dict):
        raise UnitError("operator.site must be a mapping")
    cwd_raw = str(site.get("cwd") or "")
    if not cwd_raw:
        raise UnitError("operator.site.cwd is required")
    cwd = Path(cwd_raw).expanduser()
    if not cwd.is_absolute():
        cwd = Path(__file__).resolve().parent.parent / cwd
    if not cwd.is_dir():
        raise UnitError(f"operator.site.cwd is not a directory: {cwd}")
    url = str(site.get("url") or "http://127.0.0.1:8123/")
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or "127.0.0.1"
    if host in ("localhost", "0.0.0.0", "::"):
        host = "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    public_url = str(config_mod.public_site(cfg, "public_url", default="") or "")
    command = site.get("command") or ["/usr/bin/node", "server/server.mjs"]
    if isinstance(command, str):
        command = [command]
    if not isinstance(command, list) or not all(
        isinstance(part, str) for part in command
    ):
        raise UnitError("operator.site.command must be a string or a list of strings")
    command = list(command)
    # `node` in config means PATH, not a file beside server.mjs. Resolve it once
    # so systemd's ExecStart is absolute without turning `node` into `<cwd>/node`.
    if command and not os.path.isabs(command[0]):
        resolved = shutil.which(command[0])
        if resolved:
            command[0] = resolved
    previous = next((existing for existing in specs if existing.name == "site"), None)
    env = {
        "HOST": host,
        "PORT": str(port),
        "PROXIED": "1",
        "COOKIE_SECURE": "1",
    }
    if public_url:
        env["PUBLIC_URL"] = public_url
    # The Node proxy reads these to reach a control service installed with
    # non-default paths. Preserve them across a site regeneration.
    if previous is not None:
        for key in ("FARADAY_CONTROL_SOCKET", "FARADAY_CONTROL_TOKEN"):
            value = previous.env.get(key)
            if value:
                env[key] = value
    organization = str(
        config_mod.get(cfg, "system", "organization", default="Example Shop LLC")
    )
    spec = parse_daemon(
        {
            "name": "site",
            "command": command,
            "cwd": str(cwd),
            "description": f"{config_mod.SITE_DESCRIPTION} ({organization})",
            "enabled": True,
            "cadence": {"tier": "continuous"},
            "approval": "smart",
            "gpu_policy": "cpu_only",
            "timeout_s": 900,
            "restart": "no",
            "env": env,
            "template_dir": "",
        }
    )
    updated = upsert(specs, spec)
    # Compare only the site unit. Rendering every declaration here made a
    # broken unrelated template block the repair of the site itself.
    try:
        before_service = render_service(previous) if previous is not None else ""
    except UnitError:
        # The old declaration may point at the very template directory that is
        # missing. That is a reason to replace it, not to refuse the repair.
        before_service = ""
    after_service = render_service(spec)
    changed = before_service != after_service
    report = None
    if not dry_run:
        save(updated, daemons_path)
        report = apply(
            updated,
            run=run,
            reconcile=True,
            runner=runner,
            systemctl=systemctl,
        )
    result: dict[str, Any] = {
        "ok": True if report is None else not report.failed,
        "dry_run": bool(dry_run),
        "changed": changed,
        "previous": previous.as_dict() if previous else None,
        "declaration": spec.as_dict(),
        "service": after_service,
    }
    if report is not None:
        result["report"] = report.as_dict()
        result["ok"] = not report.failed
    return result


def find(specs: Iterable[DaemonSpec], name: str) -> DaemonSpec:
    for spec in specs:
        if spec.name == name:
            return spec
    raise UnitError(f"no daemon named {name!r}")
