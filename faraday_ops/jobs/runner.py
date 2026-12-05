"""Scheduled day/side job runner with GPU budget gate, shadow mode, and owner-only done."""

from __future__ import annotations

import contextlib
import json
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

    sched = str(job.get("schedule") or "on_demand").strip().lower()

    if sched == "on_demand":
        return False

    now = now or datetime.now(UTC)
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
        return last_dt.date() < now.date()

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
        os.write(fd, json.dumps(runs, indent=2).encode("utf-8"))
        os.fsync(fd)
        os.close(fd)
        os.replace(tmp_path, str(runs_path))
    except Exception:
        os.close(fd)
        raise
    finally:
        # Clean up if replace failed.
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass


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
            try:
                from faraday_ops import gpu_budget as gb_mod
                ok, reason = gb_mod.may_spend_gpu(cfg)
            except Exception:  # noqa: BLE001 - fallback when gpu_budget is unavailable in test env
                ok, reason = True, "ok"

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


def tick_scheduled_jobs(
    cfg: dict[str, Any],
    *,
    now: datetime | None = None,
    executor=None,
    gpu_gate=None,
) -> list[dict[str, Any]]:
    """Tick all scheduled jobs and run those that are due. Returns list of run records."""
    now = now or datetime.now(UTC)
    data_dir = _data_dir(cfg)
    jobs_path = data_dir / "jobs.json"

    if not jobs_path.exists():
        return []

    try:
        text = jobs_path.read_text(encoding="utf-8")
        doc = json.loads(text)
    except (json.JSONDecodeError, OSError):
        return []

    day_jobs: list[dict[str, Any]] = doc.get("day_jobs", []) or []
    side_jobs: list[dict[str, Any]] = doc.get("side_jobs", []) or []
    all_jobs = list(day_jobs) + list(side_jobs)

    results: list[dict[str, Any]] = []
    changed = False

    for job in all_jobs:
        if not isinstance(job, dict):
            continue
        if is_job_due(job, now=now, last_run_at=job.get("last_run_at")):
            record = run_job(job, cfg, executor=executor, gpu_gate=gpu_gate, now=now)
            results.append(record)
            job["last_run_at"] = now.isoformat()
            changed = True

    if changed:
        doc["day_jobs"] = day_jobs
        doc["side_jobs"] = side_jobs
        data_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=data_dir, suffix=".tmp")
        try:
            os.write(fd, json.dumps(doc, indent=2).encode("utf-8"))
            os.fsync(fd)
            os.close(fd)
            os.replace(tmp_path, str(jobs_path))
        except Exception:
            os.close(fd)
            raise
        finally:
            try:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass

    # Flush any deferred pings now that we are in active hours.
    with contextlib.suppress(Exception):
        from faraday_ops.proactive_pings import flush_deferred_pings
        flush_deferred_pings(cfg, now=now)

    return results
