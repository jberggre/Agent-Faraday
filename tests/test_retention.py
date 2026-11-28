"""Retention: narrow pruning of this repo's own artifacts, with a dry run by default."""
from __future__ import annotations

import io
import json
import os
import sqlite3
import stat
import time
from contextlib import redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from faraday_ops import cli, config as config_mod, paths, retention

NOW = 2_200_000_000.0
DAY = 86400.0


def iso(moment: float) -> str:
    return datetime.fromtimestamp(moment, UTC).isoformat()


def naive_iso(moment: float) -> str:
    return datetime.fromtimestamp(moment, UTC).replace(tzinfo=None).isoformat()


def age(path: Path, seconds: float) -> None:
    stamp = NOW - seconds
    os.utime(path, (stamp, stamp))


def make_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as connection:
        connection.executescript(
            "CREATE TABLE runs (id TEXT PRIMARY KEY, status TEXT, updated_at TEXT);"
            "CREATE TABLE run_events (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, "
            "seq INTEGER, kind TEXT, data TEXT, created_at TEXT);"
            "CREATE TABLE approvals (id TEXT PRIMARY KEY, run_id TEXT, status TEXT, "
            "created_at TEXT, payload TEXT NOT NULL DEFAULT '');"
        )


def seed_db(path: Path) -> None:
    old = NOW - 40 * DAY
    recent = NOW - 3600.0
    with sqlite3.connect(path) as connection:
        connection.execute("INSERT INTO runs VALUES (?, ?, ?)", ("old", "succeeded", iso(old)))
        for seq, kind in enumerate(
            ("run.started", "run.delta", "run.done", "run.failed", "run.cancelled", "run.delta"),
            1,
        ):
            connection.execute(
                "INSERT INTO run_events (run_id, seq, kind, data, created_at) VALUES (?, ?, ?, ?, ?)",
                ("old", seq, kind, "{}", iso(old)),
            )
        connection.execute("INSERT INTO runs VALUES (?, ?, ?)", ("recent", "failed", iso(recent)))
        connection.execute(
            "INSERT INTO run_events (run_id, seq, kind, data, created_at) VALUES (?, ?, ?, ?, ?)",
            ("recent", 1, "run.delta", "{}", iso(recent)),
        )
        connection.execute("INSERT INTO runs VALUES (?, ?, ?)", ("live", "running", iso(old)))
        connection.execute(
            "INSERT INTO run_events (run_id, seq, kind, data, created_at) VALUES (?, ?, ?, ?, ?)",
            ("live", 1, "run.delta", "{}", iso(old)),
        )
        for approval_id, run_id, status in (
            ("pending", "old", "pending"),
            ("resolved", "old", "approved"),
            ("live-resolved", "live", "expired"),
        ):
            connection.execute(
                "INSERT INTO approvals (id, run_id, status, created_at) VALUES (?, ?, ?, ?)",
                (approval_id, run_id, status, iso(old)),
            )


def test_windows_use_defaults_for_missing_bad_and_nonpositive_values() -> None:
    assert retention.windows({}) == {
        "run_events": 30,
        "approvals": 30,
        "offload_transcripts": 30,
        "logs": 30,
        "autonomy_journal": 30,
        "other_journals": 90,
        "audit_journal": 365,
    }
    cfg = {
        "retention": {
            "windows_days": {
                "logs": "nonsense",
                "other_journals": 0,
                "audit_journal": -5,
                "run_events": 7,
            }
        }
    }
    windows = retention.windows(cfg)
    assert windows["logs"] == 30
    assert windows["other_journals"] == 90
    assert windows["audit_journal"] == 365
    assert windows["run_events"] == 7
    assert retention.windows({"retention": []})["logs"] == 30


def test_shipped_config_declares_retention_near_reflection() -> None:
    cfg = config_mod.load()
    assert cfg["retention"]["auto"] is True
    assert retention.windows(cfg) == retention.DEFAULTS


def test_prune_run_events_keeps_summaries_live_runs_and_pending_approvals(tmp_path: Path) -> None:
    db = tmp_path / "workbench.db"
    make_db(db)
    seed_db(db)

    report = retention.prune_run_events(db, older_than_days=30, now=NOW, apply=True)

    assert report["errors"] == []
    assert report["removed"] == 3
    assert report["bytes"] > 0
    with sqlite3.connect(db) as connection:
        assert [row[0] for row in connection.execute("SELECT id FROM runs ORDER BY id")] == [
            "live",
            "old",
            "recent",
        ]
        kinds = [row[0] for row in connection.execute("SELECT kind FROM run_events WHERE run_id='old'")]
        assert set(kinds) == {"run.started", "run.done", "run.failed", "run.cancelled"}
        assert connection.execute(
            "SELECT count(*) FROM run_events WHERE run_id IN ('recent', 'live')"
        ).fetchone()[0] == 2
        assert dict(connection.execute("SELECT id, status FROM approvals")) == {
            "pending": "pending",
            "live-resolved": "expired",
        }


def test_prune_run_events_dry_run_reports_without_changing(tmp_path: Path) -> None:
    db = tmp_path / "workbench.db"
    make_db(db)
    seed_db(db)
    before = db.read_bytes()

    report = retention.prune_run_events(db, older_than_days=30, now=NOW, apply=False)

    assert report["removed"] == 3
    assert db.read_bytes() == before


def test_prune_run_events_reports_missing_and_locked_databases(tmp_path: Path) -> None:
    missing = retention.prune_run_events(
        tmp_path / "absent.db", older_than_days=30, now=NOW, apply=True
    )
    assert missing["errors"]

    locked = tmp_path / "locked.db"
    make_db(locked)
    seed_db(locked)
    keeper = sqlite3.connect(locked, isolation_level=None)
    keeper.execute("BEGIN EXCLUSIVE")
    try:
        report = retention.prune_run_events(locked, older_than_days=30, now=NOW, apply=True)
    finally:
        keeper.rollback()
        keeper.close()
    assert report["errors"]


def test_prune_old_files_removes_only_old_regular_files(tmp_path: Path) -> None:
    directory = tmp_path / "logs"
    directory.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    old = directory / "old.json"
    new = directory / "new.json"
    minute = directory / "minute.json"
    for path in (old, new, minute):
        path.write_bytes(b"x" * 10)
    age(old, 40 * DAY)
    age(new, 1 * DAY)
    age(minute, 60.0)
    target = outside / "target.json"
    target.write_bytes(b"y" * 20)
    age(target, 40 * DAY)
    link = directory / "link.json"
    link.symlink_to(target)
    nested = directory / "sub"
    nested.mkdir()
    nested_file = nested / "nested.json"
    nested_file.write_bytes(b"z" * 30)
    age(nested_file, 40 * DAY)
    before = target.read_bytes()

    report = retention.prune_old_files(
        directory, "*.json", older_than_days=30, now=NOW, apply=True
    )

    assert report["errors"] == []
    assert report["removed"] == 1 and report["bytes"] == 10
    assert any("busy" in item for item in report["skipped"])
    assert not old.exists()
    assert new.exists() and minute.exists()
    assert link.is_symlink() and target.read_bytes() == before
    assert nested_file.exists()


def test_prune_old_files_dry_run_reports_without_deleting(tmp_path: Path) -> None:
    old = tmp_path / "old.json"
    old.write_bytes(b"x" * 10)
    age(old, 40 * DAY)

    report = retention.prune_old_files(
        tmp_path, "*.json", older_than_days=30, now=NOW, apply=False
    )

    assert report["removed"] == 1 and report["bytes"] == 10
    assert old.exists()


def test_recent_change_time_protects_a_file_with_an_aged_mtime(tmp_path: Path) -> None:
    path = tmp_path / "aged.json"
    path.write_bytes(b"x" * 10)
    age(path, 40 * DAY)

    report = retention.prune_old_files(
        tmp_path, "*.json", older_than_days=30, now=time.time(), apply=True
    )

    assert path.exists()
    assert any("busy" in item for item in report["skipped"])


def jsonl_fixture(path: Path) -> tuple[bytes, list[bytes], int]:
    old = NOW - 40 * DAY
    removed = [
        json.dumps({"at": iso(old), "text": "old"}, sort_keys=True).encode() + b"\n",
        json.dumps({"ts": old}, sort_keys=True).encode() + b"\n",
        json.dumps({"time": naive_iso(old)}, sort_keys=True).encode() + b"\n",
        json.dumps({"at": "nonsense", "ts": old}, sort_keys=True).encode() + b"\n",
    ]
    kept = [
        json.dumps({"at": iso(NOW - 3600.0), "text": "python 3.12"}, sort_keys=True).encode()
        + b"\n",
        b"not json at all\n",
        b'{"kind": "no timestamp"}\n',
    ]
    return b"".join(removed + kept), kept, len(removed)


def test_prune_jsonl_drops_old_records_and_keeps_every_other_byte(tmp_path: Path) -> None:
    path = tmp_path / "autonomy.jsonl"
    raw, kept, removed_count = jsonl_fixture(path)
    path.write_bytes(raw)
    path.chmod(0o640)

    report = retention.prune_jsonl(path, older_than_days=30, now=NOW, apply=True)

    assert report["errors"] == []
    assert report["examined"] == 7
    assert report["removed"] == removed_count
    assert report["bytes"] == len(raw) - len(b"".join(kept))
    assert path.read_bytes() == b"".join(kept)
    assert any(b"python 3.12" in line for line in kept)
    assert stat.S_IMODE(path.stat().st_mode) == 0o640


def test_prune_jsonl_dry_run_is_byte_identical(tmp_path: Path) -> None:
    path = tmp_path / "autonomy.jsonl"
    raw, _, removed_count = jsonl_fixture(path)
    path.write_bytes(raw)

    report = retention.prune_jsonl(path, older_than_days=30, now=NOW, apply=False)

    assert report["removed"] == removed_count
    assert path.read_bytes() == raw


def test_prune_jsonl_skips_a_recently_modified_journal(tmp_path: Path) -> None:
    path = tmp_path / "autonomy.jsonl"
    raw, _, _ = jsonl_fixture(path)
    path.write_bytes(raw)
    age(path, 60.0)

    report = retention.prune_jsonl(path, older_than_days=0, now=NOW, apply=True)

    assert any("busy" in item for item in report["skipped"])
    assert path.read_bytes() == raw


def test_prune_jsonl_skips_when_the_file_changes_during_the_rewrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "autonomy.jsonl"
    raw, _, _ = jsonl_fixture(path)
    path.write_bytes(raw)
    age(path, 40 * DAY)
    real_stat = retention._stat
    calls: list[int] = []

    def changing_stat(candidate: Path):
        result = real_stat(candidate)
        calls.append(1)
        if len(calls) == 2:
            return SimpleNamespace(
                st_size=result.st_size + 1,
                st_mtime=result.st_mtime + 1,
                st_ctime=result.st_ctime,
                st_mode=result.st_mode,
            )
        return result

    monkeypatch.setattr(retention, "_stat", changing_stat)
    report = retention.prune_jsonl(path, older_than_days=30, now=NOW, apply=True)

    assert any("busy" in item for item in report["skipped"])
    assert path.read_bytes() == raw


def test_prune_jsonl_reports_a_failed_replace_without_losing_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "autonomy.jsonl"
    raw, _, _ = jsonl_fixture(path)
    path.write_bytes(raw)
    age(path, 40 * DAY)

    def refuse_replace(source: Path, target: Path) -> None:
        raise OSError("busy device")

    monkeypatch.setattr(retention.os, "replace", refuse_replace)
    report = retention.prune_jsonl(path, older_than_days=30, now=NOW, apply=True)

    assert report["errors"]
    assert path.read_bytes() == raw
    assert not list(tmp_path.glob("*.tmp"))


def test_prune_jsonl_missing_file_is_not_an_error(tmp_path: Path) -> None:
    report = retention.prune_jsonl(
        tmp_path / "absent.jsonl", older_than_days=30, now=NOW, apply=True
    )
    assert report["removed"] == 0 and report["errors"] == []


def seed_faraday(tmp_path: Path) -> tuple[dict, dict]:
    data = config_mod.data_dir({})
    home = paths.home()
    data.mkdir(parents=True, exist_ok=True)
    (data / "logs" / "offload").mkdir(parents=True, exist_ok=True)
    (home / "logs").mkdir(parents=True, exist_ok=True)
    db = paths.workbench_db()
    make_db(db)
    seed_db(db)

    offload_old = data / "logs" / "offload" / "old.json"
    offload_recent = data / "logs" / "offload" / "recent.json"
    for path in (offload_old, offload_recent):
        path.write_text("{}", encoding="utf-8")
    age(offload_old, 40 * DAY)
    age(offload_recent, 12 * 3600.0)

    rotated = data / "logs" / "watchdog.log.1"
    rotated_gz = home / "logs" / "watchdog.log.2.gz"
    fresh_rotated = data / "logs" / "watchdog.log.3"
    live_log = data / "logs" / "watchdog.log"
    other_log = home / "logs" / "other.txt"
    for path in (rotated, rotated_gz, fresh_rotated, live_log, other_log):
        path.write_text("log line\n", encoding="utf-8")
        age(path, 12 * 3600.0 if path is fresh_rotated else 40 * DAY)

    autonomy = data / "autonomy.jsonl"
    autonomy.write_bytes(
        json.dumps({"at": iso(NOW - 40 * DAY)}, sort_keys=True).encode()
        + b"\n"
        + json.dumps({"at": iso(NOW - 3600.0)}, sort_keys=True).encode()
        + b"\n"
    )
    age(autonomy, 3600.0)
    self_build = data / "logs" / "self_build.jsonl"
    self_build.write_bytes(
        b"".join(
            json.dumps({"at": iso(NOW - days * DAY)}, sort_keys=True).encode() + b"\n"
            for days in (100, 300)
        )
    )
    age(self_build, 3600.0)
    conductor = home / "logs" / "conductor.jsonl"
    conductor.write_bytes(
        b"".join(
            json.dumps({"at": iso(NOW - days * DAY)}, sort_keys=True).encode() + b"\n"
            for days in (100, 300)
        )
    )
    age(conductor, 3600.0)
    audit = home / "logs" / "control-audit.jsonl"
    audit.write_bytes(
        b"".join(
            json.dumps({"at": iso(NOW - days * DAY)}, sort_keys=True).encode() + b"\n"
            for days in (100, 400)
        )
    )
    age(audit, 3600.0)

    sessions = paths.sessions_dir()
    sessions.mkdir(parents=True, exist_ok=True)
    conversation = sessions / "conversation.json"
    conversation.write_bytes(b"a conversation\n")
    age(conversation, 40 * DAY)
    knowledge = data / "faraday.db"
    knowledge.write_bytes(b"knowledge database\n")
    age(knowledge, 40 * DAY)
    backup = data / "backups" / "snapshot.zip"
    backup.parent.mkdir(parents=True, exist_ok=True)
    backup.write_bytes(b"backup\n")
    age(backup, 40 * DAY)

    cfg = {
        "retention": {
            "auto": True,
            "windows_days": {
                "run_events": "ignored",
                "offload_transcripts": 1,
                "logs": "nonsense",
                "other_journals": 200,
                "audit_journal": -1,
            },
        }
    }
    watched = {
        "offload_old": offload_old,
        "offload_recent": offload_recent,
        "rotated": rotated,
        "rotated_gz": rotated_gz,
        "fresh_rotated": fresh_rotated,
        "live_log": live_log,
        "other_log": other_log,
        "autonomy": autonomy,
        "self_build": self_build,
        "conductor": conductor,
        "audit": audit,
        "conversation": conversation,
        "knowledge": knowledge,
        "backup": backup,
        "db": db,
        "summary": data / "logs" / "retention.jsonl",
    }
    return cfg, watched


def test_run_dry_run_changes_nothing_but_reports(tmp_path: Path) -> None:
    cfg, watched = seed_faraday(tmp_path)
    originals = {key: path.read_bytes() for key, path in watched.items() if path.is_file()}

    report = retention.run(cfg, now=NOW, apply=False)

    assert report["applied"] is False and report["ok"] is True
    assert report["categories"]["offload_transcripts"]["removed"] == 1
    for key, raw in originals.items():
        assert watched[key].read_bytes() == raw, key


def test_run_prunes_only_faraday_places_and_journals_the_summary(tmp_path: Path) -> None:
    cfg, watched = seed_faraday(tmp_path)

    report = retention.run(cfg, now=NOW, apply=True)

    assert report["applied"] is True and report["ok"] is True
    assert set(report["categories"]) == set(retention.DEFAULTS)
    for category in report["categories"].values():
        assert {"examined", "removed", "bytes", "skipped", "errors"} <= set(category)
        assert category["errors"] == []
    assert report["categories"]["offload_transcripts"]["removed"] == 1
    assert report["categories"]["logs"]["removed"] == 2
    assert report["categories"]["autonomy_journal"]["removed"] == 1
    assert report["categories"]["other_journals"]["removed"] == 2
    assert report["categories"]["audit_journal"]["removed"] == 1

    assert not watched["offload_old"].exists()
    assert watched["offload_recent"].exists()
    assert not watched["rotated"].exists()
    assert not watched["rotated_gz"].exists()
    assert watched["fresh_rotated"].exists()
    assert watched["live_log"].exists() and watched["other_log"].exists()
    assert watched["autonomy"].read_bytes().count(b"\n") == 1
    assert watched["self_build"].read_bytes().count(b"\n") == 1
    assert watched["conductor"].read_bytes().count(b"\n") == 1
    assert watched["audit"].read_bytes().count(b"\n") == 1
    for key in ("conversation", "knowledge", "backup"):
        assert watched[key].exists(), key

    lines = watched["summary"].read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    summary = json.loads(lines[0])
    assert summary["applied"] is True
    assert summary["categories"]["offload_transcripts"]["removed"] == 1
    assert summary["categories"]["audit_journal"]["bytes"] >= 0

    with sqlite3.connect(watched["db"]) as connection:
        assert connection.execute("SELECT count(*) FROM runs").fetchone()[0] == 3
        assert connection.execute("SELECT count(*) FROM run_events WHERE kind='run.delta'").fetchone()[0] == 2


def _retention(*argv: str) -> tuple[int, dict]:
    out = io.StringIO()
    with redirect_stdout(out):
        code = cli.main(["retention", *argv])
    return code, json.loads(out.getvalue())


def test_cli_dry_run_changes_nothing_and_apply_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(retention.time, "time", lambda: NOW)
    _, watched = seed_faraday(tmp_path)

    code, payload = _retention()

    assert code == 0 and payload["applied"] is False and payload["ok"] is True
    with sqlite3.connect(watched["db"]) as connection:
        assert connection.execute("SELECT count(*) FROM run_events WHERE kind='run.delta'").fetchone()[0] == 4
    assert watched["offload_old"].exists()

    code, payload = _retention("--apply")

    assert code == 0 and payload["applied"] is True and payload["ok"] is True
    with sqlite3.connect(watched["db"]) as connection:
        assert connection.execute("SELECT count(*) FROM run_events WHERE kind='run.delta'").fetchone()[0] == 2
    assert not watched["offload_old"].exists()


def test_cli_exits_one_when_a_category_reports_an_error(tmp_path: Path) -> None:
    code, payload = _retention()

    assert code == 1 and payload["ok"] is False
    assert payload["categories"]["run_events"]["errors"]
