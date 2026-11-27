"""Snapshot integrity and retention for the single-file database."""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from faraday_ops.backup import (
    BackupError,
    create_state_snapshot,
    drill_state_snapshot,
    latest_state_snapshot,
    prune,
    prune_state,
    snapshot,
    snapshots,
    state_snapshots,
    verify,
    verify_state_snapshot,
)


def make_db(path: Path, rows: int = 3) -> Path:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
    conn.executemany("INSERT INTO notes (body) VALUES (?)", [(f"note {i}",) for i in range(rows)])
    conn.commit()
    conn.close()
    return path


def test_snapshot_copies_rows_and_verifies(tmp_path: Path):
    db = make_db(tmp_path / "knowledge.db")
    target = snapshot(db, tmp_path / "backups", now=datetime(2026, 11, 16, 3, 0, tzinfo=UTC))

    assert target.exists()
    assert target.name == "knowledge-20261116T030000.db"
    assert verify(target) is True

    with sqlite3.connect(target) as conn:
        assert conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0] == 3


def test_snapshot_file_and_directory_are_private(tmp_path: Path):
    db = make_db(tmp_path / "knowledge.db")
    target = snapshot(db, tmp_path / "backups")

    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700


def test_a_failed_snapshot_leaves_no_partial_copy(tmp_path: Path):
    junk = tmp_path / "knowledge.db"
    junk.write_bytes(b"this is not a sqlite database" * 10)

    with pytest.raises(BackupError, match="snapshot failed"):
        snapshot(junk, tmp_path / "backups")
    assert list((tmp_path / "backups").glob("knowledge-*.db")) == []


def test_missing_database_is_reported(tmp_path: Path):
    with pytest.raises(BackupError, match="not found"):
        snapshot(tmp_path / "absent.db", tmp_path / "backups")


def test_duplicate_snapshot_is_refused(tmp_path: Path):
    db = make_db(tmp_path / "knowledge.db")
    moment = datetime(2026, 11, 16, 3, 0, tzinfo=UTC)
    snapshot(db, tmp_path / "backups", now=moment)
    with pytest.raises(BackupError, match="already exists"):
        snapshot(db, tmp_path / "backups", now=moment)


def test_retention_keeps_the_newest(tmp_path: Path):
    db = make_db(tmp_path / "knowledge.db")
    dest = tmp_path / "backups"
    start = datetime(2026, 11, 1, 3, 0, tzinfo=UTC)
    for day in range(4):
        snapshot(db, dest, keep=2, now=start + timedelta(days=day))

    kept = snapshots(dest)
    assert len(kept) == 2
    assert kept[0].name == "knowledge-20261104T030000.db"  # newest survives
    assert kept[1].name == "knowledge-20261103T030000.db"


def test_prune_never_deletes_the_newest(tmp_path: Path):
    dest = tmp_path / "backups"
    dest.mkdir()
    only = dest / "knowledge-20261101T030000.db"
    only.write_bytes(b"")
    assert prune(dest, keep=1) == []
    assert only.exists()


def test_verify_rejects_a_non_database(tmp_path: Path):
    junk = tmp_path / "knowledge-20261101T030000.db"
    junk.write_bytes(b"not a database at all" * 10)
    assert verify(junk) is False


def test_snapshots_of_missing_dir_is_empty(tmp_path: Path):
    assert snapshots(tmp_path / "nope") == []


# -- the full state snapshot is the restorable unit -------------------------
def make_state(tmp_path: Path) -> tuple[Path, Path, Path]:
    data = tmp_path / "data"
    config = tmp_path / "config"
    data.mkdir()
    config.mkdir()
    make_db(data / "knowledge.db", rows=4)
    (data / "autonomy.jsonl").write_text('{"event": "started"}\n', encoding="utf-8")
    (data / "daemon_state.json").write_text('{"running": true}\n', encoding="utf-8")
    logs = data / "logs"
    logs.mkdir()
    (logs / "conductor.jsonl").write_text('{"task": "one"}\n', encoding="utf-8")
    (data / "backups").mkdir()
    (data / "backups" / "old.db").write_bytes(b"must not be copied recursively")
    (config / "config.yaml").write_text("workspace: .\n", encoding="utf-8")
    (config / "local.yaml").write_text("secret: do not copy\n", encoding="utf-8")
    (config / "secrets.yaml").write_text("token: do not copy\n", encoding="utf-8")
    return data, config, make_db(tmp_path / "workbench.db", rows=2)


def test_state_snapshot_is_restorable_and_verifies(tmp_path: Path):
    data, config, workbench = make_state(tmp_path)
    target = create_state_snapshot(
        data,
        config,
        data / "backups",
        now=datetime(2026, 11, 25, 3, 15, tzinfo=UTC),
        extra_databases=[workbench],
    )

    assert target.path.name == "state-20261125T031500"
    assert target.files == 6
    assert target.bytes > 0
    result = verify_state_snapshot(target.path)
    assert result["ok"] is True, result["errors"]
    assert result["files"] == 6

    with sqlite3.connect(target.path / "databases" / "knowledge.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0] == 4
    assert (target.path / "databases" / "workbench.db").is_file()
    assert (target.path / "journals" / "logs" / "conductor.jsonl").is_file()
    assert (target.path / "state" / "daemon_state.json").is_file()
    assert (target.path / "config" / "config.yaml").is_file()
    assert not (target.path / "config" / "local.yaml").exists()
    assert not (target.path / "config" / "secrets.yaml").exists()
    assert not (target.path / "databases" / "old.db").exists()
    assert (target.path / "manifest.json").is_file()
    assert (target.path / "SHA256SUMS").is_file()
    assert (target.path / "RESTORE.txt").is_file()


def test_state_snapshot_carries_harness_sessions_and_goals(tmp_path: Path):
    data, config, _ = make_state(tmp_path)
    home = tmp_path / "home"
    sessions = home / "sessions"
    sessions.mkdir(parents=True)
    session = sessions / "fs-abc123.json"
    session.write_text('{"turns": []}\n', encoding="utf-8")
    daemons = home / "daemons.json"
    daemons.write_text('{"daemons": []}\n', encoding="utf-8")
    goals = tmp_path / "FARADAY-GOALS.md"
    goals.write_text("## Company\n", encoding="utf-8")

    target = create_state_snapshot(
        data,
        config,
        data / "backups",
        extra_files=[
            (session, "sessions/fs-abc123.json"),
            (daemons, "harness/daemons.json"),
            (goals, "goals/FARADAY-GOALS.md"),
        ],
    )

    assert target.files == 8
    assert (target.path / "sessions" / "fs-abc123.json").read_text(encoding="utf-8") == (
        '{"turns": []}\n'
    )
    assert (target.path / "harness" / "daemons.json").is_file()
    assert (target.path / "goals" / "FARADAY-GOALS.md").is_file()
    assert verify_state_snapshot(target.path)["ok"] is True


def test_state_snapshot_refuses_an_escaping_extra_path(tmp_path: Path):
    data, config, _ = make_state(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("must not be copied\n", encoding="utf-8")

    with pytest.raises(BackupError, match="unsafe"):
        create_state_snapshot(
            data,
            config,
            data / "backups",
            extra_files=[(outside, "../outside.txt")],
        )
    assert not (data / "backups" / "../outside.txt").exists()


def make_full_snapshot(tmp_path: Path):
    """A snapshot with every restorable part, not just the databases."""
    data, config, workbench = make_state(tmp_path)
    home = tmp_path / "home"
    sessions = home / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "fs-abc123.json").write_text(
        json.dumps({"id": "fs-abc123", "format": 1, "transcript": []}),
        encoding="utf-8",
    )
    (home / "daemons.json").write_text(
        json.dumps({"schema_version": 1, "daemons": [{"name": "daemon"}]}),
        encoding="utf-8",
    )
    goals = tmp_path / "FARADAY-GOALS.md"
    goals.write_text(
        "## Company\n- metric: skus_below_margin_floor\n- target: 0\n- source: margins\n",
        encoding="utf-8",
    )
    return create_state_snapshot(
        data,
        config,
        data / "backups",
        now=datetime(2026, 11, 25, 3, 15, tzinfo=UTC),
        extra_databases=[workbench],
        extra_files=[
            (sessions / "fs-abc123.json", "sessions/fs-abc123.json"),
            (home / "daemons.json", "harness/daemons.json"),
            (goals, "goals/FARADAY-GOALS.md"),
        ],
    )


def test_drill_restores_every_part_and_cleans_up(tmp_path: Path):
    target = make_full_snapshot(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()

    result = drill_state_snapshot(target.path, stage_parent=staging)

    assert result["ok"] is True, result["errors"]
    assert result["files"] == 9
    assert {item["name"] for item in result["databases"]} == {
        "knowledge.db",
        "workbench.db",
    }
    assert all(item["tables"] >= 1 for item in result["databases"])
    assert all(item["data_read"] is True for item in result["databases"])
    assert result["sessions"]["count"] == 1
    assert result["daemons"] == {"present": True, "count": 1}
    assert result["goals"]["present"] is True
    assert result["goals"]["count"] == 1
    assert result["staging_cleaned"] is True
    assert list(staging.iterdir()) == []


def test_drill_refuses_a_tampered_snapshot_before_staging(tmp_path: Path):
    target = make_full_snapshot(tmp_path)
    (target.path / "journals" / "autonomy.jsonl").write_text(
        '{"event": "tampered"}\n', encoding="utf-8"
    )
    staging = tmp_path / "staging"
    staging.mkdir()

    result = drill_state_snapshot(target.path, stage_parent=staging)

    assert result["ok"] is False
    assert any("source snapshot failed verification" in item for item in result["errors"])
    assert result["staging_cleaned"] is True
    assert list(staging.iterdir()) == []


def test_drill_refuses_a_truncated_copy_and_cleans_up(tmp_path: Path):
    target = make_full_snapshot(tmp_path)
    broken = tmp_path / "broken"
    shutil.copytree(target.path, broken)
    (broken / "databases" / "knowledge.db").write_bytes(b"")
    staging = tmp_path / "staging"
    staging.mkdir()

    result = drill_state_snapshot(broken, stage_parent=staging)

    assert result["ok"] is False
    assert any("source snapshot failed verification" in item for item in result["errors"])
    assert result["staging_cleaned"] is True
    assert list(staging.iterdir()) == []


def test_drill_cleans_up_when_a_staged_database_cannot_be_read(tmp_path: Path, monkeypatch):
    target = make_full_snapshot(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()

    def boom(path: Path):
        raise BackupError(f"cannot read staged {path.name}")

    monkeypatch.setattr("faraday_ops.backup._inspect_database", boom)
    result = drill_state_snapshot(target.path, stage_parent=staging)

    assert result["ok"] is False
    assert any("cannot read staged knowledge.db" in item for item in result["errors"])
    assert result["staging_cleaned"] is True
    assert list(staging.iterdir()) == []


def test_state_verification_names_tampering(tmp_path: Path):
    data, config, _ = make_state(tmp_path)
    target = create_state_snapshot(data, config, data / "backups")
    journal = target.path / "journals" / "autonomy.jsonl"
    journal.write_text('{"event": "tampered"}\n', encoding="utf-8")

    result = verify_state_snapshot(target.path)
    assert result["ok"] is False
    assert any("checksum changed: journals/autonomy.jsonl" in item for item in result["errors"])


def test_state_verification_rejects_an_unlisted_file(tmp_path: Path):
    data, config, _ = make_state(tmp_path)
    target = create_state_snapshot(data, config, data / "backups")
    (target.path / "injected.txt").write_text("not in the manifest\n", encoding="utf-8")

    result = verify_state_snapshot(target.path)
    assert result["ok"] is False
    assert "unlisted file: injected.txt" in result["errors"]


def test_state_retention_keeps_the_newest(tmp_path: Path):
    data, config, _ = make_state(tmp_path)
    start = datetime(2026, 11, 1, 3, 15, tzinfo=UTC)
    for day in range(4):
        create_state_snapshot(
            data,
            config,
            data / "backups",
            keep=2,
            now=start + timedelta(days=day),
        )

    kept = state_snapshots(data / "backups")
    assert [item.name for item in kept] == [
        "state-20261104T031500",
        "state-20261103T031500",
    ]
    assert latest_state_snapshot(data / "backups") == kept[0]
    assert prune_state(data / "backups", keep=2) == []


def test_offsite_hook_runs_after_the_local_snapshot_is_verified(tmp_path: Path):
    data, config, _ = make_state(tmp_path)
    seen: list[Path] = []
    target = create_state_snapshot(
        data,
        config,
        data / "backups",
        offsite_hook=seen.append,
    )
    assert seen == [target.path]


def test_cli_state_backup_and_verify(monkeypatch, tmp_path: Path, capsys):
    from faraday_ops import cli

    data, _, _ = make_state(tmp_path)
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data))
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    assert (
        cli.cmd_backup(
            {},
            argparse.Namespace(path=None, keep=3, state=True, verify=None),
        )
        == 0
    )
    created = state_snapshots(data / "backups")
    assert len(created) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is True

    assert (
        cli.cmd_backup(
            {},
            argparse.Namespace(path=None, keep=3, state=False, verify="latest"),
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_cli_drill_reads_the_latest_snapshot(monkeypatch, tmp_path: Path, capsys):
    from faraday_ops import cli

    target = make_full_snapshot(tmp_path)
    data = target.path.parent.parent
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data))

    code = cli.cmd_backup(
        {},
        argparse.Namespace(path=None, keep=3, state=False, verify=None, drill="latest"),
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["ok"] is True, payload["errors"]
    assert payload["staging_cleaned"] is True


def test_cli_state_backup_includes_harness_sessions_and_goals(
    monkeypatch, tmp_path: Path, capsys
):
    from faraday_ops import cli

    data, _, _ = make_state(tmp_path)
    home = tmp_path / "home"
    sessions = home / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "fs-live.json").write_text('{"turns": []}\n', encoding="utf-8")
    (home / "daemons.json").write_text('{"daemons": []}\n', encoding="utf-8")
    goals = tmp_path / "FARADAY-GOALS.md"
    goals.write_text("## Company\n", encoding="utf-8")
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data))
    monkeypatch.setenv("FARADAY_HOME", str(home))

    assert (
        cli.cmd_backup(
            {"daemon": {"goals_file": str(goals)}},
            argparse.Namespace(path=None, keep=3, state=True, verify=None),
        )
        == 0
    )
    snapshot_dir = state_snapshots(data / "backups")[0]
    assert (snapshot_dir / "sessions" / "fs-live.json").is_file()
    assert (snapshot_dir / "harness" / "daemons.json").is_file()
    assert (snapshot_dir / "goals" / "FARADAY-GOALS.md").is_file()
    assert json.loads(capsys.readouterr().out)["ok"] is True


# -- the CLI must resolve the same database as every other command ----------
def test_cli_backup_honours_faraday_db(monkeypatch, tmp_path: Path):
    from faraday_ops import cli

    db = make_db(tmp_path / "alt.db")
    monkeypatch.setenv("FARADAY_DB", str(db))
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))

    assert cli.cmd_backup({}, argparse.Namespace(path=None, keep=3)) == 0
    assert snapshots(tmp_path / "data" / "backups", prefix="alt")


def test_cli_backup_takes_an_explicit_path(monkeypatch, tmp_path: Path):
    from faraday_ops import cli

    monkeypatch.delenv("FARADAY_DB", raising=False)
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    db = make_db(tmp_path / "chosen.db")

    assert cli.cmd_backup({}, argparse.Namespace(path=str(db), keep=3)) == 0
    assert snapshots(tmp_path / "data" / "backups", prefix="chosen")


def test_state_snapshot_carries_gateway_sessions(tmp_path: Path):
    data = tmp_path / "data"
    sessions = data / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "tg-7.json").write_text('{"chat_id": 7, "messages": []}', encoding="utf-8")
    (data / "telegram_gateway_state.json").write_text('{"offset": 2}', encoding="utf-8")
    config = tmp_path / "config"
    config.mkdir()
    (config / "config.yaml").write_text("daemon: {}\n", encoding="utf-8")

    target = create_state_snapshot(data, config, tmp_path / "backups")

    copied = target.path / "sessions" / "tg-7.json"
    assert copied.is_file()
    assert '"chat_id": 7' in copied.read_text(encoding="utf-8")
