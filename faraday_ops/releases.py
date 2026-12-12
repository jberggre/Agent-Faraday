"""The release history: what was published, when, from which commit."""
from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from . import paths as paths_mod

ENVIRONMENTS = ("preview", "production")
STATUSES = ("live", "superseded", "rolled_back", "failed")
KEEP = 10

_APP_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_ID_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{7,}$")


class ReleaseError(RuntimeError):
    """The app name, release id, environment or status is not usable."""


def check_app(app: str) -> str:
    if not _APP_RE.match(app):
        raise ReleaseError(f"invalid app name {app!r}")
    return app


def check_id(release_id: str) -> str:
    if not _ID_RE.match(release_id):
        raise ReleaseError(f"invalid release id {release_id!r}")
    return release_id


def new_id(digest: str, now: datetime | None = None) -> str:
    if len(digest) < 7:
        raise ReleaseError("digest must be at least 7 hex characters")
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{digest[:7].lower()}"


def _app_dir(app: str, home: str | Path | None) -> Path:
    return paths_mod.home(home) / "releases" / check_app(app)


def _records_dir(app: str, home: str | Path | None) -> Path:
    return _app_dir(app, home) / "records"


def _events_path(app: str, home: str | Path | None) -> Path:
    return _app_dir(app, home) / "events.jsonl"


def _record_path(app: str, release_id: str, home: str | Path | None) -> Path:
    return _records_dir(app, home) / f"{check_id(release_id)}.json"


def _read_events(app: str, home: str | Path | None) -> list[dict]:
    path = _events_path(app, home)
    if not path.exists():
        return []
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            events.append(json.loads(line))
    return events


def _append_event(app: str, event: dict, home: str | Path | None) -> None:
    path = _events_path(app, home)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event) + "\n")


def record(
    app: str,
    *,
    release_id: str,
    environment: str,
    target: str,
    commit: str,
    branch: str,
    subject: str,
    files_digest: str,
    url: str = "",
    made_by: str = "owner",
    data_snapshot: str | None = None,
    status: str = "live",
    home: str | Path | None = None,
) -> dict:
    check_app(app)
    check_id(release_id)
    if environment not in ENVIRONMENTS:
        raise ReleaseError(f"unknown environment {environment!r}")
    if status not in STATUSES:
        raise ReleaseError(f"unknown status {status!r}")

    record_path = _record_path(app, release_id, home)
    record_path.parent.mkdir(parents=True, exist_ok=True)

    record_data = {
        "id": release_id,
        "app": app,
        "environment": environment,
        "target": target,
        "commit": commit,
        "branch": branch,
        "subject": subject,
        "files_digest": files_digest,
        "url": url,
        "made_by": made_by,
        "data_snapshot": data_snapshot,
        "status": status,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }

    try:
        with record_path.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(record_data, indent=2))
    except FileExistsError as exc:
        raise ReleaseError(f"release {release_id} already exists") from exc

    _append_event(
        app,
        {
            "at": record_data["created_at"],
            "release": release_id,
            "status": status,
            "note": "",
        },
        home,
    )
    return record_data


def set_status(app: str, release_id: str, status: str, *, note: str = "", home: str | Path | None = None) -> None:
    check_app(app)
    check_id(release_id)
    if status not in STATUSES:
        raise ReleaseError(f"unknown status {status!r}")

    record_path = _record_path(app, release_id, home)
    if not record_path.exists():
        raise ReleaseError(f"release {release_id} does not exist")

    _append_event(
        app,
        {
            "at": datetime.now(timezone.utc).isoformat(),
            "release": release_id,
            "status": status,
            "note": note,
        },
        home,
    )


def get(app: str, release_id: str, *, home: str | Path | None = None) -> dict:
    check_app(app)
    check_id(release_id)
    record_path = _record_path(app, release_id, home)
    if not record_path.exists():
        raise ReleaseError(f"release {release_id} does not exist")

    record_data = json.loads(record_path.read_text(encoding="utf-8"))
    events = _read_events(app, home)
    for event in reversed(events):
        if event["release"] == release_id:
            record_data["status"] = event["status"]
            break
    return record_data


def list_releases(app: str, *, home: str | Path | None = None) -> list[dict]:
    check_app(app)
    records_dir = _records_dir(app, home)
    if not records_dir.exists():
        return []

    releases = []
    for path in records_dir.glob("*.json"):
        release_id = path.stem
        try:
            record_data = get(app, release_id, home=home)
            releases.append(record_data)
        except ReleaseError:
            continue

    releases.sort(key=lambda r: r["id"], reverse=True)
    return releases


def history(app: str, repo: Path, *, limit: int = 30, home: str | Path | None = None) -> list[dict]:
    check_app(app)
    releases = list_releases(app, home=home)
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), "log", "-n", str(limit), "--format=%H%x1f%cI%x1f%s"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            return []
    except (OSError, subprocess.SubprocessError):
        return []

    commits = []
    for line in result.stdout.strip().splitlines():
        if not line:
            continue
        parts = line.split("\x1f")
        if len(parts) != 3:
            continue
        commit_hash, date, subject = parts
        matching_releases = [
            {"id": r["id"], "environment": r["environment"], "status": r["status"]}
            for r in releases
            if commit_hash.startswith(r["commit"]) and len(r["commit"]) >= 7
        ]
        commits.append(
            {
                "commit": commit_hash,
                "short": commit_hash[:7],
                "date": date,
                "subject": subject,
                "releases": matching_releases,
            }
        )
    return commits


def rollback_options(
    app: str, environment: str, *, keep: int = KEEP, home: str | Path | None = None
) -> list[dict]:
    check_app(app)
    if environment not in ENVIRONMENTS:
        raise ReleaseError(f"unknown environment {environment!r}")

    releases = list_releases(app, home=home)
    env_releases = [r for r in releases if r["environment"] == environment]

    # Sort newest first
    env_releases.sort(key=lambda r: r["id"], reverse=True)

    # Filter out failed releases
    candidates = [r for r in env_releases if r["status"] != "failed"]

    # Remove the newest one if its status is "live"
    if candidates and candidates[0]["status"] == "live":
        candidates = candidates[1:]

    # Take at most keep
    candidates = candidates[:keep]

    options = []
    for r in candidates:
        if r["data_snapshot"] is None:
            brings_back = "code only"
        else:
            brings_back = f"code, and data from snapshot {r['data_snapshot']}"
        options.append(
            {
                "id": r["id"],
                "date": r["created_at"],
                "commit": r["commit"],
                "subject": r["subject"],
                "brings_back": brings_back,
            }
        )
    return options