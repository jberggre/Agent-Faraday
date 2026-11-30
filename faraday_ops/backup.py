"""Snapshots of the single-file database and the full Faraday state.

`knowledge.db` is the whole memory: FTS5 notes, verification telemetry, learned
rules. One file on one NVMe is a single point of failure, so Faraday takes its
own consistent copies with `VACUUM INTO` (safe while writers are active), checks
the copy actually opens, and keeps a bounded history.

The state snapshot is the restorable unit: every top-level database (including
the workbench store), the JSONL journals, the small state files, the tracked
YAML config, the harness sessions and declarations, and the owner's goals file,
copied into one private timestamped directory with a manifest and `SHA256SUMS`.
`verify_state_snapshot` checks every checksum and runs SQLite's integrity check
on every copied database.

`drill_state_snapshot` is the standing restore proof: it stages a throwaway
copy, re-verifies it, opens every database with a real query, parses the
sessions, daemon declarations and goals, and removes the staging directory on
every exit path.

Off-machine copying is owner-gated. The single hook is `offsite_hook`: a
callable that receives the verified snapshot directory after it is safe on
disk. This build passes none and ships no destination or credential. The
systemd unit documents the same hook as an `ExecStartPost=` drop-in.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

STATE_PREFIX = "state"
RESTORE_TEXT = """Faraday state snapshot
======================

Contents:
  databases/   VACUUM INTO copies of the operator databases
  journals/    JSONL journals from the data directory
  state/       small JSON state files from the data directory
  config/      tracked YAML from the checkout (no local.* or secrets.*)
  sessions/    ~/.faraday/sessions/*.json (resumable harness sessions)
  harness/     daemons.json and routing.json
  goals/       the owner's FARADAY-GOALS.md
  journals/harness/control-audit.jsonl
  site/        the site's own folders named in backup.site_dirs (for example uploads)

No token, lease, socket, secrets file or config/local.* file is included.

Restore, with faraday-daemon, faraday-control and faraday-site stopped:
  1. copy databases/*.db back to /var/lib/faraday/; workbench.db belongs in
     ~/.faraday/state/;
  2. copy journals/ and state/ back to /var/lib/faraday/;
  3. copy journals/harness/control-audit.jsonl back to ~/.faraday/logs/;
  4. copy config/*.yaml back to the checkout's config/ directory; databases named
     in backup.site_databases go back to their folder under the site, and
     site/<dir>/ back to the site's <dir>/;
  5. copy sessions/*.json to ~/.faraday/sessions/, harness/daemons.json and
     harness/routing.json to ~/.faraday/, and goals/*.md to the path named by
     daemon.goals_file (default FARADAY-GOALS.md in the checkout);
  6. run: python -m faraday_ops backup --verify <this directory>;
  7. before trusting it, run: python -m faraday_ops backup --drill <this
     directory>. The drill stages a throwaway copy, re-verifies every checksum,
     opens and queries every database, parses the sessions, daemon declarations
     and goals, then removes the staging directory. It exits non-zero on any
     failure. That is the standing proof this snapshot is restorable.

The checksums in SHA256SUMS cover every copied file. Off-machine copying is
owner-gated; this snapshot is local only.
"""


class BackupError(RuntimeError):
    """The source is missing, the snapshot failed, or the copy is corrupt."""


@dataclass(frozen=True)
class StateSnapshot:
    path: Path
    files: int
    bytes: int
    digest: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": True,
            "path": str(self.path),
            "files": self.files,
            "bytes": self.bytes,
            "digest": self.digest,
        }


def _stamp(now: datetime | None) -> str:
    moment = now or datetime.now(UTC)
    return moment.strftime("%Y%m%dT%H%M%S")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _vacuum_into(source: Path, target: Path) -> None:
    escaped = str(target).replace("'", "''")
    conn = sqlite3.connect(source)
    try:
        conn.execute(f"VACUUM INTO '{escaped}'")
    finally:
        conn.close()


def _private(path: Path, mode: int) -> None:
    try:
        path.chmod(mode)
    except OSError:
        pass


def _state_sources(
    data_dir: str | Path,
    config_dir: str | Path,
    extra_databases: Iterable[str | Path],
    extra_files: Iterable[tuple[str | Path, str]] = (),
) -> list[tuple[Path, str, str]]:
    """The files that make a snapshot restorable, in a stable order."""
    data = Path(data_dir).expanduser()
    config = Path(config_dir).expanduser()
    sources: list[tuple[Path, str, str]] = []
    seen: set[str] = set()

    def add(source: Path, relative: str, kind: str) -> None:
        if relative in seen or not source.is_file():
            return
        seen.add(relative)
        sources.append((source, relative, kind))

    if data.is_dir():
        for database in sorted(data.glob("*.db")):
            add(database, f"databases/{database.name}", "database")
        for journal in sorted(data.glob("*.jsonl")):
            add(journal, f"journals/{journal.name}", "journal")
        for state in sorted(data.glob("*.json")):
            add(state, f"state/{state.name}", "state")
        sessions = data / "sessions"
        if sessions.is_dir():
            for session in sorted(sessions.glob("*.json")):
                add(session, f"sessions/{session.name}", "state")
        logs = data / "logs"
        if logs.is_dir():
            for journal in sorted(logs.glob("*.jsonl")):
                add(journal, f"journals/logs/{journal.name}", "journal")
    for extra in extra_databases:
        path = Path(extra).expanduser()
        add(path, f"databases/{path.name}", "database")
    for source, relative in extra_files:
        # The caller names the destination, so refuse anything that could
        # escape the snapshot directory before copying a single byte.
        rel = Path(relative)
        if rel.is_absolute() or not rel.parts or ".." in rel.parts:
            raise BackupError(f"unsafe extra file path: {relative!r}")
        candidate = Path(source).expanduser()
        kind = (
            "database"
            if candidate.suffix == ".db"
            else "journal"
            if candidate.suffix == ".jsonl"
            else "state"
        )
        add(candidate, str(rel), kind)
    if config.is_dir():
        for pattern in ("*.yaml", "*.yml"):
            for config_file in sorted(config.glob(pattern)):
                if config_file.name.startswith(("local.", "secrets.")):
                    continue
                add(config_file, f"config/{config_file.name}", "config")
    sources.sort(key=lambda item: item[1])
    return sources


def create_state_snapshot(
    data_dir: str | Path,
    config_dir: str | Path,
    dest_dir: str | Path,
    *,
    keep: int = 7,
    now: datetime | None = None,
    extra_databases: Iterable[str | Path] = (),
    extra_files: Iterable[tuple[str | Path, str]] = (),
    offsite_hook: Callable[[Path], None] | None = None,
) -> StateSnapshot:
    """Copy the full state, verify it, then prune old state snapshots.

    `offsite_hook` is the only off-machine hook. It runs after the local
    snapshot has passed verification; a hook failure leaves the verified local
    snapshot in place and is reported as an error.
    """
    if keep < 1:
        raise ValueError("keep must be at least 1")
    target_dir = Path(dest_dir).expanduser()
    target_dir.mkdir(parents=True, exist_ok=True)
    _private(target_dir, 0o700)
    target = target_dir / f"{STATE_PREFIX}-{_stamp(now)}"
    if target.exists():
        raise BackupError(f"snapshot already exists: {target}")

    sources = _state_sources(data_dir, config_dir, extra_databases, extra_files)
    if not sources:
        raise BackupError(
            f"no state files found under {Path(data_dir).expanduser()} or "
            f"{Path(config_dir).expanduser()}"
        )
    target.mkdir(parents=True, exist_ok=True)
    _private(target, 0o700)
    records: list[dict[str, Any]] = []
    try:
        for source, relative, kind in sources:
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            _private(destination.parent, 0o700)
            if kind == "database":
                _vacuum_into(source, destination)
            else:
                shutil.copy2(source, destination)
            _private(destination, 0o600)
            records.append(
                {
                    "path": relative,
                    "kind": kind,
                    "bytes": destination.stat().st_size,
                    "sha256": _sha256(destination),
                }
            )
        records.sort(key=lambda item: str(item["path"]))
        manifest = {
            "version": 1,
            "created_at": (now or datetime.now(UTC)).isoformat(),
            "data_dir": str(Path(data_dir).expanduser()),
            "config_dir": str(Path(config_dir).expanduser()),
            "files": records,
        }
        manifest_path = target / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        _private(manifest_path, 0o600)

        sums = "\n".join(
            f"{record['sha256']}  {record['path']}" for record in records
        )
        sums_path = target / "SHA256SUMS"
        sums_path.write_text(sums + "\n", encoding="utf-8")
        _private(sums_path, 0o600)

        restore_path = target / "RESTORE.txt"
        restore_path.write_text(RESTORE_TEXT, encoding="utf-8")
        _private(restore_path, 0o600)

        verified = verify_state_snapshot(target)
        if not verified["ok"]:
            raise BackupError(
                "snapshot failed its own verification: "
                + "; ".join(verified["errors"])
            )
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        raise

    prune_state(target_dir, keep=keep)
    result = StateSnapshot(
        path=target,
        files=len(records),
        bytes=sum(int(record["bytes"]) for record in records),
        digest=_sha256(sums_path),
    )
    if offsite_hook is not None:
        try:
            offsite_hook(target)
        except Exception as exc:
            raise BackupError(
                f"local snapshot is valid at {target}, but the offsite hook "
                f"failed: {type(exc).__name__}: {exc}"
            ) from exc
    return result


def verify_state_snapshot(path: str | Path) -> dict[str, Any]:
    """Verify a state snapshot's manifest, checksums and databases."""
    root = Path(path).expanduser()
    errors: list[str] = []
    manifest: Any = None
    try:
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        errors.append(f"cannot read manifest.json: {type(exc).__name__}: {exc}")
    records: list[dict[str, Any]] = []
    if isinstance(manifest, dict) and isinstance(manifest.get("files"), list):
        records = [item for item in manifest["files"] if isinstance(item, dict)]
    elif manifest is not None:
        errors.append("manifest.json has no files list")

    total = 0
    listed: dict[str, str] = {}
    for record in records:
        relative = record.get("path")
        if (
            not isinstance(relative, str)
            or not relative
            or Path(relative).is_absolute()
            or ".." in Path(relative).parts
        ):
            errors.append(f"unsafe or missing path: {relative!r}")
            continue
        target = root / relative
        if target.is_symlink():
            errors.append(f"symlink not allowed: {relative}")
            continue
        if not target.is_file():
            errors.append(f"missing file: {relative}")
            continue
        size = target.stat().st_size
        total += size
        if record.get("bytes") != size:
            errors.append(f"size changed: {relative}")
        actual = _sha256(target)
        listed[relative] = actual
        if actual != record.get("sha256"):
            errors.append(f"checksum changed: {relative}")
        if record.get("kind") == "database" and not verify(target):
            errors.append(f"database integrity failed: {relative}")

    sums_path = root / "SHA256SUMS"
    if not sums_path.is_file():
        errors.append("missing SHA256SUMS")
    else:
        recorded: dict[str, str] = {}
        for line in sums_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            parts = line.split(None, 1)
            if len(parts) != 2:
                errors.append(f"malformed SHA256SUMS line: {line!r}")
                continue
            digest, relative = parts
            recorded[relative.strip()] = digest
        if recorded != listed:
            errors.append("SHA256SUMS does not match the manifest")

    # A file added after the snapshot was taken is not covered by any checksum,
    # so it must fail verification rather than ride along unmeasured.
    known = {str(record.get("path")) for record in records}
    metadata = {"manifest.json", "SHA256SUMS", "RESTORE.txt"}
    for candidate in root.rglob("*"):
        if candidate.is_symlink():
            errors.append(
                f"unlisted symlink: {candidate.relative_to(root).as_posix()}"
            )
            continue
        if not candidate.is_file():
            continue
        relative = candidate.relative_to(root).as_posix()
        if relative not in known and relative not in metadata:
            errors.append(f"unlisted file: {relative}")
    return {
        "ok": not errors,
        "path": str(root),
        "files": len(records),
        "bytes": total,
        "errors": errors,
    }


def _quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _inspect_database(path: Path) -> dict[str, Any]:
    """Open one restored database and prove its schema and data pages read."""
    connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        row = connection.execute("PRAGMA integrity_check").fetchone()
        if not row or str(row[0]).lower() != "ok":
            raise BackupError(f"integrity check failed for {path.name}: {row!r}")
        tables = [
            str(item[0])
            for item in connection.execute(
                "SELECT name FROM sqlite_schema WHERE type = 'table' ORDER BY name"
            )
        ]
        views = [
            str(item[0])
            for item in connection.execute(
                "SELECT name FROM sqlite_schema WHERE type = 'view' ORDER BY name"
            )
        ]
        sampled = False
        for table in tables:
            if table.startswith("sqlite_"):
                continue
            # A header check only proves the file starts like SQLite. Reading a
            # real row proves the b-tree pages this snapshot depends on are there.
            connection.execute(
                f"SELECT * FROM {_quote_identifier(table)} LIMIT 1"
            ).fetchone()
            sampled = True
            break
    except sqlite3.Error as exc:
        raise BackupError(f"cannot read {path.name}: {exc}") from exc
    finally:
        connection.close()
    return {
        "name": path.name,
        "tables": len(tables),
        "views": len(views),
        "data_read": sampled,
    }


def drill_state_snapshot(
    path: str | Path,
    *,
    stage_parent: str | Path | None = None,
) -> dict[str, Any]:
    """Prove a snapshot can be restored: copy, re-verify, and read it back.

    The source snapshot is verified before a staging directory exists, so a
    corrupt or tampered snapshot is refused without a half-restore. The copy is
    then verified again, every database is opened read-only and queried, and the
    sessions, daemon declarations and goals are parsed. The staging directory is
    removed on success and on failure; `staging_cleaned` says whether that
    actually happened.
    """
    root = Path(path).expanduser()
    report: dict[str, Any] = {
        "ok": False,
        "path": str(root),
        "snapshot": root.name,
        "files": 0,
        "bytes": 0,
        "databases": [],
        "sessions": {"count": 0},
        "daemons": {"present": False, "count": 0},
        "goals": {"present": False, "files": 0, "count": 0, "warnings": 0},
        "errors": [],
        "warnings": [],
        "staging_cleaned": True,
    }
    if not root.is_dir():
        report["errors"].append(f"snapshot directory not found: {root}")
        return report

    source = verify_state_snapshot(root)
    if not source["ok"]:
        report["errors"].extend(
            f"source snapshot failed verification: {item}" for item in source["errors"]
        )
        return report

    try:
        stage = Path(
            tempfile.mkdtemp(
                prefix="faraday-drill-",
                dir=str(Path(stage_parent).expanduser()) if stage_parent else None,
            )
        )
    except OSError as exc:
        report["errors"].append(f"cannot create staging directory: {exc}")
        return report

    try:
        restored = stage / "snapshot"
        try:
            shutil.copytree(root, restored)
        except (OSError, shutil.Error) as exc:
            report["errors"].append(f"could not stage the snapshot: {exc}")
            return report

        staged = verify_state_snapshot(restored)
        report["files"] = int(staged["files"])
        report["bytes"] = int(staged["bytes"])
        if not staged["ok"]:
            report["errors"].extend(
                f"staged snapshot failed verification: {item}" for item in staged["errors"]
            )
            return report

        database_dir = restored / "databases"
        databases = sorted(database_dir.glob("*.db")) if database_dir.is_dir() else []
        if not databases:
            report["errors"].append("no databases were staged")
        for database in databases:
            try:
                report["databases"].append(_inspect_database(database))
            except BackupError as exc:
                report["errors"].append(str(exc))

        session_dir = restored / "sessions"
        session_files = sorted(session_dir.glob("*.json")) if session_dir.is_dir() else []
        report["sessions"]["count"] = len(session_files)
        for session in session_files:
            try:
                record = json.loads(session.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                report["errors"].append(f"session {session.name} does not parse: {exc}")
                continue
            if not isinstance(record, dict):
                report["errors"].append(f"session {session.name} is not a mapping")
            elif record.get("id") != session.stem:
                report["errors"].append(
                    f"session {session.name} names id {record.get('id')!r}, not its filename"
                )
            elif int(record.get("format") or 0) != 1:
                report["errors"].append(
                    f"session {session.name} uses unknown format {record.get('format')!r}"
                )
            elif not isinstance(record.get("transcript"), list):
                report["errors"].append(f"session {session.name} has no transcript list")
        if not session_files:
            report["warnings"].append("snapshot contains no resumable sessions")

        daemons_path = restored / "harness" / "daemons.json"
        if not daemons_path.is_file():
            report["errors"].append("harness/daemons.json is missing")
        else:
            try:
                declarations = json.loads(daemons_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                report["errors"].append(f"harness/daemons.json does not parse: {exc}")
            else:
                daemons = declarations.get("daemons") if isinstance(declarations, dict) else None
                if not isinstance(daemons, list):
                    report["errors"].append("harness/daemons.json has no daemons list")
                else:
                    report["daemons"] = {"present": True, "count": len(daemons)}

        goal_files = sorted((restored / "goals").glob("*.md"))
        report["goals"]["files"] = len(goal_files)
        if not goal_files:
            report["warnings"].append("snapshot contains no goals file")
        for goal_file in goal_files:
            try:
                from . import goals as goals_mod

                parsed = goals_mod.parse(
                    goal_file.read_text(encoding="utf-8"), path=goal_file
                )
            except (OSError, ValueError) as exc:
                report["errors"].append(f"goals {goal_file.name} does not parse: {exc}")
                continue
            report["goals"]["present"] = True
            report["goals"]["count"] += len(parsed.goals)
            report["goals"]["warnings"] += len(parsed.warnings)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        report["staging_cleaned"] = not stage.exists()
        if not report["staging_cleaned"]:
            report["errors"].append(f"staging directory was not removed: {stage}")

    report["ok"] = not report["errors"]
    return report


def state_snapshots(dest_dir: str | Path) -> list[Path]:
    """State snapshot directories, newest first."""
    directory = Path(dest_dir)
    if not directory.is_dir():
        return []
    found = [
        candidate
        for candidate in directory.glob(f"{STATE_PREFIX}-*")
        if candidate.is_dir()
    ]
    return sorted(found, key=lambda path: path.name, reverse=True)


def latest_state_snapshot(dest_dir: str | Path) -> Path | None:
    found = state_snapshots(dest_dir)
    return found[0] if found else None


def prune_state(dest_dir: str | Path, *, keep: int) -> list[Path]:
    """Delete all but the newest `keep` state snapshot directories."""
    ordered = state_snapshots(dest_dir)
    removed: list[Path] = []
    for stale in ordered[keep:]:
        if stale == ordered[0]:
            continue
        shutil.rmtree(stale, ignore_errors=True)
        removed.append(stale)
    return removed


def snapshot(
    db_path: str | Path,
    dest_dir: str | Path,
    *,
    keep: int = 7,
    now: datetime | None = None,
    prefix: str | None = None,
) -> Path:
    """Copy the database, verify the copy, then prune old snapshots."""
    source = Path(db_path)
    if not source.is_file():
        raise BackupError(f"database not found: {source}")
    if keep < 1:
        raise ValueError("keep must be at least 1")

    target_dir = Path(dest_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    _private(target_dir, 0o700)
    name = f"{prefix or source.stem}-{_stamp(now)}.db"
    target = target_dir / name
    if target.exists():
        raise BackupError(f"snapshot already exists: {target}")

    try:
        _vacuum_into(source, target)
    except sqlite3.Error as exc:
        target.unlink(missing_ok=True)
        raise BackupError(f"snapshot failed: {exc}") from exc
    _private(target, 0o600)

    if not verify(target):
        # A corrupt copy left on disk would be mistaken for a usable snapshot.
        target.unlink(missing_ok=True)
        raise BackupError(f"snapshot failed integrity check: {target}")

    prune(target_dir, keep=keep, prefix=prefix or source.stem)
    return target


def verify(path: str | Path) -> bool:
    """True only if the file opens and SQLite reports it intact."""
    candidate = Path(path)
    if not candidate.is_file():
        return False
    try:
        conn = sqlite3.connect(f"file:{candidate.as_posix()}?mode=ro", uri=True)
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return False
    return bool(row) and str(row[0]).lower() == "ok"


def snapshots(dest_dir: str | Path, *, prefix: str = "knowledge") -> list[Path]:
    """Snapshot files, newest first."""
    directory = Path(dest_dir)
    if not directory.is_dir():
        return []
    found = [p for p in directory.glob(f"{prefix}-*.db") if p.is_file()]
    return sorted(found, key=lambda p: p.name, reverse=True)


def prune(dest_dir: str | Path, *, keep: int, prefix: str = "knowledge") -> list[Path]:
    """Delete all but the newest `keep` snapshots. Returns what was removed."""
    ordered = snapshots(dest_dir, prefix=prefix)
    removed: list[Path] = []
    for stale in ordered[keep:]:
        # Never remove the newest file, whatever the count says.
        if stale == ordered[0]:
            continue
        stale.unlink(missing_ok=True)
        removed.append(stale)
    return removed
