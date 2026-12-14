"""Health check tests. The HTTP cases run against a real local server."""
from __future__ import annotations


import http.server
import json
import os
import socket
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from faraday_ops import health
from faraday_ops.health import Severity


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/ok":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"hello")
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture()
def live_server():
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()


def _closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return int(port)


# -- http ------------------------------------------------------------------
def test_http_ok(live_server: str):
    finding = health.check_http(f"{live_server}/ok")
    assert finding.severity is Severity.OK
    assert "200" in finding.detail


def test_http_unexpected_status_is_critical(live_server: str):
    finding = health.check_http(f"{live_server}/missing")
    assert finding.severity is Severity.CRITICAL
    assert "404" in finding.detail


def test_http_unreachable_is_critical():
    finding = health.check_http(f"http://127.0.0.1:{_closed_port()}/", timeout=1.0)
    assert finding.severity is Severity.CRITICAL
    assert "unreachable" in finding.detail


# -- disk ------------------------------------------------------------------
def test_disk_ok(tmp_path: Path):
    # Thresholds above 100% so the assertion does not depend on how full this
    # machine's disk happens to be.
    assert health.check_disk(tmp_path, warn_pct=101, crit_pct=102).severity is Severity.OK


def test_disk_missing_path_is_critical(tmp_path: Path):
    finding = health.check_disk(tmp_path / "nope")
    assert finding.severity is Severity.CRITICAL


def test_disk_thresholds(tmp_path: Path, monkeypatch):
    fake = type("U", (), {"total": 100, "used": 90, "free": 10})()
    monkeypatch.setattr(health.shutil, "disk_usage", lambda _p: fake)
    assert health.check_disk(tmp_path, warn_pct=85, crit_pct=95).severity is Severity.WARN
    fake95 = type("U", (), {"total": 100, "used": 96, "free": 4})()
    monkeypatch.setattr(health.shutil, "disk_usage", lambda _p: fake95)
    assert health.check_disk(tmp_path, warn_pct=85, crit_pct=95).severity is Severity.CRITICAL


# -- file freshness --------------------------------------------------------
def test_fresh_file_is_ok(tmp_path: Path):
    target = tmp_path / "shop.db"
    target.write_text("x", encoding="utf-8")
    assert health.check_file_freshness(target, max_age_hours=24).severity is Severity.OK


def test_missing_file_is_critical(tmp_path: Path):
    finding = health.check_file_freshness(tmp_path / "shop.db", max_age_hours=24)
    assert finding.severity is Severity.CRITICAL
    assert "missing" in finding.detail


def test_stale_file_escalates(tmp_path: Path):
    target = tmp_path / "shop.db"
    target.write_text("x", encoding="utf-8")
    now = time.time()
    age_h = 30
    os.utime(target, (now - age_h * 3600, now - age_h * 3600))
    assert health.check_file_freshness(target, max_age_hours=24, now=now).severity is Severity.WARN

    age_h = 60
    os.utime(target, (now - age_h * 3600, now - age_h * 3600))
    assert health.check_file_freshness(target, max_age_hours=24, now=now).severity is Severity.CRITICAL


def test_fresh_wal_keeps_stale_db_file_ok(tmp_path: Path):
    target = tmp_path / "shop.db"
    wal = tmp_path / "shop.db-wal"
    target.write_text("x", encoding="utf-8")
    wal.write_text("w", encoding="utf-8")
    now = time.time()
    os.utime(target, (now - 400 * 3600, now - 400 * 3600))
    os.utime(wal, (now - 0.5 * 3600, now - 0.5 * 3600))
    assert health.check_file_freshness(target, max_age_hours=24, now=now).severity is Severity.OK


# -- state snapshot freshness ----------------------------------------------
def make_snapshot(tmp_path: Path, moment: datetime):
    from faraday_ops.backup import create_state_snapshot

    data = tmp_path / "data"
    config = tmp_path / "config"
    data.mkdir()
    config.mkdir()
    (config / "config.yaml").write_text("workspace: .\n", encoding="utf-8")
    (data / "daemon_state.json").write_text('{"running": true}\n', encoding="utf-8")
    return create_state_snapshot(data, config, data / "backups", now=moment)


def test_fresh_verified_snapshot_is_ok(tmp_path: Path):
    moment = datetime(2026, 11, 25, 3, 15, tzinfo=UTC)
    target = make_snapshot(tmp_path, moment)

    finding = health.check_snapshot(
        target.path.parent,
        max_age_hours=36,
        now=moment.timestamp() + 3600,
    )
    assert finding.severity is Severity.OK
    assert "verified" in finding.detail


def test_missing_snapshot_is_critical(tmp_path: Path):
    finding = health.check_snapshot(tmp_path / "backups", max_age_hours=36)
    assert finding.severity is Severity.CRITICAL
    assert "no state snapshot" in finding.detail


def test_stale_snapshot_warns_then_fails(tmp_path: Path):
    moment = datetime(2026, 11, 25, 3, 15, tzinfo=UTC)
    target = make_snapshot(tmp_path, moment)

    warn = health.check_snapshot(
        target.path.parent, max_age_hours=36, now=moment.timestamp() + 50 * 3600
    )
    assert warn.severity is Severity.WARN

    critical = health.check_snapshot(
        target.path.parent, max_age_hours=36, now=moment.timestamp() + 100 * 3600
    )
    assert critical.severity is Severity.CRITICAL


def test_corrupt_snapshot_is_critical(tmp_path: Path):
    moment = datetime(2026, 11, 25, 3, 15, tzinfo=UTC)
    target = make_snapshot(tmp_path, moment)
    (target.path / "state" / "daemon_state.json").write_text("{}\n", encoding="utf-8")

    finding = health.check_snapshot(
        target.path.parent, max_age_hours=36, now=moment.timestamp() + 3600
    )
    assert finding.severity is Severity.CRITICAL
    assert "verification failed" in finding.detail


# -- scheduler heartbeat ---------------------------------------------------
def _heartbeat(tmp_path: Path, body: str) -> Path:
    target = tmp_path / "daemon_state.json"
    target.write_text(body, encoding="utf-8")
    return target


def test_fresh_daemon_heartbeat_is_ok(tmp_path: Path):
    moment = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
    target = _heartbeat(tmp_path, json.dumps({"last_loop_at": moment.isoformat()}))
    finding = health.check_daemon_heartbeat(
        target, max_age_s=180, now=moment.timestamp() + 30
    )
    assert finding.severity is Severity.OK
    assert "30s ago" in finding.detail


def test_stale_daemon_heartbeat_is_critical(tmp_path: Path):
    moment = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
    target = _heartbeat(tmp_path, json.dumps({"last_loop_at": moment.isoformat()}))
    finding = health.check_daemon_heartbeat(
        target, max_age_s=180, now=moment.timestamp() + 600
    )
    assert finding.severity is Severity.CRITICAL
    assert "600s ago" in finding.detail


def test_missing_daemon_state_is_critical(tmp_path: Path):
    finding = health.check_daemon_heartbeat(tmp_path / "daemon_state.json")
    assert finding.severity is Severity.CRITICAL
    assert "never looped" in finding.detail


def test_daemon_state_without_a_heartbeat_is_critical(tmp_path: Path):
    target = _heartbeat(tmp_path, json.dumps({"loops": 3}))
    finding = health.check_daemon_heartbeat(target)
    assert finding.severity is Severity.CRITICAL
    assert "no last_loop_at" in finding.detail


def test_corrupt_daemon_state_is_critical(tmp_path: Path):
    target = _heartbeat(tmp_path, "{not json")
    finding = health.check_daemon_heartbeat(target)
    assert finding.severity is Severity.CRITICAL
    assert "unreadable state" in finding.detail


def test_daemon_check_dispatches(tmp_path: Path):
    moment = datetime.now(UTC)
    target = _heartbeat(tmp_path, json.dumps({"last_loop_at": moment.isoformat()}))
    findings = health.run_checks(
        [{"kind": "daemon", "path": str(target), "max_age_s": 180}]
    )
    assert findings[0].severity is Severity.OK


# -- aggregate -------------------------------------------------------------
def test_unknown_check_kind_fails_closed():
    findings = health.run_checks([{"kind": "temps", "host": "hub-node"}])
    assert findings[0].severity is Severity.CRITICAL
    assert "unknown check kind" in findings[0].detail


def test_missing_key_fails_closed():
    findings = health.run_checks([{"kind": "http"}])
    assert findings[0].severity is Severity.CRITICAL
    assert "missing required key" in findings[0].detail


def test_run_checks_dispatches(tmp_path: Path, live_server: str):
    findings = health.run_checks(
        [
            {"kind": "http", "url": f"{live_server}/ok"},
            {"kind": "disk", "path": str(tmp_path), "warn_pct": 101, "crit_pct": 102},
        ]
    )
    assert [f.severity for f in findings] == [Severity.OK, Severity.OK]


def test_worst_of():
    assert health.worst([]) is Severity.OK
    assert health.worst([Severity.OK, Severity.WARN]) is Severity.WARN
    assert health.worst([Severity.WARN, Severity.CRITICAL, Severity.OK]) is Severity.CRITICAL


def test_an_empty_wal_file_does_not_make_an_old_database_look_fresh(tmp_path: Path) -> None:
    # A process that only reads a WAL database creates an empty -wal file stamped now.
    db = tmp_path / "site.db"
    db.write_bytes(b"x")
    old = time.time() - 400 * 3600
    os.utime(db, (old, old))
    Path(f"{db}-wal").write_bytes(b"")

    finding = health.check_file_freshness(db, max_age_hours=24)

    assert finding.severity is Severity.CRITICAL


def test_a_wal_file_with_writes_still_counts_as_fresh(tmp_path: Path) -> None:
    db = tmp_path / "site.db"
    db.write_bytes(b"x")
    old = time.time() - 400 * 3600
    os.utime(db, (old, old))
    Path(f"{db}-wal").write_bytes(b"\x37\x7f\x06\x82" + b"\x00" * 28)

    finding = health.check_file_freshness(db, max_age_hours=24)

    assert finding.severity is Severity.OK
