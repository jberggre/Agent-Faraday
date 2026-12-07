"""The scheduler: one loop, one lock, one journal, one budget.

The blueprint had three systemd units and a model re-scoring the backlog every
hour. The queue is derived from state, so this is a 60 s heartbeat that rebuilds
it every `worker.interval`, runs the deterministic tick, consumes any owner
commands, and considers one sprint when the goals and the card allow it. No model
is asked what to do; a model is asked inside a sprint that already has a job.

Three things make it safe to leave running:

* `flock` on `daemon.lock` — a second daemon exits with a reason instead of
  double-spending. The declaration disables `faraday-worker.timer`, and doctor
  still fails if both schedulers are active at once.
* `STOP` and `paused_until` are checked every iteration, so the kill switch works
  even while a sprint is between steps.
* Every active loop writes `daemon_state.json` atomically. `loops` and
  `last_loop_at` are liveness, not tick counts; paused iterations do not advance
  either one. The file is a projection for `daemon status` and the digest;
  `autonomy.jsonl` stays the truth.

`daemon status`, `pause`, `resume` and `doctor` live here too, so the operator
surface is the same code as the loop it describes.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import budget as budget_mod
from . import config as config_mod
from . import desktop as desktop_mod
from . import goals as goals_mod
from . import journal as journal_mod
from . import needs_owner as needs_owner_mod
from . import paths as paths_mod
from . import sprint as sprint_mod
from . import telemetry as telemetry_mod
from . import worker as worker_mod
from . import plugin_api

# Resolved lazily so importing this module does not load plugins. Tests may
# monkeypatch `daemon.research_mod` directly.
research_mod = None


def _research():
    if research_mod is not None:
        return research_mod
    return next(iter(plugin_api.active().research_backends.values()), None)

STATE_NAME = "daemon_state.json"
LOCK_NAME = "daemon.lock"
COMMANDS_NAME = "commands.jsonl"
COMMANDS_LOG = "commands.log.jsonl"
SKIP_NAME = "skip.request"
STOP_NAME = "STOP"
FOCUS_DOMAINS = ("security", "cad", "harness", "revenue", "family")
# Written by a command, owned by the owner: the loop merges these from disk so its
# in-memory copy cannot overwrite a `/pause` that landed mid-iteration.
OWNER_FIELDS = ("paused_until", "last_pause_reason", "focus")

try:  # POSIX; the hub is Ubuntu and the suite skips the lock without it
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX dev shells
    fcntl = None  # type: ignore[assignment]


# --------------------------------------------------------------------------
# Paths and state
# --------------------------------------------------------------------------
def state_path(cfg: dict[str, Any], path: str | os.PathLike[str] | None = None) -> Path:
    return Path(path) if path else config_mod.data_dir(cfg) / STATE_NAME


def lock_path(cfg: dict[str, Any], path: str | os.PathLike[str] | None = None) -> Path:
    return Path(path) if path else config_mod.data_dir(cfg) / LOCK_NAME


def commands_path(cfg: dict[str, Any], path: str | os.PathLike[str] | None = None) -> Path:
    return Path(path) if path else config_mod.data_dir(cfg) / COMMANDS_NAME


def stop_file(cfg: dict[str, Any]) -> Path:
    return config_mod.data_dir(cfg) / STOP_NAME


def skip_file(cfg: dict[str, Any]) -> Path:
    return config_mod.data_dir(cfg) / SKIP_NAME


def new_state(now: datetime | None = None) -> dict[str, Any]:
    return {
        "scheduler": "daemon",
        "started_at": (now or datetime.now(UTC)).isoformat(),
        "loops": 0,
        "ticks": 0,
        "missed_ticks": 0,
        "last_loop_at": None,
        "last_tick_at": None,
        "next_tick_at": None,
        "paused_until": None,
        "last_pause_reason": "",
        "last_sprint_at": None,
        "last_error": None,
        "focus": "",
    }


def load_state(cfg: dict[str, Any], *, path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    try:
        parsed = json.loads(state_path(cfg, path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return new_state()
    return parsed if isinstance(parsed, dict) else new_state()


def save_state(
    cfg: dict[str, Any], state: dict[str, Any], *, path: str | os.PathLike[str] | None = None
) -> Path:
    """Atomic write through a private temp file; a fixed name is shared by writers."""
    target = state_path(cfg, path)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(state, indent=2, sort_keys=True))
        os.replace(temporary, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise
    return target


@contextlib.contextmanager
def state_lock(
    cfg: dict[str, Any], path: str | os.PathLike[str] | None = None
) -> Iterator[None]:
    """Serialise read-modify-write of the state file across processes.

    `pause`, `resume` and `focus` (from the console or a command) and the loop's
    own saves take it, so a pause that lands mid-tick cannot be overwritten by
    the loop's stale copy.
    """
    target = state_path(cfg, path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lock = target.with_name(target.name + ".lock")
    with lock.open("a+", encoding="utf-8") as handle:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def update_owner_state(
    cfg: dict[str, Any],
    changes: dict[str, Any],
    *,
    path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Write owner fields under the state lock, leaving the rest as on disk."""
    with state_lock(cfg, path):
        state = load_state(cfg, path=path)
        state.update(changes)
        save_state(cfg, state, path=path)
    return state


def save_loop_state(
    cfg: dict[str, Any], state: dict[str, Any], *, path: str | os.PathLike[str] | None = None
) -> Path:
    """The loop's save: owner fields come from disk, under the lock, at write time."""
    with state_lock(cfg, path):
        disk = load_state(cfg, path=path)
        for key in OWNER_FIELDS:
            state[key] = disk.get(key)
        return save_state(cfg, state, path=path)


# --------------------------------------------------------------------------
# The singleton
# --------------------------------------------------------------------------
class Singleton:
    """One daemon per data directory. The second one exits with a reason."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self._handle: Any = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+", encoding="utf-8")
        if fcntl is not None:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                handle.close()
                return False
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
        self._handle = handle
        return True

    def release(self) -> None:
        if self._handle is None:
            return
        if fcntl is not None:
            try:
                fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        try:
            self._handle.close()
        finally:
            self._handle = None


def lock_holder(
    cfg: dict[str, Any], *, path: str | os.PathLike[str] | None = None
) -> dict[str, Any]:
    """Who holds the lock, if anyone. A stale PID is not a held lock."""
    target = lock_path(cfg, path)
    try:
        pid = int(target.read_text(encoding="utf-8").strip() or 0)
    except (OSError, ValueError):
        return {"held": False, "pid": None, "alive": False}
    alive = _pid_alive(pid)
    if fcntl is None:
        return {"held": bool(pid), "pid": pid, "alive": alive}
    try:
        with target.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        held = False
    except OSError:
        held = True
    return {"held": held, "pid": pid, "alive": alive}


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


# --------------------------------------------------------------------------
# Pause, stop, skip
# --------------------------------------------------------------------------
_DURATION_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([a-z]*)$", re.IGNORECASE)
_DURATION_FACTORS = {
    "": 60.0,  # a bare number is minutes
    "s": 1.0,
    "sec": 1.0,
    "secs": 1.0,
    "m": 60.0,
    "min": 60.0,
    "mins": 60.0,
    "h": 3600.0,
    "hr": 3600.0,
    "hrs": 3600.0,
    "d": 86400.0,
    "day": 86400.0,
    "days": 86400.0,
}


def parse_duration(text: str) -> float:
    """`15min`, `2h`, `30m`, `45` (minutes), `90s`. Returns seconds.

    `worker.interval: 15min` used to raise here, and `_interval_seconds` then
    swallowed the error and fell back to 900 s. That made `5min` and `15min`
    indistinguishable; the suffix is parsed now, not guessed from its last letter.
    """
    raw = str(text or "").strip().lower()
    if not raw:
        raise ValueError("a duration is required, e.g. /pause 2h")
    match = _DURATION_RE.match(raw)
    if not match:
        raise ValueError(f"cannot read {text!r} as a duration")
    number = float(match.group(1))
    unit = match.group(2)
    if number <= 0:
        raise ValueError("a duration must be positive")
    factor = _DURATION_FACTORS.get(unit)
    if factor is None:
        raise ValueError(f"unknown unit {unit!r}; use s, min, h or d")
    return number * factor


def pause(cfg: dict[str, Any], duration: str, *, now: datetime | None = None) -> dict[str, Any]:
    moment = now or datetime.now(UTC)
    try:
        seconds = parse_duration(duration)
    except ValueError as exc:
        return {"ok": False, "reason": str(exc)}
    until = moment + timedelta(seconds=seconds)
    update_owner_state(
        cfg, {"paused_until": until.isoformat(), "last_pause_reason": f"paused for {duration}"}
    )
    _journal(cfg, {"at": moment.isoformat(), "event": "paused", "until": until.isoformat()})
    return {"ok": True, "until": until.isoformat(), "seconds": seconds}


def resume(cfg: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    moment = now or datetime.now(UTC)
    update_owner_state(cfg, {"paused_until": None})
    _journal(cfg, {"at": moment.isoformat(), "event": "resumed"})
    return {"ok": True, "resumed_at": moment.isoformat()}


def paused_until(cfg: dict[str, Any], state: dict[str, Any] | None = None) -> datetime | None:
    current = state if state is not None else load_state(cfg)
    return telemetry_mod.parse_stamp(current.get("paused_until"))


def _sync_owner_fields(
    cfg: dict[str, Any], state: dict[str, Any], path: str | os.PathLike[str] | None = None
) -> None:
    """Take pause, focus and their reason from disk; the owner's writes win."""
    disk = load_state(cfg, path=path)
    for key in OWNER_FIELDS:
        state[key] = disk.get(key)


def is_paused(cfg: dict[str, Any], state: dict[str, Any] | None = None, *, now: datetime | None = None) -> bool:
    until = paused_until(cfg, state)
    return until is not None and until > (now or datetime.now(UTC))


def request_skip(cfg: dict[str, Any]) -> dict[str, Any]:
    target = skip_file(cfg)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(datetime.now(UTC).isoformat(), encoding="utf-8")
    return {"ok": True, "path": str(target)}


def _journal(cfg: dict[str, Any], record: dict[str, Any]) -> None:
    """The shared writer stamps `action`; no line may name nothing."""
    journal_mod.append(cfg, record)


# --------------------------------------------------------------------------
# Commands from Telegram
# --------------------------------------------------------------------------
def _send(text: str, notifier: Any = None) -> dict[str, Any]:
    sender = notifier
    if sender is None:
        from .notify import NotifyError, TelegramNotifier

        try:
            sender = TelegramNotifier.from_env()
        except NotifyError as exc:
            return {"ok": False, "sent": False, "reason": str(exc)}
    try:
        sender.send(text)
    except Exception as exc:  # noqa: BLE001 - a reply that fails is not a crash
        return {"ok": False, "sent": False, "reason": str(exc)}
    return {"ok": True, "sent": bool(getattr(sender, "delivers", True)), "reason": ""}


def _digest_of(item: dict[str, Any]) -> str:
    import hashlib

    material = f"{item.get('id')}|{item.get('title')}|{item.get('detail')}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:12]


def deliver_pending_decisions(
    cfg: dict[str, Any],
    *,
    notifier: Any = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Push an open decision to the owner's channel; delivery is what marks it.

    Autonomy writes a `needs_owner` item and moves on, so without this the item
    waits for a person to run `faraday needs-owner --notify`. The queue marks an
    item only after a delivering channel accepted it, so a missing token costs a
    retry on the next tick, not the decision.
    """
    from . import needs_owner as needs_owner_mod

    try:
        result = needs_owner_mod.notify_pending(cfg, notifier=notifier)
    except Exception as exc:  # noqa: BLE001 - a bad channel must not kill the loop
        return {"ok": False, "sent": 0, "reason": f"{type(exc).__name__}: {exc}"}
    at = (now or datetime.now(UTC)).isoformat()
    if result.get("sent"):
        _journal(cfg, {"at": at, "event": "owner_notified", "sent": result["sent"]})
    elif result.get("pending"):
        # A decision nobody can deliver is a decision nobody sees: say so where
        # an operator looks, not only in a return value the loop discards.
        _journal(
            cfg,
            {
                "at": at,
                "event": "owner_notify_failed",
                "pending": result["pending"],
                "reason": str(result.get("reason") or ""),
            },
        )
    return result


def handle_command(
    cfg: dict[str, Any],
    record: dict[str, Any],
    *,
    now: datetime | None = None,
    notifier: Any = None,
) -> dict[str, Any]:
    """Apply one accepted command. `/approve` never merges."""
    moment = now or datetime.now(UTC)
    command = str(record.get("command") or "").strip().lower()
    argument = str(record.get("argument") or "").strip()
    result: dict[str, Any] = {"command": command, "ok": True, "reply": ""}

    if command == "pause":
        applied = pause(cfg, argument or "1h", now=moment)
        result.update(applied)
        result["reply"] = (
            f"Paused until {applied['until']}." if applied.get("ok") else f"Not paused: {applied.get('reason')}"
        )
    elif command == "resume":
        applied = resume(cfg, now=moment)
        result.update(applied)
        result["reply"] = "Resumed."
    elif command == "skip":
        applied = request_skip(cfg)
        result.update(applied)
        result["reply"] = "Asked the current sprint to stop at its next step."
    elif command == "focus":
        domain = argument.lower()
        if domain not in FOCUS_DOMAINS:
            result.update({"ok": False, "reply": f"focus wants one of {', '.join(FOCUS_DOMAINS)}"})
        else:
            update_owner_state(cfg, {"focus": domain})
            _journal(cfg, {"at": moment.isoformat(), "event": "focus", "domain": domain})
            result["reply"] = f"Focus noted: {domain}. It shifts the queue, not the guardrails."
    elif command == "status":
        result["reply"] = telemetry_mod.build(cfg, now=moment, kind="digest")["text"]
    elif command == "desktop":
        result.update(_desktop_command(cfg, argument, record, moment))
    elif command in ("look", "click", "type", "key"):
        result.update(_desktop_action(cfg, command, argument, moment))
    elif command == "research":
        research = _research()
        if research is None:
            result["reply"] = "Research is not available in this build."
        elif not argument:
            result.update({"ok": False, "reply": "Research what? /research Sparky bobblehead"})
        else:
            brief = research.dossier(cfg, argument)
            result.update({"ok": bool(brief.get("ok")), "brief": brief.get("brief")})
            result["reply"] = research.summary(brief)
    elif command == "approve":
        items = needs_owner_mod.open_items(cfg)
        target = next((item for item in items if str(item.get("id")) == argument), None)
        if target is None:
            result.update({"ok": False, "reply": f"No open item {argument!r}."})
        else:
            digest = _digest_of(target)
            needs_owner_mod.resolve(cfg, argument)
            _journal(
                cfg,
                {
                    "at": moment.isoformat(),
                    "event": "approved",
                    "item": argument,
                    "digest": digest,
                    "user_id": record.get("user_id"),
                },
            )
            result["reply"] = (
                f"Approved {argument} ({digest}).\n{target.get('title')}\n"
                "Nothing was merged or sent: that stays a git action on the machine."
            )
    elif command == "task":
        if not argument:
            result.update({"ok": False, "reply": "Usage: /task <goal>."})
        else:
            from .jobs.message_tasks import start_task_from_message

            task = start_task_from_message(
                cfg,
                argument,
                channel="telegram",
                sender_id=str(record.get("user_id") or ""),
                now=moment,
            )
            result["task_id"] = task["id"]
            result["reply"] = f"Started task {task['id']}: {argument}"
    elif command == "steer":
        if not argument:
            result.update({"ok": False, "reply": "Usage: /steer <instruction>."})
        else:
            from .jobs.message_tasks import steer_task_from_message

            try:
                steered = steer_task_from_message(
                    cfg,
                    argument,
                    channel="telegram",
                    sender_id=str(record.get("user_id") or ""),
                    now=moment,
                )
                result["task_id"] = steered["id"]
                result["reply"] = f"Steered task {steered['id']}."
            except (KeyError, PermissionError) as exc:
                result.update({"ok": False, "reply": str(exc)})
    else:
        result.update({"ok": False, "reply": f"Unknown command /{command}."})

    if result.get("reply"):
        result["delivery"] = _send(result["reply"], notifier)
    result["at"] = moment.isoformat()
    result["user_id"] = record.get("user_id")
    result["update_id"] = record.get("update_id")
    return result


def _desktop_command(
    cfg: dict[str, Any], argument: str, record: dict[str, Any], moment: datetime
) -> dict[str, Any]:
    """`/desktop 10m because ...` grants; `/desktop off` revokes. Nothing else."""
    actor = f"telegram:{record.get('user_id')}"
    text = str(argument or "").strip()
    if text.lower() in ("off", "revoke", "stop"):
        outcome = desktop_mod.revoke(cfg, actor=actor, now=moment)
        reply = (
            f"Desktop grant revoked ({', '.join(outcome['revoked'])})."
            if outcome["revoked"]
            else "There was no live desktop grant."
        )
        return {**outcome, "reply": reply}
    head, _, reason = text.partition(" ")
    if not head:
        return {"ok": False, "reply": "Say how long and why: /desktop 10m fix the invoice."}
    try:
        seconds = parse_duration(head)
    except ValueError:
        return {
            "ok": False,
            "reply": "Say how long and why: /desktop 10m fix the invoice (or /desktop off).",
        }
    outcome = desktop_mod.grant(cfg, seconds / 60.0, reason, actor=actor, now=moment)
    if not outcome["ok"]:
        return {**outcome, "reply": f"Not granted: {outcome['reason']}"}
    grant = outcome["grant"]
    capped = " (capped from what you asked)" if outcome.get("capped") else ""
    return {
        **outcome,
        "reply": (
            f"Desktop granted for {grant['minutes']:.0f} min{capped}, until {grant['expires_at']}.\n"
            f"Reason: {grant['reason']}\n"
            "/look, /click X Y, /type text, /key ctrl+l. /desktop off revokes it now."
        ),
    }


def _desktop_action(
    cfg: dict[str, Any], command: str, argument: str, moment: datetime
) -> dict[str, Any]:
    if command == "look":
        shot = desktop_mod.screenshot(cfg, now=moment)
        if not shot.get("ok"):
            return {**shot, "reply": f"Not looking: {shot.get('reason')}"}
        focus = desktop_mod.focused_window(cfg) or {}
        listed = desktop_mod.windows(cfg)
        titles = [item["title"] for item in (listed.get("windows") or []) if item.get("title")]
        reply = (
            f"Screen {shot.get('size')} saved to {shot.get('path')} ({shot.get('sha256')}).\n"
            f"Focused: {focus.get('title') or 'unknown'} "
            f"[{focus.get('class') or ''}] at {focus.get('x')},{focus.get('y')}.\n"
            f"Windows: {', '.join(titles[:5]) or 'none listed'}.\n"
            "The image stays on the machine; nothing was uploaded."
        )
        return {**shot, "reply": reply}
    if command == "click":
        parts = str(argument or "").split()
        if len(parts) < 2:
            return {"ok": False, "reply": "Click wants X Y: /click 400 300."}
        try:
            x, y = int(float(parts[0])), int(float(parts[1]))
        except ValueError:
            return {"ok": False, "reply": "Click wants numbers: /click 400 300."}
        outcome = desktop_mod.click(cfg, x, y, now=moment)
        return {
            **outcome,
            "reply": f"Clicked {x},{y}." if outcome["ok"] else f"Not clicked: {outcome['reason']}",
        }
    if command == "type":
        if not argument:
            return {"ok": False, "reply": "Type wants text: /type hello."}
        outcome = desktop_mod.type_text(cfg, argument, now=moment)
        return {
            **outcome,
            "reply": (
                f"Typed {outcome.get('typed', 0)} character(s)."
                if outcome["ok"]
                else f"Not typed: {outcome['reason']}"
            ),
        }
    outcome = desktop_mod.key(cfg, argument, now=moment)
    return {
        **outcome,
        "reply": (
            f"Pressed {argument}." if outcome["ok"] else f"Not pressed: {outcome['reason']}"
        ),
    }


PROCESSING_SUFFIX = ".processing"
STALE_SPOOL_S = 300
SEEN_NAME = "commands_seen.json"
SEEN_KEEP = 500


def _claim_spool(target: Path, processing: Path) -> None:
    """Rename the spool aside while holding the lock appenders take on it."""
    with target.open("a", encoding="utf-8") as handle:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            os.replace(target, processing)
        finally:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def spool_trust_problem(target: Path) -> str:
    """Why the command spool cannot be trusted as an owner channel, or "".

    Anything that can write the spool can issue `/desktop` and `/type`, and
    `user_id` is only a field in it. The directory must belong to this uid and
    be writable by nobody else; the spool file must belong to this uid.
    """
    if not hasattr(os, "getuid"):  # pragma: no cover - non-POSIX dev shells
        return ""
    uid = os.getuid()
    directory = target.parent
    try:
        info = directory.stat()
    except OSError as exc:
        return f"cannot stat {directory}: {exc}"
    if info.st_uid != uid:
        return (
            f"{directory} is owned by uid {info.st_uid}, not this daemon's uid {uid}; "
            "commands are not read from it"
        )
    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        return (
            f"{directory} is group- or world-writable (mode {stat.S_IMODE(info.st_mode):o}); "
            f"commands are not read until `chmod go-w {directory}`"
        )
    for candidate in (target, target.with_name(target.name + PROCESSING_SUFFIX)):
        try:
            owner = candidate.stat().st_uid
        except FileNotFoundError:
            continue
        except OSError as exc:
            return f"cannot stat {candidate}: {exc}"
        if owner != uid:
            return f"{candidate} is owned by uid {owner}, not this daemon's uid {uid}"
    return ""


def consume_commands(
    cfg: dict[str, Any],
    state: dict[str, Any] | None = None,
    *,
    now: datetime | None = None,
    path: str | os.PathLike[str] | None = None,
    notifier: Any = None,
) -> dict[str, Any]:
    """Drain the spool the Telegram poller writes. Missing file is normal.

    The spool is renamed to `.processing` under the appenders' lock before it
    is read, so a command appended while handlers run lands in a fresh spool
    instead of being unlinked unread. A `.processing` left by a crash is
    drained first.
    """
    target = commands_path(cfg, path)
    processing = target.with_name(target.name + PROCESSING_SUFFIX)
    if not target.is_file() and not processing.is_file():
        return {"ok": True, "processed": 0, "results": []}
    distrust = spool_trust_problem(target)
    if distrust:
        return {"ok": False, "processed": 0, "results": [], "reason": distrust, "untrusted": True}
    try:
        leftover = processing.is_file()
        if leftover and time.time() - processing.stat().st_mtime > STALE_SPOOL_S:
            # A spool a crash left behind is old news: running it now could repeat
            # /approve or /click long after the owner sent them.
            processing.unlink()
            return {"ok": True, "processed": 0, "results": [], "dropped_stale": True}
        if not leftover:
            _claim_spool(target, processing)
        raw = processing.read_text(encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "processed": 0, "results": [], "reason": str(exc)}

    seen_path = config_mod.data_dir(cfg) / SEEN_NAME
    try:
        loaded = json.loads(seen_path.read_text(encoding="utf-8"))
        seen: list[str] = [str(item) for item in loaded] if isinstance(loaded, list) else []
    except (OSError, ValueError):
        seen = []
    results: list[dict[str, Any]] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            results.append({"ok": False, "reason": "unparseable command line"})
            continue
        if isinstance(record, dict):
            update_id = record.get("update_id")
            if update_id is not None and str(update_id) in seen:
                results.append(
                    {"ok": False, "reason": "update already processed", "update_id": update_id}
                )
                continue
            if update_id is not None:
                seen.append(str(update_id))
            try:
                results.append(handle_command(cfg, record, now=now, notifier=notifier))
            except Exception as exc:  # noqa: BLE001 - one bad command must not wedge the spool
                results.append(
                    {
                        "command": str(record.get("command") or ""),
                        "ok": False,
                        "reply": "",
                        "reason": f"handler failed: {type(exc).__name__}: {exc}",
                        "at": (now or datetime.now(UTC)).isoformat(),
                        "user_id": record.get("user_id"),
                        "update_id": record.get("update_id"),
                    }
                )

    with contextlib.suppress(OSError):
        seen_path.write_text(json.dumps(seen[-SEEN_KEEP:]), encoding="utf-8")
    log = config_mod.data_dir(cfg) / COMMANDS_LOG
    log_error = ""
    try:
        with log.open("a", encoding="utf-8") as handle:
            for result in results:
                handle.write(json.dumps(result, sort_keys=True, default=str) + "\n")
    except OSError as exc:
        # The commands have already run. Keeping the spool because its log
        # could not be written would replay /approve and /click on every tick,
        # repeating side effects; the spool still goes and the failure is
        # reported instead.
        log_error = f"cannot append {log}: {exc}"
    try:
        processing.unlink()
    except OSError as exc:
        # This one cannot be papered over: a spool that stays put is a command
        # that will run again on the next tick.
        return {
            "ok": False,
            "processed": len(results),
            "results": results,
            "reason": f"cannot remove {processing}: {exc}",
        }
    if log_error:
        return {
            "ok": False,
            "processed": len(results),
            "results": results,
            "reason": log_error,
        }
    return {"ok": True, "processed": len(results), "results": results}


# --------------------------------------------------------------------------
# The loop
# --------------------------------------------------------------------------
def run_loop(
    cfg: dict[str, Any],
    *,
    iterations: int | None = None,
    interval_s: float | None = None,
    queue_every_s: float | None = None,
    sleep: Callable[[float], None] = time.sleep,
    now_fn: Callable[[], datetime] | None = None,
    tick: Callable[..., dict[str, Any]] | None = None,
    sprint: Callable[..., dict[str, Any]] | None = None,
    record_sample: Callable[..., dict[str, Any]] | None = None,
    state_override: str | os.PathLike[str] | None = None,
    lock_override: str | os.PathLike[str] | None = None,
    max_runtime_s: float | None = None,
) -> dict[str, Any]:
    """Run the scheduler. `iterations` exists so the loop can be tested."""
    clock = now_fn or (lambda: datetime.now(UTC))
    interval = float(
        interval_s if interval_s is not None else config_mod.get(cfg, "daemon", "loop_interval_s", default=60)
    )
    queue_every = float(queue_every_s or _interval_seconds(cfg))
    run_tick = tick or worker_mod.run_tick
    # `systemd-run --wait` supervises the sprint; the heartbeat must not. Waiting
    # inside the loop would freeze pause, STOP and liveness for the wall clock.
    run_sprint = sprint or (
        lambda cfg, state, *, now=None: sprint_mod.maybe_run(
            cfg, state, now=now, blocking=False
        )
    )
    take_sample = record_sample or budget_mod.record_sample
    lock = Singleton(lock_path(cfg, lock_override))
    if not lock.acquire():
        return {
            "ok": False,
            "reason": "another daemon already holds the lock",
            "holder": lock_holder(cfg),
        }

    state = load_state(cfg, path=state_override)
    state["scheduler"] = "daemon"
    state["started_at"] = state.get("started_at") or clock().isoformat()
    summary: dict[str, Any] = {
        "ok": True,
        "loops": 0,
        "ticks": 0,
        "sprints": 0,
        "notified": 0,
        "reason": "",
    }
    started = time.monotonic()
    try:
        while True:
            moment = clock()
            _sync_owner_fields(cfg, state, state_override)

            if stop_file(cfg).exists():
                summary["reason"] = "STOP file present"
                state["last_error"] = None
                break

            # Commands are read every iteration, paused or not: `/desktop off`
            # and `/pause` must not wait for the next queue tick, and `/resume`
            # must reach a paused daemon.
            commands = _consume_in_loop(cfg, state, moment)
            _sync_owner_fields(cfg, state, state_override)

            until = paused_until(cfg, state)
            if until is not None and until <= moment:
                # Persist the clear now: otherwise the next sync reads the expired
                # stamp back off disk and journals it again every loop. Under the
                # lock, and only if nobody has paused again since it was read.
                expired = state.get("paused_until")
                with state_lock(cfg, state_override):
                    disk = load_state(cfg, path=state_override)
                    if disk.get("paused_until") == expired:
                        disk["paused_until"] = None
                        save_state(cfg, disk, path=state_override)
                _sync_owner_fields(cfg, state, state_override)
                _journal(cfg, {"at": moment.isoformat(), "event": "pause_elapsed"})

            if is_paused(cfg, state, now=moment):
                # A paused daemon is alive, but it is not looping. Keep the
                # liveness projection frozen so status cannot mistake sleep for
                # progress; only the pause state itself moves.
                summary["loops"] += 1
            else:
                # Liveness is written every active iteration, not just on a
                # queue tick. `daemon status` must be able to distinguish a
                # healthy 60 s loop from a stalled one during the 15-minute gap
                # between ticks.
                state["loops"] = int(state.get("loops") or 0) + 1
                state["last_loop_at"] = moment.isoformat()
                save_loop_state(cfg, state, path=state_override)
                # GPU time is sampled every active loop: `record_sample` credits
                # the gap since the last sample, capped, so sampling only on the
                # 15-minute tick under-counted work outside a sprint ~60x.
                try:
                    take_sample(cfg, now=moment)
                except (OSError, ValueError) as exc:  # budget I/O must not stop work
                    state["last_error"] = f"budget: {exc}"
                next_tick = telemetry_mod.parse_stamp(state.get("next_tick_at"))
                if next_tick is None or moment >= next_tick:
                    if next_tick is not None and (moment - next_tick).total_seconds() > queue_every:
                        state["missed_ticks"] = int(state.get("missed_ticks") or 0) + 1
                    try:
                        run_tick(cfg)
                        state["ticks"] = int(state.get("ticks") or 0) + 1
                        summary["ticks"] += 1
                    except Exception as exc:  # noqa: BLE001 - a bad tick is a journal line
                        state["last_error"] = f"tick: {type(exc).__name__}: {exc}"
                        _journal(
                            cfg,
                            {"at": moment.isoformat(), "event": "tick_error", "error": state["last_error"]},
                        )
                    state["last_tick_at"] = moment.isoformat()
                    state["next_tick_at"] = (moment + timedelta(seconds=queue_every)).isoformat()

                    planned: dict[str, Any] = {}
                    try:
                        planned = run_sprint(cfg, state, now=moment)
                    except Exception as exc:  # noqa: BLE001 - a bad sprint is a journal line
                        state["last_error"] = f"sprint: {type(exc).__name__}: {exc}"
                        _journal(
                            cfg,
                            {
                                "at": moment.isoformat(),
                                "event": "sprint_error",
                                "error": state["last_error"],
                            },
                        )
                    if planned.get("ran"):
                        summary["sprints"] += 1
                        state["last_sprint_at"] = moment.isoformat()
                    notified = deliver_pending_decisions(cfg, now=moment)
                    if notified.get("sent"):
                        summary["notified"] += int(notified["sent"])
                    try:
                        from .jobs.runner import tick_scheduled_jobs

                        tick_scheduled_jobs(cfg, now=moment)
                    except Exception as exc:  # noqa: BLE001 - job tick must not crash daemon loop
                        state["last_job_error"] = f"{type(exc).__name__}: {exc}"
                    try:
                        from .account_watcher import watch_accounts_tick

                        watch_accounts_tick(cfg, now=moment)
                    except Exception as exc:  # noqa: BLE001 - account watcher must not crash daemon loop
                        state["last_watch_error"] = f"{type(exc).__name__}: {exc}"
                    try:
                        from .morning_brief import deliver_morning_brief_if_due

                        deliver_morning_brief_if_due(cfg, now=moment)
                    except Exception as exc:  # noqa: BLE001 - morning brief must not crash daemon loop
                        state["last_brief_error"] = f"{type(exc).__name__}: {exc}"
                    state["last_commands"] = {"processed": commands.get("processed", 0)}

                    save_loop_state(cfg, state, path=state_override)
                summary["loops"] += 1

            if iterations is not None and summary["loops"] >= iterations:
                summary["reason"] = summary["reason"] or "iteration limit reached"
                break
            if max_runtime_s is not None and (time.monotonic() - started) >= max_runtime_s:
                summary["reason"] = summary["reason"] or "runtime limit reached"
                break
            sleep(max(1.0, interval))
    except KeyboardInterrupt:
        summary["reason"] = "interrupted"
    finally:
        save_loop_state(cfg, state, path=state_override)
        lock.release()
    summary["state"] = state
    return summary


def _consume_in_loop(cfg: dict[str, Any], state: dict[str, Any], moment: datetime) -> dict[str, Any]:
    """One drain of the spool; a failure is a journal line, never a crash."""
    try:
        commands = consume_commands(cfg, state, now=moment)
    except Exception as exc:  # noqa: BLE001 - a bad command is not a crash
        commands = {"ok": False, "processed": 0, "reason": str(exc)}
        state["last_error"] = f"commands: {type(exc).__name__}: {exc}"
        _journal(
            cfg,
            {"at": moment.isoformat(), "event": "command_error", "error": state["last_error"]},
        )
        return commands
    if commands.get("untrusted"):
        # Journal the refusal once per distinct reason, not every 60 s.
        reason = str(commands.get("reason") or "")
        if state.get("commands_refused") != reason:
            state["commands_refused"] = reason
            state["last_error"] = f"commands: {reason}"
            _journal(
                cfg, {"at": moment.isoformat(), "event": "commands_refused", "reason": reason}
            )
    elif state.get("commands_refused"):
        state["commands_refused"] = ""
    if commands.get("processed"):
        state["last_commands"] = {"processed": commands.get("processed", 0)}
    return commands


def _interval_seconds(cfg: dict[str, Any]) -> float:
    raw = str(config_mod.get(cfg, "worker", "interval", default="15min"))
    try:
        return max(60.0, parse_duration(raw))
    except ValueError:
        return 900.0


# --------------------------------------------------------------------------
# Operator surface
# --------------------------------------------------------------------------
def _systemctl_state(unit: str) -> dict[str, Any]:
    binary = shutil.which("systemctl")
    if not binary:
        return {"available": False, "active": None, "detail": "systemctl not installed"}
    try:
        result = subprocess.run(
            [binary, "--user", "is-active", unit],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"available": False, "active": None, "detail": str(exc)}
    return {
        "available": True,
        "active": (result.stdout or "").strip(),
        "detail": "",
    }


def status(cfg: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    moment = now or datetime.now(UTC)
    state = load_state(cfg)
    budget_state = budget_mod.load_state(cfg)
    day = budget_mod.local_day(cfg, moment)
    goals_file = goals_mod.load(cfg)
    run = telemetry_mod.load_run(cfg)
    until = paused_until(cfg, state)
    return {
        "ok": True,
        "at": moment.isoformat(),
        "scheduler": {
            "daemon": _systemctl_state("faraday-daemon.service"),
            "worker_timer": _systemctl_state("faraday-worker.timer"),
            "lock": lock_holder(cfg),
        },
        "loop": {
            "loops": state.get("loops"),
            "ticks": state.get("ticks"),
            "missed_ticks": state.get("missed_ticks"),
            "last_loop_at": state.get("last_loop_at"),
            "last_tick_at": state.get("last_tick_at"),
            "last_error": state.get("last_error"),
        },
        "paused": {"active": until is not None and until > moment, "until": until.isoformat() if until else None},
        "stop_file": str(stop_file(cfg)),
        "stopped": stop_file(cfg).exists(),
        "focus": state.get("focus") or "",
        "sprints_enabled": bool(config_mod.get(cfg, "daemon", "sprints_enabled", default=False)),
        "planning_enabled": sprint_mod.planning_enabled(cfg),
        "planning_cooldown_s": sprint_mod.planning_cooldown_s(cfg),
        "desktop": {
            "enabled": desktop_mod.enabled(cfg),
            "grant": (desktop_mod.active_grant(cfg, now=moment) or {}).get("id"),
        },
        "budget": {
            "day": day,
            "minutes": budget_mod.spent_minutes(budget_state, day),
            "cap": budget_mod.daily_cap(cfg),
            "measured": bool(budget_state.get("measured")),
            "last_temp_c": budget_state.get("last_temp_c"),
        },
        "goals": {
            "path": str(goals_file.path),
            "mode": goals_file.mode,
            "scorable": len(goals_file.scorable),
            "warnings": len(goals_file.warnings),
        },
        "run": {
            "status": run.get("status"),
            "sprint_id": run.get("sprint_id"),
            "task_title": run.get("task_title"),
            "heartbeat_at": run.get("heartbeat_at"),
            "live": telemetry_mod.run_is_live(run, now=moment),
        },
    }


def _check(name: str, ok: bool, detail: str, *, required: bool = True) -> dict[str, Any]:
    return {"check": name, "ok": ok, "detail": detail, "required": required}


def doctor(cfg: dict[str, Any]) -> dict[str, Any]:
    """What is missing before this daemon can be trusted to run unattended."""
    checks: list[dict[str, Any]] = []
    data = config_mod.data_dir(cfg)
    checks.append(
        _check("data dir", data.is_dir() and os.access(data, os.W_OK), f"{data} (needs to exist and be writable)")
    )
    distrust = spool_trust_problem(commands_path(cfg)) if data.is_dir() else ""
    checks.append(
        _check(
            "command spool trust",
            not distrust,
            distrust or f"{data} belongs to this uid and nobody else can write it",
        )
    )
    # Two roots, one owner each: the harness keeps sessions, units, the lease and
    # the socket under ~/.faraday; the scheduler keeps the queue, journal, budget
    # and database under the operator data directory (repo data/ by default, or
    # FARADAY_DATA_DIR). Stated here so a reader never has to infer it.
    harness = paths_mod.home()
    checks.append(
        _check(
            "harness home",
            harness.is_dir() and os.access(harness, os.W_OK),
            f"{harness} (sessions, units, lease, socket); operator data is {data}",
            required=False,
        )
    )

    lock = Singleton(lock_path(cfg))
    free = lock.acquire()
    if free:
        lock.release()
    holder = lock_holder(cfg)
    lock_ok = free or bool(holder.get("held") and holder.get("alive"))
    checks.append(
        _check(
            "lock",
            lock_ok,
            "free"
            if free
            else (
                f"held by live pid {holder.get('pid')} (the daemon is already running)"
                if lock_ok
                else f"held by pid {holder.get('pid')} (alive={holder.get('alive')})"
            ),
        )
    )

    goals_file = goals_mod.load(cfg)
    checks.append(
        _check(
            "goals file",
            not goals_file.missing,
            (
                f"{goals_file.path}: {goals_file.mode}, {len(goals_file.goals)} goal(s), "
                f"{len(goals_file.warnings)} warning(s)"
                if not goals_file.missing
                else f"missing {goals_file.path} — hygiene-only mode until it exists "
                "(`goals --scaffold` writes the example)"
            ),
        )
    )

    sample = budget_mod.sample_gpu()
    allowed, why = budget_mod.may_spend_gpu(cfg, sample)
    checks.append(
        _check(
            "gpu",
            sample.measured,
            (
                f"{sample.util_pct:.0f}% util, {sample.temp_c:.0f}C, "
                f"{budget_mod.spent_minutes(budget_mod.load_state(cfg), budget_mod.local_day(cfg)):.0f}"
                f"/{budget_mod.daily_cap(cfg):.0f} min today; {'may start' if allowed else why}"
                if sample.measured
                else sample.detail or "unmeasured"
            ),
            required=False,
        )
    )

    for binary, label in (
        ("nvidia-smi", "nvidia-smi"),
        ("systemd-run", "systemd-run"),
        ("gh", "gh"),
        ("semgrep", "semgrep"),
    ):
        path = shutil.which(binary)
        checks.append(
            _check(
                label,
                bool(path),
                path or "not installed",
                required=binary in ("systemd-run",),
            )
        )

    host = str(config_mod.get(cfg, "models", "local_ollama_host", default="http://127.0.0.1:11434"))
    reachable, detail = _port_open(host)
    checks.append(_check("ollama", reachable, detail, required=False))

    idle, idle_why = sprint_mod.idle_ms()
    checks.append(
        _check(
            "desk presence",
            idle is not None,
            f"idle {idle / 1000:.0f}s" if idle is not None else f"unmeasured ({idle_why}); sprints will not start",
            required=False,
        )
    )
    caps = desktop_mod.capabilities(cfg)
    checks.append(
        _check(
            "desktop control",
            caps["available"],
            (
                f"x11 input available, capture={'scrot' if caps['scrot'] else 'xlib'}, locked={caps['locked']}"
                if caps["available"]
                else "; ".join(caps["notes"]) or "unavailable"
            ),
            required=False,
        )
    )

    units = config_mod.REPO_ROOT / "deploy" / "systemd"
    checks.append(
        _check(
            "daemon unit",
            (units / "faraday-daemon.service").is_file(),
            str(units / "faraday-daemon.service"),
        )
    )
    daemon_state = _systemctl_state("faraday-daemon.service")
    timer_state = _systemctl_state("faraday-worker.timer")
    if daemon_state["active"] == "active" and timer_state["active"] == "active":
        checks.append(
            _check(
                "scheduler",
                False,
                "both faraday-daemon.service and faraday-worker.timer are active; "
                "the daemon lock only prevents a second daemon, so disable one scheduler",
            )
        )
    else:
        checks.append(
            _check(
                "scheduler",
                True,
                f"daemon={daemon_state['active'] or 'unknown'}, timer={timer_state['active'] or 'unknown'}",
                required=False,
            )
        )

    required = [check for check in checks if check["required"]]
    return {
        "ok": all(check["ok"] for check in required),
        "paths": {"harness_home": str(harness), "operator_data": str(data)},
        "checks": checks,
    }


def _port_open(host: str) -> tuple[bool, str]:
    from urllib.parse import urlparse

    parsed = urlparse(host)
    target = (parsed.hostname or "127.0.0.1", parsed.port or 11434)
    try:
        with socket.create_connection(target, timeout=1.0):
            return True, f"{target[0]}:{target[1]} reachable"
    except OSError as exc:
        return False, f"{target[0]}:{target[1]} not reachable: {exc}"
