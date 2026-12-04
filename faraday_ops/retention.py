"""Bounded retention for Faraday's own artifacts (design: 2026-11-28).

Every helper takes explicit paths and returns a report, so nothing needs live
Faraday state to test. The CLI and the nightly refresh pass paths resolved from
`paths` and `config.data_dir`; no helper walks the home directory looking for
things to delete.
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import sqlite3
import stat
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import active_agents
from . import config as config_mod
from . import journal, paths

DAY_SECONDS = 86400.0
BUSY_SECONDS = 600.0
DB_BUSY_TIMEOUT_MS = 2000
WATCH_LOG_MAX_FILES = 200

DEFAULTS: dict[str, float] = {
    "run_events": 30,
    "approvals": 30,
    "offload_transcripts": 30,
    "logs": 30,
    "autonomy_journal": 30,
    "other_journals": 90,
    "audit_journal": 365,
}
FINISHED_STATUSES = ("succeeded", "failed", "cancelled")
SUMMARY_KINDS = ("run.started", "run.done", "run.failed", "run.cancelled")
TIME_KEYS = ("at", "ts", "time")
ROTATED_LOG_PATTERNS = ("*.log.[0-9]*", "*.log.[0-9]*.gz")


def _report() -> dict[str, Any]:
    return {"examined": 0, "removed": 0, "bytes": 0, "skipped": [], "errors": []}


def _merge(target: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
    for key in ("examined", "removed", "bytes"):
        target[key] += int(source.get(key) or 0)
    for key in ("skipped", "errors"):
        target[key].extend(source.get(key) or [])
    return target


def _days(value: Any, default: float) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        days = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(days) or days <= 0:
        return default
    return days


def windows(cfg: dict[str, Any]) -> dict[str, float]:
    """One window per category; a bad value falls back to the spec default."""
    raw = config_mod.get(cfg, "retention", "windows_days", default=None)
    if not isinstance(raw, dict):
        raw = {}
    return {name: _days(raw.get(name), default) for name, default in DEFAULTS.items()}


def _moment(now: float | datetime | None) -> float:
    if now is None:
        return time.time()
    if isinstance(now, datetime):
        return now.timestamp()
    return float(now)


def _parse_time(value: Any) -> float | None:
    """ISO text (with or without a zone) or epoch seconds, in any time key."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        stamp = float(value)
        return stamp if math.isfinite(stamp) else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        stamp = float(text)
    except ValueError:
        pass
    else:
        return stamp if math.isfinite(stamp) else None
    candidate = text[:-1] + "+00:00" if text[-1] in "Zz" else text
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def _is_busy(info: os.stat_result, moment: float) -> bool:
    """A write in the last ten minutes wins over any configured window.

    `st_ctime` is checked as well as `st_mtime`: an aged mtime alone cannot
    prove that a file has not just been restored or rewritten.
    """
    return max(info.st_mtime, info.st_ctime) > moment - BUSY_SECONDS


def _stat(path: Path) -> os.stat_result:
    return os.lstat(path)


def _prune_db(
    db_path: str | Path,
    *,
    older_than_days: float,
    now: float | datetime | None,
    apply: bool,
    events: bool = True,
    approvals: bool = True,
) -> dict[str, Any]:
    """One transaction over run events and resolved approvals.

    `runs` rows are never touched. Events are removed only for finished runs;
    approvals are removed only when resolved and attached to a finished run.
    """
    report = _report()
    path = Path(db_path)
    if path.is_symlink() or not path.is_file():
        report["errors"].append(f"database unavailable: {path}")
        return report
    moment = _moment(now)
    cutoff = moment - older_than_days * DAY_SECONDS
    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(str(path), timeout=DB_BUSY_TIMEOUT_MS / 1000.0)
        connection.row_factory = sqlite3.Row
        connection.execute(f"PRAGMA busy_timeout={DB_BUSY_TIMEOUT_MS}")
        connection.execute("BEGIN IMMEDIATE" if apply else "BEGIN")

        finished = [
            row["id"]
            for row in connection.execute(
                "SELECT id FROM runs WHERE status IN (?, ?, ?)", FINISHED_STATUSES
            )
        ]
        finished_set = set(finished)
        if events:
            for row in connection.execute(
                "SELECT id, updated_at FROM runs WHERE status IN (?, ?, ?)", FINISHED_STATUSES
            ):
                stamp = _parse_time(row["updated_at"])
                if stamp is None:
                    report["skipped"].append(f"undated run: {row['id']}")
                    continue
                if stamp >= cutoff:
                    continue
                candidates = connection.execute(
                    "SELECT id, length(CAST(data AS BLOB)) AS size FROM run_events "
                    "WHERE run_id = ? AND kind NOT IN (?, ?, ?, ?)",
                    (row["id"], *SUMMARY_KINDS),
                ).fetchall()
                report["examined"] += len(candidates)
                report["removed"] += len(candidates)
                report["bytes"] += sum(int(item["size"] or 0) for item in candidates)
                if apply and candidates:
                    connection.executemany(
                        "DELETE FROM run_events WHERE id = ?", [(item["id"],) for item in candidates]
                    )
        if approvals:
            for row in connection.execute(
                "SELECT id, run_id, created_at FROM approvals WHERE status != 'pending'"
            ):
                if row["run_id"] not in finished_set:
                    report["skipped"].append(f"unfinished run's approval: {row['id']}")
                    continue
                stamp = _parse_time(row["created_at"])
                if stamp is None:
                    report["skipped"].append(f"undated approval: {row['id']}")
                    continue
                if stamp >= cutoff:
                    continue
                report["examined"] += 1
                report["removed"] += 1
                payload = connection.execute(
                    "SELECT length(CAST(payload AS BLOB)) AS size FROM approvals WHERE id = ?",
                    (row["id"],),
                ).fetchone()
                report["bytes"] += int(payload["size"] or 0) if payload else 0
                if apply:
                    connection.execute("DELETE FROM approvals WHERE id = ?", (row["id"],))

        if apply:
            connection.commit()
        else:
            connection.rollback()
    except (sqlite3.Error, OSError) as exc:
        report["errors"].append(f"database: {exc}")
        if connection is not None:
            with contextlib.suppress(sqlite3.Error):
                connection.rollback()
    finally:
        if connection is not None:
            with contextlib.suppress(sqlite3.Error):
                connection.close()
    return report


def prune_run_events(
    db_path: str | Path,
    *,
    older_than_days: float,
    now: float | datetime | None,
    apply: bool,
) -> dict[str, Any]:
    """Prune both run events and resolved approvals with one window."""
    return _prune_db(db_path, older_than_days=older_than_days, now=now, apply=apply)


def prune_old_files(
    directory: str | Path,
    pattern: str,
    *,
    older_than_days: float,
    now: float | datetime | None,
    apply: bool,
) -> dict[str, Any]:
    """Delete old regular files directly inside `directory`; never symlinks."""
    report = _report()
    root = Path(directory)
    if not root.is_dir() or root.is_symlink():
        return report
    moment = _moment(now)
    cutoff = moment - older_than_days * DAY_SECONDS
    seen: set[Path] = set()
    for candidate in sorted(root.glob(pattern)):
        if candidate in seen:
            continue
        seen.add(candidate)
        if candidate.is_symlink():
            report["skipped"].append(f"symlink: {candidate.name}")
            continue
        try:
            info = _stat(candidate)
        except OSError as exc:
            report["errors"].append(f"stat {candidate.name}: {exc}")
            continue
        if not stat.S_ISREG(info.st_mode):
            continue
        report["examined"] += 1
        if _is_busy(info, moment):
            report["skipped"].append(f"busy: {candidate.name}")
            continue
        if info.st_mtime >= cutoff:
            continue
        report["removed"] += 1
        report["bytes"] += info.st_size
        if apply:
            try:
                candidate.unlink()
            except OSError as exc:
                report["errors"].append(f"delete {candidate.name}: {exc}")
                report["removed"] -= 1
                report["bytes"] -= info.st_size
    return report


def prune_watch_logs(
    cfg: dict[str, Any],
    *,
    older_than_days: float,
    now: float | datetime | None,
    apply: bool,
    max_files: int | None = None,
) -> dict[str, Any]:
    """Prune aged and excess watch logs, never one belonging to a live run."""
    report = _report()
    directory = config_mod.data_dir(cfg) / "watch"
    if not directory.is_dir() or directory.is_symlink():
        return report
    moment = _moment(now)
    cutoff = moment - older_than_days * DAY_SECONDS
    limit = WATCH_LOG_MAX_FILES if max_files is None else max_files
    active = {
        str(Path(str(entry.get("watch_log") or "")).resolve())
        for entry in active_agents.active()
        if entry.get("watch_log")
    }
    candidates: list[tuple[Path, os.stat_result]] = []
    for path in sorted(directory.glob("*.log")):
        if path.is_symlink():
            report["skipped"].append(f"symlink: {path.name}")
            continue
        try:
            info = _stat(path)
        except OSError as exc:
            report["errors"].append(f"stat {path.name}: {exc}")
            continue
        if not stat.S_ISREG(info.st_mode):
            continue
        report["examined"] += 1
        if str(path.resolve()) in active:
            report["skipped"].append(f"active: {path.name}")
            continue
        if _is_busy(info, moment):
            report["skipped"].append(f"busy: {path.name}")
            continue
        candidates.append((path, info))

    doomed: set[Path] = set()
    for path, info in candidates:
        if info.st_mtime < cutoff:
            doomed.add(path)
    ordered = sorted(candidates, key=lambda item: (item[1].st_mtime, item[0].name))
    if len(ordered) > limit:
        doomed.update(path for path, _ in ordered[: len(ordered) - limit])
    for path in doomed:
        report["removed"] += 1
        report["bytes"] += next(info.st_size for candidate, info in candidates if candidate == path)
        if apply:
            try:
                path.unlink()
            except OSError as exc:
                report["errors"].append(f"delete {path.name}: {exc}")
                report["removed"] -= 1
    return report


def _record_stamp(line: bytes, time_keys: tuple[str, ...]) -> float | None:
    try:
        record = json.loads(line)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(record, dict):
        return None
    for key in time_keys:
        if key in record:
            stamp = _parse_time(record[key])
            if stamp is not None:
                return stamp
    return None


def prune_jsonl(
    path: str | Path,
    *,
    older_than_days: float,
    now: float | datetime | None,
    apply: bool,
    time_keys: tuple[str, ...] = TIME_KEYS,
) -> dict[str, Any]:
    """Drop dated old records, keeping every other line's original bytes."""
    report = _report()
    target = Path(path)
    if not target.exists():
        return report
    if target.is_symlink() or not target.is_file():
        report["skipped"].append(f"not a regular file: {target.name}")
        return report
    moment = _moment(now)
    cutoff = moment - older_than_days * DAY_SECONDS
    try:
        before = _stat(target)
        if _is_busy(before, moment):
            report["skipped"].append("busy")
            return report
        raw = target.read_bytes()
    except OSError as exc:
        report["errors"].append(f"read {target.name}: {exc}")
        return report

    kept: list[bytes] = []
    for line in raw.splitlines(keepends=True):
        report["examined"] += 1
        stamp = _record_stamp(line, time_keys)
        if stamp is not None and stamp < cutoff:
            report["removed"] += 1
            report["bytes"] += len(line)
        else:
            kept.append(line)
    if not apply or not report["removed"]:
        return report

    try:
        after = _stat(target)
    except OSError as exc:
        report["errors"].append(f"stat {target.name}: {exc}")
        return report
    if after.st_size != before.st_size or after.st_mtime != before.st_mtime:
        report["skipped"].append("busy")
        return report

    payload = b"".join(kept)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            os.fchmod(handle.fileno(), stat.S_IMODE(before.st_mode))
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except OSError as exc:
        report["errors"].append(f"replace {target.name}: {exc}")
    finally:
        with contextlib.suppress(OSError):
            temporary.unlink()
    return report


def _unique_dirs(directories: list[Path]) -> list[Path]:
    out: list[Path] = []
    for directory in directories:
        if directory not in out:
            out.append(directory)
    return out


def _append_summary(path: Path, payload: dict[str, Any]) -> None:
    try:
        journal.append_line(path, json.dumps(payload, sort_keys=True) + "\n")
    except OSError as exc:
        raise RuntimeError(f"cannot append retention summary: {exc}") from exc


def _auto_prune_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    raw = (cfg.get("retention") or {}).get("auto_prune") if isinstance(cfg, dict) else {}
    raw = raw if isinstance(raw, dict) else {}
    enabled = bool(raw.get("enabled", False))
    try:
        expire_days = max(1, int(raw.get("expire_days", 30)))
    except (TypeError, ValueError):
        expire_days = 30
    schedule = str(raw.get("schedule", "weekly") or "weekly")
    return {"enabled": enabled, "expire_days": expire_days, "schedule": schedule}


def _protected_workspace_paths(cfg: dict[str, Any]) -> set[Path]:
    protected: set[Path] = set()
    with contextlib.suppress(OSError, RuntimeError, ValueError):
        for row in active_agents.active():
            ws = row.get("workspace") if isinstance(row, dict) else None
            if ws:
                protected.add(Path(str(ws)).expanduser().resolve())
    with contextlib.suppress(OSError, RuntimeError, ValueError, ImportError):
        from faraday_ops.workbench import site_hub

        class _NullStore:
            def list_projects(self) -> list[dict[str, Any]]:
                return []

        raw_home = (cfg.get("workbench") or {}).get("projects_home") if isinstance(cfg, dict) else None
        home = Path(str(raw_home)).expanduser() if raw_home else paths.home()
        sites_payload = site_hub.collect_sites(cfg, _NullStore(), home=home)
        for site in sites_payload.get("sites", []) if isinstance(sites_payload, dict) else []:
            if not isinstance(site, dict):
                continue
            status = str(site.get("status", "")).lower()
            if status in {"live", "running", "serving"} or site.get("dirty"):
                raw_path = site.get("path")
                if raw_path:
                    protected.add(Path(str(raw_path)).expanduser().resolve())
    return protected


def _newest_mtime(root: Path, cutoff: float) -> float:
    """Newest modification time of the folder or anything inside it (symlinks are not followed).

    A folder's own mtime changes only when its direct entries do, so editing a file deep inside would
    leave it looking untouched. Stops early once something newer than `cutoff` is found.
    """
    newest = root.stat().st_mtime
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in [*dirnames, *filenames]:
            try:
                newest = max(newest, os.lstat(os.path.join(dirpath, name)).st_mtime)
            except OSError:
                continue
            if newest >= cutoff:
                return newest
    return newest


def prune_stale_workspaces(
    cfg: dict[str, Any],
    *,
    apply: bool = False,
    now: float | datetime | None = None,
) -> dict[str, Any]:
    """Optionally prune untouched, inactive project folders when auto-prune is enabled."""
    report = _report()
    settings = _auto_prune_cfg(cfg)
    report["enabled"] = settings["enabled"]
    report["expire_days"] = settings["expire_days"]
    report["schedule"] = settings["schedule"]
    if not settings["enabled"]:
        return report

    moment = _moment(now)
    cutoff = moment - (settings["expire_days"] * 86400.0)
    protected = _protected_workspace_paths(cfg)
    raw_home = (cfg.get("workbench") or {}).get("projects_home") if isinstance(cfg, dict) else None
    if not raw_home:
        return report
    root = Path(str(raw_home)).expanduser()
    if not root.is_dir():
        return report

    import shutil

    for child in sorted(root.iterdir()):
        if child.name.startswith(".") or child.is_symlink() or not child.is_dir():
            continue
        report["examined"] += 1
        try:
            resolved = child.resolve()
        except OSError:
            continue
        if resolved in protected:
            continue
        try:
            latest_mtime = _newest_mtime(child, cutoff)
        except OSError as exc:
            report["errors"].append(f"{child}: {exc}")
            continue
        if latest_mtime >= cutoff:
            continue
        size = 0
        try:
            for item in child.rglob("*"):
                if item.is_file() and not item.is_symlink():
                    size += item.stat().st_size
        except OSError:
            pass
        if apply:
            try:
                shutil.rmtree(child)
                report["removed"] += 1
                report["bytes"] += size
            except OSError as exc:
                report["errors"].append(f"{child}: {exc}")
        else:
            report["removed"] += 1
            report["bytes"] += size
    return report


def run(cfg: dict[str, Any], *, apply: bool = False, now: float | datetime | None = None) -> dict[str, Any]:
    """Apply every configured window to Faraday's own places and journal it."""
    moment = _moment(now)
    at = datetime.fromtimestamp(moment, UTC).isoformat()
    window = windows(cfg)
    data = config_mod.data_dir(cfg)
    home = paths.home()
    log_dir = data / "logs"
    home_logs = home / "logs"
    summary_path = log_dir / "retention.jsonl"
    categories = {name: _report() for name in DEFAULTS}

    db = paths.workbench_db()
    categories["run_events"] = _prune_db(
        db, older_than_days=window["run_events"], now=moment, apply=apply,
        events=True, approvals=False,
    )
    categories["approvals"] = _prune_db(
        db, older_than_days=window["approvals"], now=moment, apply=apply,
        events=False, approvals=True,
    )
    categories["offload_transcripts"] = prune_old_files(
        log_dir / "offload", "*.json",
        older_than_days=window["offload_transcripts"], now=moment, apply=apply,
    )
    for directory in _unique_dirs([log_dir, home_logs]):
        for pattern in ROTATED_LOG_PATTERNS:
            _merge(
                categories["logs"],
                prune_old_files(
                    directory, pattern,
                    older_than_days=window["logs"], now=moment, apply=apply,
                ),
            )
    _merge(
        categories["logs"],
        prune_watch_logs(
            cfg, older_than_days=window["logs"], now=moment, apply=apply,
        ),
    )
    categories["autonomy_journal"] = prune_jsonl(
        data / "autonomy.jsonl",
        older_than_days=window["autonomy_journal"], now=moment, apply=apply,
    )
    for target in (log_dir / "self_build.jsonl", home_logs / "conductor.jsonl"):
        _merge(
            categories["other_journals"],
            prune_jsonl(
                target, older_than_days=window["other_journals"], now=moment, apply=apply
            ),
        )
    for target in (home_logs / "control-audit.jsonl", summary_path):
        _merge(
            categories["audit_journal"],
            prune_jsonl(
                target, older_than_days=window["audit_journal"], now=moment, apply=apply
            ),
        )
    auto_prune_report = prune_stale_workspaces(
        cfg, apply=apply, now=moment
    )

    summary = {
        "at": at,
        "applied": apply,
        "categories": {
            name: {
                "examined": category["examined"],
                "removed": category["removed"],
                "bytes": category["bytes"],
            }
            for name, category in categories.items()
        },
    }
    try:
        _append_summary(summary_path, summary)
    except RuntimeError as exc:
        categories["audit_journal"]["errors"].append(str(exc))

    return {
        "applied": apply,
        "at": at,
        "categories": categories,
        "auto_prune": auto_prune_report,
        "ok": not any(category["errors"] for category in categories.values()) and not auto_prune_report["errors"],
    }


__all__ = [
    "DEFAULTS",
    "prune_jsonl",
    "prune_old_files",
    "prune_run_events",
    "prune_stale_workspaces",
    "run",
    "windows",
]
