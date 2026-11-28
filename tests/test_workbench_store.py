import json
import os
import sqlite3
import stat

import pytest

from faraday_ops.workbench import EventBus, StoreError, WorkbenchStore


def make_store(tmp_path):
    store = WorkbenchStore(tmp_path / "workbench.db")
    store.migrate()
    return store


def test_migration_is_idempotent_and_private(tmp_path):
    store = make_store(tmp_path)
    assert store.schema_version == 2
    assert store.migrate() == 2
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600


def test_run_and_event_round_trip(tmp_path):
    store = make_store(tmp_path)
    store.create_run("run-1", session_id="fs-0123456789ab", workspace="/tmp/work")
    assert store.run("run-1")["status"] == "queued"
    event = EventBus(store).publish("run-1", "text", {"delta": "hello"})
    assert event["seq"] == 1
    assert EventBus(store).since("run-1")[0]["data"] == {"delta": "hello"}


def test_schema_1_upgrades_run_reason_and_budget(tmp_path):
    path = tmp_path / "workbench.db"
    connection = sqlite3.connect(path)
    connection.execute(
        "CREATE TABLE runs (id TEXT PRIMARY KEY, session_id TEXT NOT NULL DEFAULT '', "
        "workspace TEXT NOT NULL DEFAULT '', agent TEXT NOT NULL DEFAULT 'builder', "
        "mode TEXT NOT NULL DEFAULT 'build', perms TEXT NOT NULL DEFAULT 'smart', "
        "status TEXT NOT NULL DEFAULT 'queued', prompt TEXT NOT NULL DEFAULT '', "
        "created_at TEXT NOT NULL, updated_at TEXT NOT NULL, owner_pid INTEGER, heartbeat_at TEXT)"
    )
    connection.execute("PRAGMA user_version=1")
    connection.execute(
        "INSERT INTO runs (id, status, created_at, updated_at) VALUES ('run-old', 'queued', 'now', 'now')"
    )
    connection.commit()
    connection.close()

    store = WorkbenchStore(path)
    assert store.migrate() == 2
    run = store.run("run-old")
    assert run is not None
    assert run["reason"] == ""
    assert run["budget"] == {}


def test_unknown_schema_version_is_refused(tmp_path):
    path = tmp_path / "workbench.db"
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA user_version=99")
    connection.close()
    with pytest.raises(StoreError, match="unknown workbench schema"):
        WorkbenchStore(path).migrate()


def test_corrupt_event_is_reported(tmp_path):
    store = make_store(tmp_path)
    store.create_run("run-1")
    store.connection().execute(
        "INSERT INTO run_events (run_id, seq, kind, data, created_at) VALUES (?, 1, 'text', '{bad', 'now')",
        ("run-1",),
    )
    event = EventBus(store).since("run-1")[0]
    assert event["data"] is None
    assert "corrupt event payload" in event["error"]


def test_preferences_defaults_and_validation(tmp_path):
    store = make_store(tmp_path)
    assert store.preferences()["wallpaper"] == "off"
    saved = store.save_preferences({"wallpaper": "nebula"})
    assert saved["wallpaper"] == "nebula"
    assert store.preferences()["wallpaper"] == "nebula"
    with pytest.raises(StoreError, match="unknown preference"):
        store.save_preferences({"not_a_preference": True})
    with pytest.raises(StoreError, match="wallpaper"):
        store.save_preferences({"wallpaper": "video"})


def test_reset_preferences_recovers_a_corrupt_document(tmp_path):
    store = make_store(tmp_path)
    with store.transaction() as connection:
        connection.execute(
            "INSERT INTO preferences (id, data, updated_at) VALUES ('owner', ?, 'now')",
            ("{not-json",),
        )
    with pytest.raises(StoreError, match="stored preferences are invalid"):
        store.preferences()
    reset = store.reset_preferences()
    assert reset["wallpaper"] == "off"
    assert store.preferences()["wallpaper"] == "off"


def test_reconcile_orphans_only_fails_runs_the_current_process_does_not_own(tmp_path):
    store = make_store(tmp_path)
    store.create_run("run-stale", status="running")
    store.create_run("run-live", status="running", owner_pid=os.getpid())
    with store.transaction() as connection:
        for approval_id, run_id in (("ap-stale", "run-stale"), ("ap-live", "run-live")):
            connection.execute(
                "INSERT INTO approvals (id, run_id, kind, target, payload, status, created_at, expires_at) "
                "VALUES (?, ?, 'write', 'target', '{}', 'pending', 'now', NULL)",
                (approval_id, run_id),
            )
    assert store.reconcile_orphans(os.getpid()) == 1
    assert store.run("run-stale")["status"] == "failed"
    assert store.run("run-live")["status"] == "running"
    statuses = {
        row["id"]: row["status"]
        for row in store.connection()
        .execute("SELECT id, status FROM approvals")
        .fetchall()
    }
    assert statuses == {"ap-stale": "expired", "ap-live": "pending"}


def test_preferences_map_legacy_sections_to_operational_domains(tmp_path):
    store = make_store(tmp_path)
    legacy = {
        "sidebar": ["home", "sites", "integrations", "rewards", "settings"],
        "collapsed": ["sites"],
        "home_widgets": ["control"],
        "wallpaper": "off",
        "reduced_motion": False,
    }
    with store.transaction() as connection:
        connection.execute(
            "INSERT INTO preferences (id, data, updated_at) VALUES ('owner', ?, 'now')",
            (json.dumps(legacy),),
        )
    prefs = store.preferences()
    assert prefs["sidebar"] == ["home", "website", "agents", "settings"]
    assert prefs["collapsed"] == ["website"]


def test_all_schema_tables_exist(tmp_path):
    names = {
        row[0]
        for row in make_store(tmp_path)
        .connection()
        .execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert {
        "runs",
        "run_events",
        "approvals",
        "conversation_index",
        "settings_revisions",
        "plugin_registry",
        "mcp_registry",
        "workspaces",
        "preferences",
    } <= names


def _dead_pid() -> int:
    import subprocess
    import sys

    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


def test_reconcile_orphans_leaves_a_run_owned_by_another_live_process(tmp_path):
    """Two `faraday run`s (or a run and the console) share one database: neither may fail the other."""
    store = make_store(tmp_path)
    store.create_run("run-other-live", status="running", owner_pid=os.getppid())
    other_process_starting_up = os.getpid()

    assert store.reconcile_orphans(other_process_starting_up) == 0
    assert store.run("run-other-live")["status"] == "running"


def test_reconcile_orphans_fails_a_run_whose_owner_has_died(tmp_path):
    store = make_store(tmp_path)
    store.create_run("run-dead-owner", status="running", owner_pid=_dead_pid())

    assert store.reconcile_orphans(os.getpid()) == 1
    assert store.run("run-dead-owner")["status"] == "failed"


def test_reconcile_orphans_expires_approvals_only_for_dead_owners(tmp_path):
    store = make_store(tmp_path)
    store.create_run("run-live", status="awaiting_approval", owner_pid=os.getppid())
    store.create_run("run-dead", status="awaiting_approval", owner_pid=_dead_pid())
    with store.transaction() as connection:
        for approval_id, run_id in (("ap-live", "run-live"), ("ap-dead", "run-dead")):
            connection.execute(
                "INSERT INTO approvals (id, run_id, kind, target, payload, status, created_at, expires_at) "
                "VALUES (?, ?, 'write', 'target', '{}', 'pending', 'now', NULL)",
                (approval_id, run_id),
            )

    store.reconcile_orphans(os.getpid())

    statuses = {row["id"]: row["status"] for row in store.connection().execute("SELECT id, status FROM approvals").fetchall()}
    assert statuses == {"ap-live": "pending", "ap-dead": "expired"}


def test_an_orphaned_run_records_why_it_failed(tmp_path):
    store = make_store(tmp_path)
    store.create_run("run-dead-owner", status="running", owner_pid=_dead_pid())

    store.reconcile_orphans(os.getpid())

    assert "exited" in store.run("run-dead-owner")["reason"]
