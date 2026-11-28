"""GPU minutes as a measurement, not as a wall clock.

A 40-minute sprint that spends 12 minutes generating is 12 GPU minutes. The
budget therefore samples ``nvidia-smi`` and counts only the samples where the
card was actually working: wall time is what the daemon spends, utilisation is
what the card spends, and the daily ceiling is about the card.

Two rules come straight from `faraday_ops.sensors`:

* A failed query is `measured: False` with a reason. It is never ``0 %``, because
  a budget that reads "cool and idle" at the moment the driver is gone is how an
  autonomous daemon burns a machine it believes is asleep.
* Unmeasured means no GPU work. The caller decides what to do instead; this
  module never turns "I do not know" into "go ahead".
"""
from __future__ import annotations

import contextlib
import dataclasses
import json
import math
import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import config as config_mod

DEFAULT_DAILY_MINUTES = 90.0
DEFAULT_UTIL_PCT = 20.0
DEFAULT_START_BELOW_C = 72.0
DEFAULT_ABORT_C = 78.0
SAMPLE_SECONDS = 15.0
STATE_NAME = "daemon_budget.json"
KEEP_BACKUPS = 5  # `reset_today` keeps this many copies of the state it replaced
MAX_EXTENSION_MINUTES = 24 * 60
# A budget that cannot be read counts as a whole day spent: unknown is not zero,
# and a truncated file must not reopen a cap that was already reached.
UNREADABLE_MINUTES = 24 * 60.0

try:  # POSIX; the hub is Ubuntu
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX dev shells
    fcntl = None  # type: ignore[assignment]
JOB_COSTS_NAME = "job_costs.json"
QUERY = "utilization.gpu,temperature.gpu,memory.used"


def _logical_timezone(cfg: dict[str, Any]) -> ZoneInfo:
    name = str(config_mod.get(cfg, "system", "timezone", default="UTC") or "UTC")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        # An unknown zone must not stop the budget; UTC is a stated fallback.
        return ZoneInfo("UTC")


def local_now(cfg: dict[str, Any], now: datetime | None = None) -> datetime:
    """The owner's clock. A daily budget belongs to a day, not to a UTC tick."""
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(_logical_timezone(cfg))


def local_day(cfg: dict[str, Any], now: datetime | None = None) -> str:
    return local_now(cfg, now).date().isoformat()


# --------------------------------------------------------------------------
# One reading
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class GpuSample:
    """What the card was doing at one instant, or why that is unknown."""

    util_pct: float | None = None
    temp_c: float | None = None
    memory_mb: float | None = None
    measured: bool = False
    detail: str = ""
    # True when nvidia-smi is installed but gave no reading. That is a failing driver, not an
    # absent one: a caller that can start a model must not read it as "no GPU, nothing to gate".
    driver_present: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "util_pct": self.util_pct,
            "temp_c": self.temp_c,
            "memory_mb": self.memory_mb,
            "measured": self.measured,
            "detail": self.detail,
        }


def _number(raw: str) -> float | None:
    text = raw.strip()
    if not text or text.lower() in ("n/a", "[not supported]", "[unknown error]"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def parse_sample(text: str) -> GpuSample:
    """Parse one `nvidia-smi --query-gpu` csv row. Unparseable is unmeasured."""
    line = text.strip().splitlines()[0].strip() if text.strip() else ""
    if not line:
        return GpuSample(detail="nvidia-smi printed nothing")
    parts = [part for part in line.split(",")]
    if len(parts) < 2:
        return GpuSample(detail=f"unexpected nvidia-smi row {line!r}")
    util = _number(parts[0])
    temp = _number(parts[1]) if len(parts) > 1 else None
    memory = _number(parts[2]) if len(parts) > 2 else None
    if util is None and temp is None:
        return GpuSample(detail=f"no usable numbers in {line!r}")
    return GpuSample(util_pct=util, temp_c=temp, memory_mb=memory, measured=True)


def sample_gpu() -> GpuSample:
    """One utilisation/temperature/memory reading. Missing driver is unknown."""
    binary = shutil.which("nvidia-smi")
    if not binary:
        return GpuSample(detail="nvidia-smi not installed on this node")
    try:
        result = subprocess.run(
            [binary, f"--query-gpu={QUERY}", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return GpuSample(detail=f"query failed: {exc}", driver_present=True)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[:200]
        return GpuSample(detail=f"exit {result.returncode}: {detail}", driver_present=True)
    parsed = parse_sample(result.stdout)
    return parsed if parsed.measured else dataclasses.replace(parsed, driver_present=True)


def compute_usage() -> tuple[dict[int, int | None], str]:
    """GPU compute PIDs and their VRAM, so tiny desktop contexts are visible.

    A browser or chat client can hold a few MiB of GPU memory while nobody is
    using the card. Presence needs the size to tell that apart from a real
    render or inference job. A memory value nvidia-smi cannot read is returned
    as ``None`` so the caller can treat it conservatively.
    """
    binary = shutil.which("nvidia-smi")
    if not binary:
        return {}, "nvidia-smi not installed"
    try:
        result = subprocess.run(
            [
                binary,
                "--query-compute-apps=pid,used_memory",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {}, f"query failed: {exc}"
    if result.returncode != 0:
        return {}, f"exit {result.returncode}"
    usage: dict[int, int | None] = {}
    for line in result.stdout.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if not parts or not parts[0].isdigit():
            continue
        try:
            memory: int | None = int(float(parts[1])) if len(parts) > 1 else None
        except ValueError:
            memory = None
        usage[int(parts[0])] = memory
    return usage, ""


def compute_pids() -> tuple[set[int], str]:
    """PIDs holding a compute context, so presence can spot a foreign user."""
    usage, why = compute_usage()
    return set(usage), why


# --------------------------------------------------------------------------
# The day's counter
# --------------------------------------------------------------------------
def empty_state(day: str) -> dict[str, Any]:
    return {
        "day": day,
        "minutes": 0.0,
        "samples": 0,
        "counted": 0,
        "measured": False,
        "last_util_pct": None,
        "last_temp_c": None,
        "updated_at": None,
    }


def counts_as_gpu_minute(util_pct: float | None, *, minimum: float = DEFAULT_UTIL_PCT) -> bool:
    """Utilisation, not wall time. An unmeasured card counts for nothing."""
    return util_pct is not None and util_pct >= minimum


def tick(
    state: dict[str, Any],
    sample: GpuSample,
    *,
    day: str,
    seconds: float = SAMPLE_SECONDS,
    minimum_pct: float = DEFAULT_UTIL_PCT,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Fold one sample into the day's counter. Pure; no I/O."""
    current = dict(state or empty_state(day))
    if current.get("day") != day:
        current = empty_state(day)
    current["samples"] = int(current.get("samples") or 0) + 1
    current["measured"] = bool(sample.measured)
    current["last_util_pct"] = sample.util_pct
    current["last_temp_c"] = sample.temp_c
    current["updated_at"] = (now or datetime.now(UTC)).isoformat()
    if counts_as_gpu_minute(sample.util_pct, minimum=minimum_pct):
        current["minutes"] = round(float(current.get("minutes") or 0.0) + seconds / 60.0, 4)
        current["counted"] = int(current.get("counted") or 0) + 1
    return current


def spent_minutes(state: dict[str, Any], day: str) -> float:
    if not state or state.get("day") != day:
        return 0.0
    return round(float(state.get("minutes") or 0.0), 2)


def state_path(cfg: dict[str, Any], path: str | os.PathLike[str] | None = None) -> Path:
    return Path(path) if path else config_mod.data_dir(cfg) / STATE_NAME


def _unreadable_state(day: str, why: str) -> dict[str, Any]:
    state = empty_state(day)
    state["minutes"] = UNREADABLE_MINUTES
    state["unreadable"] = why
    return state


def load_state(cfg: dict[str, Any], *, path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """The day's counter. Missing is a fresh day; unreadable is a spent one."""
    try:
        parsed = json.loads(state_path(cfg, path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return empty_state(local_day(cfg))
    except (OSError, ValueError) as exc:
        return _unreadable_state(local_day(cfg), f"{type(exc).__name__}: {exc}")
    if not isinstance(parsed, dict):
        return _unreadable_state(local_day(cfg), "budget state is not an object")
    return parsed


def _atomic_json(target: Path, payload: Any) -> None:
    """Write through a private temp file; a fixed name is shared by every writer."""
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(payload, indent=2, sort_keys=True))
        os.replace(temporary, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


@contextlib.contextmanager
def _locked(target: Path) -> Iterator[None]:
    """The daemon, the sprint monitor and the workbench all fold samples in."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.with_name(target.name + ".lock").open("a+", encoding="utf-8") as handle:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def save_state(
    cfg: dict[str, Any],
    state: dict[str, Any],
    *,
    path: str | os.PathLike[str] | None = None,
) -> Path:
    """Atomic: a half-written budget is a budget nobody can trust."""
    target = state_path(cfg, path)
    _atomic_json(target, state)
    return target


class BudgetError(RuntimeError):
    """The budget cannot be changed as asked (its state is unreadable)."""


def base_cap(cfg: dict[str, Any]) -> float:
    """The configured daily allowance, before any extension."""
    return float(config_mod.get(cfg, "daemon", "gpu_minutes_per_day", default=DEFAULT_DAILY_MINUTES))


def extend_step(cfg: dict[str, Any]) -> float:
    """Minutes one "extend" adds (`daemon.gpu_extend_step_minutes`); anything unusable means an hour."""
    try:
        step = float(config_mod.get(cfg, "daemon", "gpu_extend_step_minutes", default=60))
    except (TypeError, ValueError):
        return 60.0
    return step if math.isfinite(step) and step > 0 else 60.0


def extra_minutes(state: dict[str, Any], day: str) -> float:
    """Minutes the owner added to `day` by extending it; an extension never outlives its day."""
    if state.get("day") != day or state.get("unreadable"):
        return 0.0
    try:
        return max(0.0, float(state.get("extra_minutes") or 0.0))
    except (TypeError, ValueError):
        return 0.0


def daily_cap(cfg: dict[str, Any], *, path: str | os.PathLike[str] | None = None) -> float:
    """Today's allowance: the configured minutes plus whatever the owner extended it by."""
    return base_cap(cfg) + extra_minutes(load_state(cfg, path=path), local_day(cfg))


def _summary(cfg: dict[str, Any], state: dict[str, Any], day: str) -> dict[str, Any]:
    cap = base_cap(cfg) + extra_minutes(state, day)
    spent = spent_minutes(state, day)
    return {"day": day, "spent": spent, "cap": cap, "extra": extra_minutes(state, day), "remaining": round(max(0.0, cap - spent), 2)}


def extend(
    cfg: dict[str, Any],
    minutes: float,
    *,
    path: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Add `minutes` to today's allowance (the owner's click). The price is wear on the card, not money."""
    try:
        amount = float(minutes)
    except (TypeError, ValueError):
        raise ValueError(f"minutes must be a number, got {minutes!r}") from None
    if not (0 < amount <= MAX_EXTENSION_MINUTES) or amount != amount:
        raise ValueError(f"minutes must be between 0 and {MAX_EXTENSION_MINUTES}, got {minutes!r}")
    moment = now or datetime.now(UTC)
    day = local_day(cfg, moment)
    with _locked(state_path(cfg, path)):
        state = load_state(cfg, path=path)
        if state.get("unreadable"):
            raise BudgetError("the GPU budget file is unreadable, so it counts as spent; run `faraday gpu reset --yes` first")
        if state.get("day") != day:
            state = empty_state(day)
        state["extra_minutes"] = round(extra_minutes(state, day) + amount, 4)
        history = list(state.get("extensions") or [])[-19:]
        history.append({"at": moment.isoformat(), "minutes": amount})
        state["extensions"] = history
        save_state(cfg, state, path=path)
    return _summary(cfg, state, day)


def reset_today(
    cfg: dict[str, Any],
    *,
    path: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Start today's count again from zero, with no extension; the state it replaced is kept as a backup."""
    moment = now or datetime.now(UTC)
    day = local_day(cfg, moment)
    target = state_path(cfg, path)
    with _locked(target):
        previous = load_state(cfg, path=path) if target.exists() else {}
        backup: Path | None = None
        if target.exists():
            backup = target.with_name(f"{target.name}.bak-{moment.strftime('%Y%m%dT%H%M%S%f')}")
            shutil.copy2(target, backup)
        state = empty_state(day)
        state["resets"] = int(previous.get("resets") or 0) + 1 if isinstance(previous.get("resets"), (int, float)) else 1
        state["reset_at"] = moment.isoformat()
        save_state(cfg, state, path=path)
        for old in sorted(target.parent.glob(f"{target.name}.bak-*"))[:-KEEP_BACKUPS]:
            with contextlib.suppress(OSError):
                old.unlink()
    return {**_summary(cfg, state, day), "backup": str(backup) if backup else None}


# --------------------------------------------------------------------------
# Per-job measured cost
# --------------------------------------------------------------------------
def job_costs_path(cfg: dict[str, Any], path: str | os.PathLike[str] | None = None) -> Path:
    return Path(path) if path else config_mod.data_dir(cfg) / JOB_COSTS_NAME


def job_costs(
    cfg: dict[str, Any], *, path: str | os.PathLike[str] | None = None
) -> dict[str, float]:
    """The last measured GPU minutes per job, or an empty map.

    This is a cache of measurements, not a second source of truth: the journal
    still says what ran. A corrupt or absent file means "no measured cost yet",
    which the queue scores as a divisor of 1 rather than inventing a number.
    """
    try:
        raw = json.loads(job_costs_path(cfg, path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    costs: dict[str, float] = {}
    for key, value in raw.items():
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number) and number >= 0.0:
            costs[str(key)] = round(number, 4)
    return costs


def record_job_cost(
    cfg: dict[str, Any],
    job_id: str,
    minutes: float,
    *,
    path: str | os.PathLike[str] | None = None,
) -> Path | None:
    """Remember one job's measured cost atomically, for the next queue build."""
    if not job_id:
        return None
    target = job_costs_path(cfg, path)
    with _locked(target):
        costs = job_costs(cfg, path=path)
        costs[str(job_id)] = round(max(0.0, float(minutes)), 4)
        _atomic_json(target, costs)
    return target


def record_sample(
    cfg: dict[str, Any],
    *,
    path: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
    seconds: float = SAMPLE_SECONDS,
    sample: GpuSample | None = None,
) -> dict[str, Any]:
    """Take one reading, fold it in, persist, and report the day so far.

    The credit is the interval since the previous reading, not a fixed 15 s: the
    daemon samples once per loop (60 s), and crediting a quarter of that would
    report a quarter of the real spend. A long gap (the daemon was stopped) is
    capped at five minutes, because an idle night is not GPU work either.
    """
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    day = local_day(cfg, moment)
    reading = sample if sample is not None else sample_gpu()
    with _locked(state_path(cfg, path)):
        state = _fold_sample(cfg, path=path, moment=moment, day=day, seconds=seconds, reading=reading)
    cap = base_cap(cfg) + extra_minutes(state, day)
    spent = spent_minutes(state, day)
    return {
        "day": day,
        "sample": reading.as_dict(),
        "minutes": spent,
        "cap": cap,
        "remaining": round(max(0.0, cap - spent), 2),
        "state": state,
    }


def _fold_sample(
    cfg: dict[str, Any],
    *,
    path: str | os.PathLike[str] | None,
    moment: datetime,
    day: str,
    seconds: float,
    reading: GpuSample,
) -> dict[str, Any]:
    """Read, fold one reading in and write; the caller holds the lock."""
    previous = load_state(cfg, path=path)
    if previous.get("unreadable"):
        # Persist the spent day rather than a fresh one: rewriting zero here
        # would reopen the cap on the next read.
        previous = {**previous, "day": day}
    elapsed = float(seconds)
    try:
        last = datetime.fromisoformat(str(previous.get("updated_at") or ""))
    except ValueError:
        last = None
    if last is not None:
        if last.tzinfo is None:
            last = last.replace(tzinfo=UTC)
        gap = (moment - last).total_seconds()
        if 0 < gap <= 300:
            elapsed = gap
    state = tick(
        previous,
        reading,
        day=day,
        seconds=elapsed,
        minimum_pct=float(config_mod.get(cfg, "daemon", "gpu_util_pct", default=DEFAULT_UTIL_PCT)),
        now=moment,
    )
    save_state(cfg, state, path=path)
    return state


def may_spend_gpu(
    cfg: dict[str, Any],
    sample: GpuSample,
    *,
    state: dict[str, Any] | None = None,
    day: str | None = None,
    cap: float | None = None,
) -> tuple[bool, str]:
    """The start gate for autonomous GPU work. Unmeasured fails closed."""
    if not sample.measured:
        return False, f"gpu is unmeasured ({sample.detail or 'no reading'}); not starting"
    start_below = float(
        config_mod.get(cfg, "daemon", "gpu_start_below_c", default=DEFAULT_START_BELOW_C)
    )
    if sample.temp_c is not None and sample.temp_c >= start_below:
        return False, f"gpu at {sample.temp_c:.0f}C is at or above the {start_below:.0f}C start ceiling"
    active_day = day or local_day(cfg)
    loaded = state or load_state(cfg)
    spent = spent_minutes(loaded, active_day)
    if cap is None:
        cap = base_cap(cfg) + extra_minutes(loaded, active_day)
    if spent >= cap:
        return False, f"{spent:.0f} of {cap:.0f} GPU minutes already spent today"
    return True, ""


def digest_hour(cfg: dict[str, Any]) -> int:
    return int(config_mod.get(cfg, "daemon", "telegram", "digest_hour", default=6))


def after_hour(moment: datetime, hour: int) -> bool:
    return moment.timetz().replace(tzinfo=None) >= time(hour=hour % 24)
