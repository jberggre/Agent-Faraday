"""Supervised desktop driving: a lease, a step budget, and a human veto.

Driving is the most dangerous thing this repo can do, so it is built as a
*session* rather than a function:

* `begin` needs a live desktop grant the owner created. No grant, no drive.
* It takes the GPU lease too, because the vision fallback loads a model, and one
  owner of the card is the rule everywhere else.
* Every step re-checks the STOP file and the Super+Esc grab. Either one ends the
  session and drains the remaining steps.
* A pointer that is not where the driver left it means a person moved it. That is
  also an abort: the failsafe has to work when a key grab does not.

`begin` never grants itself a desktop grant and never elevates. A missing lease or
grant is a refusal with the exact command that would create one.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import desktop as desktop_mod
from . import journal as journal_mod
from . import paths
from . import session as session_mod
from . import sprint as sprint_mod
from .overlay import Overlay

MARKER_NAME = "drive.json"
STOP_NAME = "DRIVE_STOP"
DEFAULT_MINUTES = 5.0
DEFAULT_STEPS = 12
POINTER_THRESHOLD_PX = 120


def marker_path(path: str | os.PathLike[str] | None = None) -> Path:
    return Path(path) if path else paths.state_file(MARKER_NAME)


def stop_path(path: str | os.PathLike[str] | None = None) -> Path:
    return Path(path) if path else paths.state_file(STOP_NAME)


def read_marker(path: str | os.PathLike[str] | None = None) -> dict[str, Any] | None:
    try:
        payload = json.loads(marker_path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temporary, path)


def human_moved(before: tuple[int, int] | None, after: tuple[int, int] | None, *,
                threshold: int = POINTER_THRESHOLD_PX) -> bool:
    """Did the pointer move further than the driver's own action explains?"""
    if before is None or after is None:
        return False
    return abs(after[0] - before[0]) + abs(after[1] - before[1]) > threshold


def _journal(cfg: dict[str, Any], record: dict[str, Any]) -> None:
    journal_mod.append(cfg, record)


@dataclass
class Drive:
    cfg: dict[str, Any]
    goal: str
    steps: int = DEFAULT_STEPS
    index: int = 0
    overlay: Overlay | None = None
    pointer_note: tuple[int, int] | None = None
    aborted: str = ""
    history: list[dict[str, Any]] = field(default_factory=list)

    @property
    def marker(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "index": self.index,
            "steps": self.steps,
            "aborted": self.aborted,
            # `poll` needs this: without a recorded position there is nothing
            # for a later reading to be compared against.
            "pointer": list(self.pointer_note) if self.pointer_note else None,
        }

    def check(self, *, pointer: tuple[int, int] | None = None) -> str | None:
        if self.aborted:
            return self.aborted
        if stop_path().exists():
            self.aborted = "STOP file"
            return self.aborted
        if pointer is not None and human_moved(self.pointer_note, pointer):
            self.aborted = "the pointer moved outside the drive"
            return self.aborted
        if self.overlay is not None and self.overlay.hotkey_pressed():
            self.aborted = "Super+Esc"
            return self.aborted
        if self.index >= self.steps:
            self.aborted = f"step budget spent ({self.steps})"
            return self.aborted
        return None

    def step(self, action: str, *, pointer: tuple[int, int] | None = None) -> dict[str, Any]:
        reason = self.check(pointer=pointer)
        if reason:
            return {"ok": False, "aborted": reason, "index": self.index}
        self.index += 1
        if self.overlay is not None:
            self.overlay.note_progress(self.index, self.steps)
        record = {
            "at": datetime.now(UTC).isoformat(),
            "kind": "drive-step",
            "goal": self.goal,
            "index": self.index,
            "steps": self.steps,
            "action": action[:400],
        }
        self.history.append(record)
        _journal(self.cfg, record)
        self.pointer_note = pointer
        _atomic(marker_path(), self.marker)
        return {"ok": True, "index": self.index, "total": self.steps, "action": action}

    def end(self, reason: str = "finished") -> dict[str, Any]:
        overlay_closed = False
        if self.overlay is not None:
            self.overlay.close()
            overlay_closed = True
            self.overlay = None
        released = False
        try:
            released = sprint_mod.release(sprint_mod.lease_path(self.cfg), "drive")
        except Exception:  # noqa: BLE001 - a missing lease is already free
            released = False
        try:
            marker_path().unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
        _journal(
            self.cfg,
            {
                "at": datetime.now(UTC).isoformat(),
                "kind": "drive-end",
                "goal": self.goal,
                "reason": reason,
                "steps": self.index,
                "overlay_closed": overlay_closed,
                "lease_released": released,
            },
        )
        return {
            "ok": True,
            "reason": reason,
            "steps": self.index,
            "lease_released": released,
            "overlay_closed": overlay_closed,
        }


def _grant_command(minutes: float, reason: str) -> str:
    return (
        "python -m faraday_ops desktop grant "
        f"--minutes {minutes:g} --reason {json.dumps(reason)}"
    )


def begin(
    cfg: dict[str, Any],
    *,
    goal: str,
    actor: str = "cli",
    minutes: float | None = None,
    steps: int | None = None,
    display_factory: Any = None,
) -> dict[str, Any]:
    """Open a drive. Refuses without a grant, a clean STOP file and a lease."""
    if not desktop_mod.enabled(cfg):
        return {"ok": False, "reason": "desktop.enabled is false in config"}
    grant = desktop_mod.active_grant(cfg)
    if grant is None:
        return {
            "ok": False,
            "reason": "desktop driving needs a grant the owner creates",
            "command": _grant_command(minutes or DEFAULT_MINUTES, goal),
        }
    if stop_path().exists():
        return {
            "ok": False,
            "reason": f"a drive stop marker is present at {stop_path()}; clear it deliberately",
        }
    if read_marker() is not None:
        return {"ok": False, "reason": "another drive is already open"}
    length = min(
        float(minutes or DEFAULT_MINUTES),
        float(desktop_mod.max_minutes(cfg)),
    )
    lease = sprint_mod.acquire(
        sprint_mod.lease_path(cfg),
        "drive",
        ttl_s=max(60.0, length * 60.0),
        interactive=True,
    )
    if not lease.get("ok"):
        return {"ok": False, "reason": lease.get("reason") or "the GPU lease is held"}
    overlay = Overlay(display_factory=display_factory)
    opened = overlay.open()
    drive = Drive(
        cfg=cfg,
        goal=goal,
        steps=max(1, int(steps or DEFAULT_STEPS)),
        overlay=overlay if opened.get("ok") else None,
    )
    created = datetime.now(UTC)
    _atomic(
        marker_path(),
        {
            "goal": goal,
            "actor": actor,
            "grant": grant.get("id") or grant.get("reason") or "owner grant",
            "started_at": created.isoformat(),
            "expires": (created + timedelta(minutes=length)).isoformat(),
            "steps": drive.steps,
            "index": 0,
        },
    )
    _journal(
        cfg,
        {
            "at": created.isoformat(),
            "kind": "drive-begin",
            "actor": actor,
            "goal": goal[:400],
            "minutes": length,
            "steps": drive.steps,
            "overlay": opened,
        },
    )
    return {
        "ok": True,
        "goal": goal,
        "minutes": length,
        "steps": drive.steps,
        "grant": grant.get("id") or "",
        "overlay": opened,
        "hotkey": opened.get("hotkey", False),
    }


def stop(reason: str = "owner stop", *, path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Write the marker that ends a drive at its next step."""
    target = stop_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"{datetime.now(UTC).isoformat()} {reason}\n", encoding="utf-8")
    return {"ok": True, "path": str(target), "reason": reason}


def clear_stop(path: str | os.PathLike[str] | None = None) -> bool:
    try:
        stop_path(path).unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def status(cfg: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    moment = now or datetime.now(UTC)
    marker = read_marker()
    grant = desktop_mod.active_grant(cfg, now=moment)
    return {
        "ok": True,
        "armed": marker is not None,
        "goal": (marker or {}).get("goal"),
        "expires": (marker or {}).get("expires"),
        "steps": (marker or {}).get("steps"),
        "index": (marker or {}).get("index"),
        "stopped": stop_path().exists(),
        "grant": (grant or {}).get("id") if grant else None,
        "marker": str(marker_path()),
    }


def poll(cfg: dict[str, Any], *, pointer: tuple[int, int] | None = None) -> dict[str, Any]:
    """The abort check a caller runs between actions."""
    marker = read_marker()
    if marker is None:
        return {"ok": True, "armed": False, "reason": ""}
    if stop_path().exists():
        return {"ok": False, "armed": True, "reason": "STOP file"}
    raw = marker.get("pointer")
    before = tuple(raw) if isinstance(raw, (list, tuple)) and len(raw) == 2 else None
    if human_moved(before, pointer):
        return {"ok": False, "armed": True, "reason": "the pointer moved"}
    return {"ok": True, "armed": True, "reason": ""}


def action(cfg: dict[str, Any], verb: str, *, reason: str = "", minutes: float | None = None) -> dict[str, Any]:
    if verb == "status":
        return status(cfg)
    if verb == "stop":
        return stop(reason or "owner stop")
    if verb == "clear":
        return {"ok": True, "cleared": clear_stop()}
    raise session_mod.SessionError(f"unknown drive action {verb!r}")
