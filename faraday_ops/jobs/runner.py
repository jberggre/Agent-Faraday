"""Scheduled day/side job runner with GPU budget gate, shadow mode, and owner-only done."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


from .. import config as config_mod


def _data_dir(cfg: dict[str, Any]) -> Path:
    """Resolve the data directory from cfg."""
    paths = (cfg.get("paths") or {})
    raw = paths.get("data_dir") or cfg.get("data_dir")
    if raw:
        return Path(raw)
    return config_mod.data_dir(cfg)


def _parse_last_run(last_run_at: str | None) -> datetime | None:
    """Parse an ISO-format last_run_at string, returning None on failure."""
    if not last_run_at:
        return None
    try:
        dt = datetime.fromisoformat(last_run_at)
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    except (ValueError, TypeError):
        return None


def schedule_problem(schedule: str) -> str | None:
    """Return None when *schedule* is a form the scheduler can read, else a message naming it.

    A missing or empty schedule counts as ``on_demand``.
    """
    sched = str(schedule or "").strip().lower()
    if not sched:
        sched = "on_demand"
    if sched in ("on_demand", "hourly", "weekly", "daily"):
        return None
    if sched.startswith("daily "):
        time_str = sched[6:].strip()
        try:
            datetime.strptime(time_str, "%H:%M")
        except ValueError:
            return _schedule_problem_message(schedule)
        return None
    if sched.startswith("every "):
        part = sched[6:].strip()
        if part.endswith("h") or part.endswith("m"):
            try:
                n = int(part[:-1])
            except ValueError:
                return _schedule_problem_message(schedule)
            if n >= 1:
                return None
        return _schedule_problem_message(schedule)
    return _schedule_problem_message(schedule)


def _schedule_problem_message(schedule: str) -> str:
    return (
        f"cannot read schedule {schedule!r}: use hourly, daily, daily HH:MM "
        "(24-hour, local time), weekly, every Nh, every Nm or on_demand"
    )


def _now() -> datetime:
    """Local time with its offset."""
    return datetime.now().astimezone()


def is_job_due(
    job: dict[str, Any],
    *,
    now: datetime | None = None,
    last_run_at: str | None = None,
) -> bool:
    """Return True if *job* should be run at *now* given its schedule and *last_run_at*.

    Rules:
    - Disabled jobs are never due.
    - ``on_demand`` is manual-only → always False.
    - ``hourly`` / ``every <N>h`` / ``every <N>m``: due if last run was long enough ago.
    - ``daily`` / ``daily HH:MM``: due when current time >= target AND not already run today.
    - ``weekly``: due if last run was >= 7 days ago.
    """
    if not job.get("enabled", True):
        return False

    problem = schedule_problem(str(job.get("schedule") or ""))
    if problem is not None:
        return False

    sched = str(job.get("schedule") or "on_demand").strip().lower()

    if sched == "on_demand":
        return False

    now = now or _now()
    last_dt = _parse_last_run(last_run_at)

    # --- interval schedules ---
    if sched in ("hourly",):
        if last_dt is None:
            return True
        return (now - last_dt) >= timedelta(hours=1)

    if sched.startswith("every "):
        part = sched[6:].strip().lower()
        try:
            if part.endswith("h"):
                n = int(part[:-1])
                return last_dt is None or (now - last_dt) >= timedelta(hours=n)
            if part.endswith("m"):
                n = int(part[:-1])
                return last_dt is None or (now - last_dt) >= timedelta(minutes=n)
        except ValueError:
            pass
        # Unrecognised "every …" → treat as due only if never run.
        return last_dt is None

    # --- daily schedules ---
    if sched.startswith("daily"):
        target_time = datetime.strptime("07:00", "%H:%M").time()
        if len(sched) > 5:
            time_str = sched[6:].strip()
            try:
                target_time = datetime.strptime(time_str, "%H:%M").time()
            except ValueError:
                pass

        today_target = now.replace(hour=target_time.hour, minute=target_time.minute, second=0, microsecond=0)
        if now < today_target:
            return False

        if last_dt is None:
            return True
        return last_dt.astimezone(now.tzinfo).date() < now.date()

    # --- weekly ---
    if sched == "weekly":
        if last_dt is None:
            return True
        return (now - last_dt) >= timedelta(days=7)

    # Unknown schedule → not due.
    return False


def list_job_runs(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Read <data_dir>/job_runs.json and return the runs list."""
    data_dir = _data_dir(cfg)
    runs_path = data_dir / "job_runs.json"
    if not runs_path.exists():
        return []
    try:
        text = runs_path.read_text(encoding="utf-8")
        data = json.loads(text)
        if isinstance(data, list):
            return data
        return []
    except (json.JSONDecodeError, OSError):
        return []


def _save_job_runs(cfg: dict[str, Any], runs: list[dict[str, Any]]) -> None:
    """Atomically write *runs* to <data_dir>/job_runs.json."""
    data_dir = _data_dir(cfg)
    data_dir.mkdir(parents=True, exist_ok=True)
    runs_path = data_dir / "job_runs.json"
    fd, tmp_path = tempfile.mkstemp(dir=data_dir, suffix=".tmp")
    try:
        with os.fdopen(fd, 'wb') as fh:
            fh.write(json.dumps(runs, indent=2).encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, str(runs_path))
    except Exception:
        # Clean up temp file on any error
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


class JobsFileCorrupt(ValueError):
    """Raised when jobs.json exists but cannot be parsed as valid JSON."""

    def __init__(self, path: Path, reason: str) -> None:
        self.path = path
        self.reason = reason
        super().__init__(f"Corrupt jobs file {path}: {reason}")


def _load_jobs_doc(cfg: dict[str, Any], *, strict: bool = False) -> dict[str, list[dict[str, Any]]]:
    """Load <data_dir>/jobs.json as a {day_jobs, side_jobs} dict.

    Treats a legacy file that is a bare JSON array as ``{"day_jobs": arr}``.
    Returns an empty dict when the file does not exist or is invalid.

    When *strict* is True, a file that exists but cannot be parsed, or parses
    to something other than a list or dict, raises JobsFileCorrupt.  A missing
    file still returns {}.
    """
    data_dir = _data_dir(cfg)
    jobs_path = data_dir / "jobs.json"
    if not jobs_path.exists():
        return {}
    try:
        text = jobs_path.read_text(encoding="utf-8")
        raw = json.loads(text)
        if isinstance(raw, list):
            return {"day_jobs": raw, "side_jobs": []}
        if isinstance(raw, dict):
            return raw
        if strict:
            raise JobsFileCorrupt(jobs_path, "parsed value is not a list or dict")
        return {}
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        if strict:
            raise JobsFileCorrupt(jobs_path, str(exc)) from exc
        return {}
    except OSError as exc:
        if strict:
            raise JobsFileCorrupt(jobs_path, str(exc)) from exc
        return {}


def _save_jobs_doc(cfg: dict[str, Any], doc: dict[str, list[dict[str, Any]]]) -> None:
    """Atomically write *doc* to <data_dir>/jobs.json.

    Expects ``doc`` to have ``day_jobs`` and ``side_jobs`` keys (lists).
    """
    data_dir = _data_dir(cfg)
    data_dir.mkdir(parents=True, exist_ok=True)
    jobs_path = data_dir / "jobs.json"
    fd, tmp_path = tempfile.mkstemp(dir=data_dir, suffix=".tmp")
    try:
        with os.fdopen(fd, 'wb') as fh:
            fh.write(json.dumps(doc, indent=2).encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, str(jobs_path))
    except Exception:
        # Clean up temp file on any error
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


def run_job(
    job: dict[str, Any],
    cfg: dict[str, Any],
    *,
    executor=None,
    gpu_gate=None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run one job, respecting GPU gate and shadow mode. Returns the run record."""
    now = now or datetime.now(UTC)
    run_id = f"jr-{now.strftime('%Y%m%d%H%M%S')}-{os.urandom(4).hex()[:6]}"

    shadow = str(job.get("gate_mode") or "shadow").strip().lower() == "shadow"
    seat = str(job.get("seat") or "builder").strip()

    started_at = now.isoformat()

    # Default executor: records a dry/shadow summary without acting outward.
    if executor is None:
        def _default_executor(job, *, shadow, seat):
            return {"ok": True, "summary": f"Shadow run (seat={seat})"}

    executor_fn = executor or _default_executor

    # GPU gate check.
    if bool(job.get("count_gpu", True)):
        if gpu_gate is not None:
            ok, reason = gpu_gate(cfg)
        else:
            from faraday_ops.budget import may_spend_gpu, sample_gpu

            try:
                sample = sample_gpu()
                ok, reason = may_spend_gpu(cfg, sample)
            except Exception as exc:  # noqa: BLE001
                ok, reason = False, f"gpu gate error: {exc}"

        if not ok:
            finished_at = datetime.now(UTC).isoformat()
            record = {
                "run_id": run_id,
                "job_id": job.get("id", ""),
                "title": str(job.get("title") or ""),
                "kind": str(job.get("kind") or ""),
                "seat": seat,
                "gate_mode": str(job.get("gate_mode") or "shadow"),
                "shadow": shadow,
                "count_gpu": bool(job.get("count_gpu", True)),
                "status": "blocked",
                "detail": reason,
                "started_at": started_at,
                "finished_at": finished_at,
            }
            runs = list_job_runs(cfg)
            runs.append(record)
            _save_job_runs(cfg, runs)
            return record

    # Execute.
    result = executor_fn(job, shadow=shadow, seat=seat)
    ok = bool(result.get("ok", True)) if isinstance(result, dict) else True
    summary = result.get("summary", "") if isinstance(result, dict) else ""

    finished_at = datetime.now(UTC).isoformat()
    record = {
        "run_id": run_id,
        "job_id": job.get("id", ""),
        "title": str(job.get("title") or ""),
        "kind": str(job.get("kind") or ""),
        "seat": seat,
        "gate_mode": str(job.get("gate_mode") or "shadow"),
        "shadow": shadow,
        "count_gpu": bool(job.get("count_gpu", True)),
        "status": "awaiting_owner_done" if ok else "failed",
        "summary": summary,
        "started_at": started_at,
        "finished_at": finished_at,
    }

    runs = list_job_runs(cfg)
    runs.append(record)
    _save_job_runs(cfg, runs)

    # Fire a proactive ping when the job finishes successfully.
    if ok:
        with contextlib.suppress(Exception):
            from faraday_ops.proactive_pings import send_proactive_ping
            send_proactive_ping(
                "finished",
                title=str(job.get("title") or ""),
                detail=summary,
                cfg=cfg,
                now=now,
            )

    return record


def mark_job_run_done(
    cfg: dict[str, Any],
    run_id: str,
    *,
    by: str = "owner",
) -> dict[str, Any]:
    """Mark a job run as done. Only the owner can do this."""
    if str(by).strip().lower() != "owner":
        raise PermissionError("Only the owner can mark a job run done.")

    runs = list_job_runs(cfg)
    for record in runs:
        if isinstance(record, dict) and record.get("run_id") == run_id:
            record["status"] = "done"
            record["completed_by"] = "owner"
            record["completed_at"] = datetime.now(UTC).isoformat()
            _save_job_runs(cfg, runs)
            return record
    raise KeyError(f"Run {run_id} not found")


def run_plugin_jobs(cfg: dict[str, Any], *, now: datetime | None = None) -> list[dict[str, Any]]:
    """Run plugin-registered jobs that are due. Returns run records."""
    now = now or datetime.now(UTC)
    from .. import plugin_api
    registry = plugin_api.active()
    if not registry.jobs:
        return []
    data_dir = _data_dir(cfg)
    data_dir.mkdir(parents=True, exist_ok=True)
    runs_path = data_dir / "plugin_job_runs.json"
    # Load last-run timestamps
    last_runs: dict[str, str] = {}
    if runs_path.exists():
        try:
            last_runs = json.loads(runs_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            last_runs = {}
    results: list[dict[str, Any]] = []
    changed = False
    for entry in sorted(registry.jobs.values(), key=lambda x: x.name):
        last_run_at = last_runs.get(entry.name)
        last_dt = _parse_last_run(last_run_at)
        due = last_dt is None or (now - last_dt).total_seconds() >= entry.interval_s
        if not due:
            continue
        try:
            entry.fn()
        except Exception as exc:  # noqa: BLE001
            import logging
            logging.getLogger(__name__).debug("plugin job %s failed: %s", entry.name, exc)
        last_runs[entry.name] = now.isoformat()
        changed = True
        results.append({"job_name": entry.name, "plugin": entry.plugin, "ran_at": now.isoformat()})
    if changed:
        fd, tmp_path = tempfile.mkstemp(dir=data_dir, suffix=".tmp")
        try:
            with os.fdopen(fd, 'wb') as fh:
                fh.write(json.dumps(last_runs, indent=2).encode("utf-8"))
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, str(runs_path))
        except Exception:
            try:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass
            raise
    return results


def tick_scheduled_jobs(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    executor=None,
    gpu_gate=None,
) -> list[dict[str, Any]]:
    """Tick all scheduled jobs and run those that are due. Returns list of run records."""
    now = now or _now()

    try:
        doc = _load_jobs_doc(cfg, strict=True)
    except JobsFileCorrupt:
        doc = {}
    if not doc:
        doc = {}

    day_jobs: list[dict[str, Any]] = doc.get("day_jobs", []) or []
    side_jobs: list[dict[str, Any]] = doc.get("side_jobs", []) or []
    all_jobs = list(day_jobs) + list(side_jobs)

    results: list[dict[str, Any]] = []
    changed = False

    for job in all_jobs:
        if not isinstance(job, dict):
            continue
        problem = schedule_problem(str(job.get("schedule") or ""))
        if problem is not None:
            logging.getLogger(__name__).warning(
                "job %s skipped: %s", job.get("id", "?"), problem
            )
        if is_job_due(job, now=now, last_run_at=job.get("last_run_at")):
            record = run_job(job, cfg, executor=executor, gpu_gate=gpu_gate, now=now)
            results.append(record)
            job["last_run_at"] = now.isoformat()
            changed = True

    if changed:
        doc["day_jobs"] = day_jobs
        doc["side_jobs"] = side_jobs
        _save_jobs_doc(cfg, doc)

    # Run plugin-registered jobs
    plugin_results = run_plugin_jobs(cfg, now=now)
    results.extend(plugin_results)

    # Flush any deferred pings now that we are in active hours.
    with contextlib.suppress(Exception):
        from faraday_ops.proactive_pings import flush_deferred_pings
        flush_deferred_pings(cfg, now=now)

    return results
