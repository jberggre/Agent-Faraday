"""Publish a site to this machine by switching a link, and roll it back in seconds.

Each release's exact files live in ``paths.home(home) / "releases" / <app> /
"artifacts" / <id>/``.  ``.../<app>/current`` is a symbolic link to one of
them.  Publishing copies the files, records the release, and switches the link
atomically.  A rollback is a link switch, not a rebuild.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from . import paths as paths_mod
from . import releases as releases_mod


class PublishError(RuntimeError):
    """The publish, stage, activate, rollback or prune operation failed."""


def _app_dir(app: str, home: str | Path | None) -> Path:
    return paths_mod.home(home) / "releases" / releases_mod.check_app(app)


def _artifacts_dir(app: str, home: str | Path | None) -> Path:
    return _app_dir(app, home) / "artifacts"


def _current_link(app: str, home: str | Path | None) -> Path:
    return _app_dir(app, home) / "current"


def _check_no_symlinks(folder: Path) -> None:
    """Raise PublishError if any symbolic link exists under folder."""
    for root, dirs, files in os.walk(folder, followlinks=False):
        for name in dirs + files:
            path = Path(root) / name
            if path.is_symlink():
                rel = path.relative_to(folder).as_posix()
                raise PublishError(f"symbolic links are not published: {rel}")


def files_digest(folder: Path) -> str:
    """sha256 hex of all regular files under folder, in sorted relative path order.

    Each file contributes: its relative POSIX path as UTF-8 bytes, a NUL byte,
    the file's bytes, and a NUL byte.  A symbolic link anywhere raises
    PublishError.
    """
    folder = Path(folder)
    if not folder.is_dir():
        raise PublishError(f"source folder does not exist: {folder}")

    _check_no_symlinks(folder)

    entries: list[tuple[str, Path]] = []
    for root, dirs, files in os.walk(folder, followlinks=False):
        for name in files:
            path = Path(root) / name
            if path.is_file() and not path.is_symlink():
                rel = path.relative_to(folder).as_posix()
                entries.append((rel, path))

    entries.sort(key=lambda t: t[0])

    h = hashlib.sha256()
    for rel, path in entries:
        h.update(rel.encode("utf-8"))
        h.update(b"\x00")
        h.update(path.read_bytes())
        h.update(b"\x00")
    return h.hexdigest()


def stage(app: str, source: Path, release_id: str, *, home: str | Path | None = None) -> Path:
    """Copy source into artifacts/<release_id> atomically.

    Refuses a source with a symbolic link and an existing destination.
    Copies into a temporary directory first, then renames it.
    """
    releases_mod.check_id(release_id)
    source = Path(source)
    if not source.is_dir():
        raise PublishError(f"source folder does not exist: {source}")

    _check_no_symlinks(source)

    artifacts = _artifacts_dir(app, home)
    artifacts.mkdir(parents=True, exist_ok=True)
    dest = artifacts / release_id
    if dest.exists():
        raise PublishError(f"release {release_id} already exists")

    tmp = artifacts / f".{release_id}.tmp"
    if tmp.exists():
        shutil.rmtree(tmp)

    shutil.copytree(source, tmp, symlinks=False)
    tmp.rename(dest)

    return dest


def current(app: str, *, home: str | Path | None = None) -> str | None:
    """The release id the current link points at, or None."""
    link = _current_link(app, home)
    if not link.is_symlink():
        return None
    target = link.resolve()
    # The target is artifacts/<id>; extract the id.
    return target.name


def activate(app: str, release_id: str, *, home: str | Path | None = None) -> str | None:
    """Switch the current link to release_id atomically.

    Returns the previous release id or None.
    """
    releases_mod.check_id(release_id)
    artifacts = _artifacts_dir(app, home)
    dest = artifacts / release_id
    if not dest.is_dir():
        raise PublishError(f"release {release_id} does not exist")

    link = _current_link(app, home)
    previous = current(app, home=home)

    # Create a temporary link, then atomically replace.
    tmp_link = link.parent / "current.new"
    if tmp_link.is_symlink() or tmp_link.exists():
        tmp_link.unlink()

    # The link target is relative: artifacts/<id>
    tmp_link.symlink_to(Path("artifacts") / release_id)
    os.replace(tmp_link, link)

    return previous


def publish(
    app: str,
    source: Path,
    *,
    environment: str,
    commit: str = "",
    branch: str = "",
    subject: str = "",
    url: str = "",
    made_by: str = "owner",
    unit: str | None = None,
    approved: bool = False,
    runner=subprocess.run,
    home: str | Path | None = None,
    now: datetime | None = None,
) -> dict:
    """Publish a site: digest, stage, record, activate, optionally restart unit.

    Raises PublishError on failure.  Returns the release record.
    """
    releases_mod.check_app(app)
    if environment not in releases_mod.ENVIRONMENTS:
        raise PublishError(f"unknown environment {environment!r}")
    if environment == "production" and not approved:
        raise PublishError("publishing to production needs the owner's yes")

    source = Path(source)
    digest = files_digest(source)
    release_id = releases_mod.new_id(digest, now)

    # Stage the files.
    stage(app, source, release_id, home=home)

    # Record the release.
    releases_mod.record(
        app,
        release_id=release_id,
        environment=environment,
        target="this-machine",
        commit=commit,
        branch=branch,
        subject=subject,
        files_digest=digest,
        url=url,
        made_by=made_by,
        status="live",
        home=home,
    )

    # Activate the new release.
    previous = activate(app, release_id, home=home)

    # Mark the previous release as superseded.
    if previous:
        releases_mod.set_status(app, previous, "superseded", home=home)

    # Optionally restart the unit.
    if unit:
        result = runner(
            ["systemctl", "--user", "restart", unit],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            # Roll back the link.
            if previous:
                activate(app, previous, home=home)
            else:
                link = _current_link(app, home)
                if link.is_symlink():
                    link.unlink()
            releases_mod.set_status(app, release_id, "failed", note=result.stderr, home=home)
            if previous:
                releases_mod.set_status(app, previous, "live", home=home)
            raise PublishError(f"unit {unit} failed to restart: {result.stderr}")

    return releases_mod.get(app, release_id, home=home)


def rollback(
    app: str,
    *,
    to: str | None = None,
    unit: str | None = None,
    runner=subprocess.run,
    home: str | Path | None = None,
) -> dict:
    """Roll back to a previous release.

    With no `to`, pick the newest release older than the current one, in the
    same environment, whose status is not "failed" and whose artifact folder
    still exists.  Returns {"from": old, "to": target}.
    """
    releases_mod.check_app(app)
    old = current(app, home=home)
    if not old:
        raise PublishError("no current release to roll back from")

    if to:
        releases_mod.check_id(to)
        target = to
    else:
        # Find the newest release older than the current one.
        all_releases = releases_mod.list_releases(app, home=home)
        # Filter to the same environment as the current release.
        current_record = releases_mod.get(app, old, home=home)
        env = current_record["environment"]
        candidates = [
            r for r in all_releases
            if r["id"] != old
            and r["environment"] == env
            and r["status"] != "failed"
            and (_artifacts_dir(app, home) / r["id"]).is_dir()
        ]
        if not candidates:
            raise PublishError("nothing to roll back to")
        # Sort newest first and take the first.
        candidates.sort(key=lambda r: r["id"], reverse=True)
        target = candidates[0]["id"]

    # Activate the target.
    activate(app, target, home=home)

    # Mark the old release as rolled_back and the target as live.
    releases_mod.set_status(app, old, "rolled_back", home=home)
    releases_mod.set_status(app, target, "live", home=home)

    # Optionally restart the unit.
    if unit:
        result = runner(
            ["systemctl", "--user", "restart", unit],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise PublishError(f"unit {unit} failed to restart: {result.stderr}")

    return {"from": old, "to": target}


def prune(app: str, *, keep: int = 10, home: str | Path | None = None) -> list[str]:
    """Remove artifact folders beyond the newest `keep`, never the current one.

    Returns the removed ids.
    """
    releases_mod.check_app(app)
    artifacts = _artifacts_dir(app, home)
    if not artifacts.is_dir():
        return []

    cur = current(app, home=home)
    all_releases = releases_mod.list_releases(app, home=home)
    # Sort newest first.
    all_releases.sort(key=lambda r: r["id"], reverse=True)

    removed: list[str] = []
    # Keep the newest `keep` releases, but never remove the current one.
    for record in all_releases[keep:]:
        release_id = record["id"]
        if release_id == cur:
            continue
        artifact_path = artifacts / release_id
        if artifact_path.is_dir():
            shutil.rmtree(artifact_path)
            removed.append(release_id)
            releases_mod.set_status(app, release_id, record["status"], note="artifact pruned", home=home)

    return removed