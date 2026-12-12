"""Daily upkeep: WAL checkpoint, query-planner statistics, bounded disk use.

The build spec (section 7) describes this as `cron/daily_refresh.sh`; the work is
here so it is testable and so the shell script stays a four-line cron entry.

Pruning is deliberately narrow. "Clean /tmp older than 24 hours" would delete
another program's files, so the refresh only removes artifacts this repo created:
the gate writes its scratch files as `faraday-verify-*`, and it names them that
way for this function to find.
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Any

from . import cloud_memory, config as config_mod
from . import memory_hygiene, session_extract
from .exports import GATE_SCRATCH_PREFIX, resolve_exports_dir
from .knowledge import Knowledge, KnowledgeError, database_path

def _preview_keep_suffixes() -> tuple[str, ...]:
    """Return the registered made-thing suffixes at call time."""
    from . import plugin_api
    return tuple(plugin_api.active().made_kinds.keys())


DEFAULT_PREVIEW_AGE_DAYS = 7.0
DEFAULT_ARTIFACT_AGE_HOURS = 24.0


def prune_artifacts(
    directory: str | Path,
    *,
    pattern: str = f"{GATE_SCRATCH_PREFIX}*",
    older_than_hours: float = DEFAULT_ARTIFACT_AGE_HOURS,
    now: float | None = None,
) -> list[Path]:
    """Delete stale gate scratch files. Files only; never recurse."""
    root = Path(directory)
    if not root.is_dir():
        return []
    moment = now if now is not None else time.time()
    removed: list[Path] = []
    for candidate in root.glob(pattern):
        if not candidate.is_file() or candidate.is_symlink():
            continue
        try:
            age_h = (moment - candidate.stat().st_mtime) / 3600.0
        except OSError:
            continue
        if age_h > older_than_hours:
            try:
                candidate.unlink()
            except OSError:
                continue
            removed.append(candidate)
    return removed


def prune_previews(
    previews_dir: str | Path,
    *,
    models_dir: str | Path | None = None,
    older_than_days: float = DEFAULT_PREVIEW_AGE_DAYS,
    now: float | None = None,
) -> list[Path]:
    """Delete old thumbnails whose model is no longer exported.

    A thumbnail is "starred" — kept — when a model file with the same stem
    still exists next to the previews directory. That is derivable from the disk,
    so no separate star file has to be maintained or trusted.
    """
    root = Path(previews_dir)
    if not root.is_dir():
        return []
    models = Path(models_dir) if models_dir else root.parent
    moment = now if now is not None else time.time()
    removed: list[Path] = []
    for candidate in sorted(root.glob("*.png")):
        if not candidate.is_file():
            continue
        if any((models / f"{candidate.stem}{suffix}").exists() for suffix in _preview_keep_suffixes()):
            continue
        try:
            age_days = (moment - candidate.stat().st_mtime) / 86400.0
        except OSError:
            continue
        if age_days > older_than_days:
            try:
                candidate.unlink()
            except OSError:
                continue
            removed.append(candidate)
    return removed


def backup_goals(
    source: str | Path | None,
    directory: str | Path | None,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """The goals file lives outside git. This is the only copy that survives a delete."""
    if not source:
        return {"copied": None, "reason": "no goals file configured"}
    path = Path(source).expanduser()
    if not path.is_file():
        return {"copied": None, "reason": f"no goals file at {path}"}
    if not directory:
        return {"copied": None, "reason": "no goals backup directory configured"}
    moment = now if now is not None else time.time()
    stamp = time.strftime("%Y-%m-%d", time.localtime(moment))
    target = Path(directory) / f"goals-{stamp}.md"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    except OSError as exc:
        return {"copied": None, "reason": f"copy failed: {exc}"}
    return {"copied": str(target), "reason": ""}


def run(
    *,
    db_path: str | Path | None = None,
    tmp_dir: str | Path | None = None,
    exports_dir: str | Path | None = None,
    now: float | None = None,
    goals_source: str | Path | None = None,
    goals_backup_dir: str | Path | None = None,
    cfg: dict[str, Any] | None = None,
    workbench_db: str | Path | None = None,
    extract_sessions: bool | None = None,
    extract_client: Any = None,
    max_extract_sessions: int = 5,
) -> dict[str, Any]:
    """One refresh. Returns what happened, including what could not be done."""
    exports = Path(exports_dir) if exports_dir else resolve_exports_dir()
    scratch = Path(tmp_dir) if tmp_dir else Path("/tmp")
    report: dict[str, Any] = {"database": None, "pruned": {}, "errors": [], "goals": {}}

    should_extract = (db_path is None) if extract_sessions is None else bool(extract_sessions)
    db = Path(db_path) if db_path else database_path()
    if db.exists():
        if should_extract:
            try:
                loaded_cfg = cfg if cfg is not None else config_mod.load()
                report["session_extract"] = session_extract.extract_completed_sessions(
                    loaded_cfg,
                    workbench_db=workbench_db,
                    knowledge_db=db,
                    max_sessions=max_extract_sessions,
                    client=extract_client,
                )
            except Exception as exc:  # noqa: BLE001 - extraction failure must not block refresh
                report["session_extract"] = {"ok": False, "written": 0, "error": str(exc)}
            try:
                loaded_cfg = cfg if cfg is not None else config_mod.load()
                report["cloud_memory"] = cloud_memory.refresh(loaded_cfg, db, limit=40, client=extract_client)
            except Exception as exc:  # noqa: BLE001 - cloud memory failure must not block refresh
                report["cloud_memory"] = {"ok": False, "error": str(exc)}
        else:
            report["cloud_memory"] = {"ok": True, "skipped": "extraction disabled"}
        try:
            with Knowledge(db, load_vector=True) as knowledge:
                report["hygiene"] = memory_hygiene.run(knowledge, now=now)
                checkpoint = knowledge.checkpoint("TRUNCATE")
                knowledge.optimize()
                stats = knowledge.stats()
            report["database"] = {
                "path": str(db),
                "checkpoint": checkpoint,
                "rules": stats["rules"],
                "documents": stats["documents"],
                "size_bytes": stats["size_bytes"],
            }
        except (KnowledgeError, OSError) as exc:
            # A checkpoint that did not happen is a finding, not a silent skip.
            report["errors"].append(f"database: {exc}")
            report["database"] = {"path": str(db), "error": str(exc)}
    else:
        report["database"] = {"path": str(db), "status": "absent"}

    artifacts = prune_artifacts(scratch, now=now)
    previews = prune_previews(exports / "models" / "previews", models_dir=exports / "models", now=now)
    report["pruned"] = {
        "scratch": [path.name for path in artifacts],
        "previews": [path.name for path in previews],
    }
    report["goals"] = backup_goals(goals_source, goals_backup_dir, now=now)
    if report["goals"].get("reason") and goals_source:
        # A configured goals file that could not be copied is a finding, not silence.
        report["errors"].append(f"goals: {report['goals']['reason']}")
    report["ok"] = not report["errors"]
    return report


def snapshot_report(report: dict[str, Any]) -> str:
    """One-line summary for cron output."""
    database = report.get("database") or {}
    state = database.get("status") or ("error" if database.get("error") else "refreshed")
    pruned = report.get("pruned") or {}
    goals = report.get("goals") or {}
    extracted = int((report.get("session_extract") or {}).get("written") or 0)
    parts = [
        f"database {state}; pruned {len(pruned.get('scratch') or [])} scratch file(s), "
        f"{len(pruned.get('previews') or [])} preview(s)"
    ]
    if extracted > 0:
        parts.append(f"; extracted {extracted} memory fact(s)")
    if goals.get("copied"):
        parts.append(f"; goals backed up to {Path(goals['copied']).name}")
    return "".join(parts)


__all__ = [
    "prune_artifacts",
    "prune_previews",
    "run",
    "snapshot_report",
]
