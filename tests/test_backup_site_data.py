"""The state snapshot also holds the site's database and uploads, and nothing outside its folder."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from faraday_ops import backup, cli


def _site(tmp_path: Path) -> tuple[Path, dict]:
    site = tmp_path / "site"
    (site / "data").mkdir(parents=True)
    (site / "uploads").mkdir()
    with sqlite3.connect(site / "data" / "site.db") as db:
        db.execute("CREATE TABLE entries (id INTEGER PRIMARY KEY, who TEXT)")
        db.execute("INSERT INTO entries (who) VALUES ('someone')")
    (site / "uploads" / "upload.jpg").write_bytes(b"jpeg-bytes")
    cfg = {
        "operator": {"site": {"cwd": str(site)}},
        "backup": {"site_databases": ["data/site.db", "data/missing.db", "../escape.db"], "site_dirs": ["uploads", "../elsewhere"]},
    }
    return site, cfg


def test_the_site_database_and_uploads_are_named_and_confined(tmp_path: Path) -> None:
    site, cfg = _site(tmp_path)
    secret = tmp_path / "secret.txt"
    secret.write_text("outside")
    (site / "uploads" / "link.txt").symlink_to(secret)
    databases, files = cli._site_backup(cfg)
    assert databases == [(site / "data" / "site.db").resolve()]
    assert [relative for _path, relative in files] == ["site/uploads/upload.jpg"]  # symlink out is skipped


def test_nothing_is_named_when_no_site_is_configured() -> None:
    assert cli._site_backup({}) == ([], [])
    assert cli._site_backup({"operator": {"site": {"cwd": ""}}}) == ([], [])


def test_a_state_snapshot_restores_the_rows_and_the_uploads(tmp_path: Path) -> None:
    site, cfg = _site(tmp_path)
    data, config = tmp_path / "data", tmp_path / "config"
    data.mkdir()
    config.mkdir()
    databases, files = cli._site_backup(cfg)
    snap = backup.create_state_snapshot(data, config, tmp_path / "backups", extra_databases=databases, extra_files=files)
    assert backup.verify_state_snapshot(snap.path)["ok"]
    restored = sqlite3.connect(snap.path / "databases" / "site.db").execute("SELECT who FROM entries").fetchall()
    assert restored == [("someone",)]
    assert (snap.path / "site" / "uploads" / "upload.jpg").read_bytes() == b"jpeg-bytes"
    assert "site/" in (snap.path / "RESTORE.txt").read_text()
