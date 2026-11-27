"""WP1: each correctness blocker, with a test that fails on the old behaviour.

The lease test contends a real `flock`; the delegate tests run a stand-in
`systemd-run` that records argv and chooses its exit code; the dashboard test
drives the real Textual app headlessly.
"""
from __future__ import annotations

import asyncio
import fcntl
import json
import os
import stat
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from faraday_ops import config, daemon, paths, session, sprint

MOMENT = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)


# --------------------------------------------------------------------------
# 1. The lease: atomic read-check-write and a per-acquisition token
# --------------------------------------------------------------------------
def test_acquire_waits_for_a_flock_held_by_another_holder(tmp_path):
    path = tmp_path / "gpu.lease"
    guard = Path(str(path) + ".lock")
    guard.parent.mkdir(parents=True, exist_ok=True)
    handle = guard.open("a+", encoding="utf-8")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)

    done = threading.Event()
    result: dict = {}

    def worker() -> None:
        result.update(sprint.acquire(path, "sprint:1", now=MOMENT, ttl_s=60))
        done.set()

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    try:
        assert not done.wait(0.3), "acquire must block while the lease flock is held"
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()
    assert done.wait(3), "acquire did not resume after the lock was released"
    thread.join(3)
    assert result["ok"] is True


def test_a_preempted_holder_cannot_release_the_new_token(tmp_path):
    path = tmp_path / "gpu.lease"
    first = sprint.acquire(path, "sprint:1", now=MOMENT, ttl_s=60)
    second = sprint.acquire(path, "sprint:1", now=MOMENT, ttl_s=60)
    assert first["token"] and second["token"]
    assert first["token"] != second["token"]

    assert sprint.release(path, "sprint:1", token=first["token"]) is False
    assert sprint.read_lease(path)["token"] == second["token"]
    assert sprint.release(path, "sprint:1", token=second["token"]) is True


def test_an_interactive_takeover_leaves_the_sprint_with_nothing_to_release(tmp_path):
    path = tmp_path / "gpu.lease"
    ours = sprint.acquire(path, "sprint:1", now=MOMENT, ttl_s=600)
    sprint.acquire(path, sprint.INTERACTIVE, now=MOMENT, ttl_s=60, interactive=True)
    assert sprint.release(path, "sprint:1", token=ours["token"]) is False
    assert sprint.read_lease(path)["owner"] == sprint.INTERACTIVE


# --------------------------------------------------------------------------
# 2. /delegate: argv order and the child's exit status
# --------------------------------------------------------------------------
def _fake_systemd_run(tmp_path: Path, monkeypatch) -> Path:
    script = tmp_path / "systemd-run"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "with open(os.environ['FAKE_ARGV'], 'w', encoding='utf-8') as handle:\n"
        "    json.dump(sys.argv[1:], handle)\n"
        "sys.stderr.write(os.environ.get('FAKE_STDERR', ''))\n"
        "sys.exit(int(os.environ.get('FAKE_RC', '0')))\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}")
    return script


def _delegate_cfg(tmp_path: Path, monkeypatch) -> dict:
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data))
    source = tmp_path / "config.yaml"
    source.write_text("daemon: {}\n", encoding="utf-8")
    return {
        "offload": {
            "providers": [
                {
                    "name": "alpha",
                    "mode": "batch",
                    "command": ["true", "{prompt}"],
                    "family": "one",
                    "capabilities": ["code"],
                }
            ],
            "chain": ["alpha"],
            "parallel": {"max_per_family": 1},
        },
        "daemon": {"lease_file": str(tmp_path / "gpu.lease")},
        "storage": {"sqlite_path": str(data / "knowledge.db")},
        "_source_path": str(source),
    }


def test_delegate_puts_the_root_config_before_the_subcommand_and_waits(tmp_path, monkeypatch):
    _fake_systemd_run(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_ARGV", str(tmp_path / "argv.json"))
    monkeypatch.setenv("FAKE_RC", "0")
    cfg = _delegate_cfg(tmp_path, monkeypatch)

    result = session.delegate(cfg, "alpha", "say hi")

    argv = json.loads((tmp_path / "argv.json").read_text(encoding="utf-8"))
    assert result["ok"] is True
    assert result["returncode"] == 0
    assert "--wait" in argv and "--pipe" in argv
    assert argv.index("--config") < argv.index("repl"), "argparse rejects --config after repl"
    assert argv[argv.index("--config") + 1] == cfg["_source_path"]


def test_delegate_surfaces_a_failing_turn_as_non_zero(tmp_path, monkeypatch):
    _fake_systemd_run(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_ARGV", str(tmp_path / "argv.json"))
    monkeypatch.setenv("FAKE_RC", "3")
    monkeypatch.setenv("FAKE_STDERR", "provider exploded\n")
    cfg = _delegate_cfg(tmp_path, monkeypatch)

    result = session.delegate(cfg, "alpha", "say hi")

    assert result["ok"] is False
    assert result["returncode"] == 3
    assert "provider exploded" in result["reason"]
    journal = Path(os.environ["FARADAY_DATA_DIR"]) / "autonomy.jsonl"
    assert '"ok": false' in journal.read_text(encoding="utf-8")


# --------------------------------------------------------------------------
# 3. Presence: no display fails closed
# --------------------------------------------------------------------------
def test_headless_presence_refuses_with_a_clear_reason(tmp_path, monkeypatch):
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("XDG_SESSION_ID", raising=False)
    cfg = {"daemon": {"lease_file": str(tmp_path / "gpu.lease")}}
    refused = sprint.presence(cfg)
    assert refused["busy"] is True
    assert "no graphical session" in refused["reason"]
    assert "assume_headless" in refused["reason"]

    cfg["daemon"]["assume_headless"] = True
    allowed = sprint.presence(cfg)
    assert allowed["busy"] is False


# --------------------------------------------------------------------------
# 4. Interval parsing
# --------------------------------------------------------------------------
@pytest.mark.parametrize(
    "text, seconds",
    [
        ("15min", 900.0),
        ("5min", 300.0),
        ("90s", 90.0),
        ("2h", 7200.0),
        ("1d", 86400.0),
        ("45", 2700.0),
        ("1.5h", 5400.0),
    ],
)
def test_duration_units_are_parsed_not_guessed(text, seconds):
    assert daemon.parse_duration(text) == seconds


def test_worker_interval_15min_is_900_seconds():
    assert daemon._interval_seconds({"worker": {"interval": "15min"}}) == 900.0
    assert daemon._interval_seconds({"worker": {"interval": "5min"}}) == 300.0


# --------------------------------------------------------------------------
# 5. The daemon heartbeat does not wait on systemd-run --wait
# --------------------------------------------------------------------------
def test_maybe_run_returns_before_the_supervised_unit_finishes(tmp_path, monkeypatch):
    cfg = {
        "daemon": {
            "sprints_enabled": True,
            "sprint_cooldown_s": 0,
            "lease_file": str(tmp_path / "gpu.lease"),
        }
    }
    monkeypatch.setattr(
        sprint, "candidate_jobs", lambda cfg, **kwargs: {"top": {"id": "job-1", "title": "t"}}
    )
    started = threading.Event()

    def slow(cfg, job, *, now=None):
        started.set()
        time.sleep(1.0)
        return {"outcome": "needs_owner"}

    monkeypatch.setattr(sprint, "run_supervised", slow)
    begin = time.monotonic()
    result = sprint.maybe_run(cfg, {}, now=MOMENT, blocking=False)
    elapsed = time.monotonic() - begin

    assert result["ran"] is True and result["launched"] is True
    assert elapsed < 0.4, f"maybe_run blocked for {elapsed:.2f}s"
    assert started.wait(2)
    deadline = time.monotonic() + 3
    while sprint.in_flight() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert sprint.in_flight() == []


def test_the_daemon_loop_uses_the_non_blocking_launch(tmp_path, monkeypatch):
    seen: list[bool] = []

    def fake_maybe_run(cfg, state, *, now=None, blocking=True):
        seen.append(blocking)
        if blocking:
            time.sleep(1.0)
        return {"ran": True}

    monkeypatch.setattr(daemon.sprint_mod, "maybe_run", fake_maybe_run)
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    cfg = config.load()
    cfg.setdefault("daemon", {})["sprints_enabled"] = True
    cfg["daemon"]["loop_interval_s"] = 0.01
    cfg["worker"] = {"interval": "15min"}

    begin = time.monotonic()
    result = daemon.run_loop(
        cfg,
        iterations=1,
        sleep=lambda seconds: None,
        now_fn=lambda: MOMENT,
        tick=lambda cfg: {"ok": True},
        record_sample=lambda cfg, now=None: {"ok": True},
        state_override=tmp_path / "state.json",
        lock_override=tmp_path / "daemon.lock",
    )
    elapsed = time.monotonic() - begin

    assert result["ok"] is True
    assert seen == [False], "the loop must not call maybe_run in blocking mode"
    assert elapsed < 0.5, f"the heartbeat waited {elapsed:.2f}s for a sprint"


# --------------------------------------------------------------------------
# 6. The two state roots are a decision, not an accident
# --------------------------------------------------------------------------
def test_doctor_names_the_harness_home_and_the_operator_data(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "harness"))
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "operator"))
    result = daemon.doctor(config.load())
    assert result["paths"]["harness_home"] == str(tmp_path / "harness")
    assert result["paths"]["operator_data"] == str(tmp_path / "operator")
    assert result["paths"]["harness_home"] != result["paths"]["operator_data"]


# --------------------------------------------------------------------------
# 7. paths.ensure chmods only what it creates
# --------------------------------------------------------------------------
def test_ensure_preserves_an_existing_home_and_tightens_a_new_one(tmp_path):
    existing = tmp_path / "shared-home"
    existing.mkdir()
    existing.chmod(0o755)
    (existing / "state").mkdir()
    (existing / "state").chmod(0o755)

    made = paths.ensure(existing)
    assert stat.S_IMODE(existing.stat().st_mode) == 0o755
    assert stat.S_IMODE(made["state"].stat().st_mode) == 0o755
    for name in paths.SUBDIRS:
        if name != "state":
            assert stat.S_IMODE(made[name].stat().st_mode) == 0o700

    fresh = tmp_path / "fresh-home"
    made = paths.ensure(fresh)
    assert stat.S_IMODE(fresh.stat().st_mode) == 0o700
    for name in paths.SUBDIRS:
        assert stat.S_IMODE(made[name].stat().st_mode) == 0o700


# --------------------------------------------------------------------------
# 8. Dashboard selection survives a reordered refresh
# --------------------------------------------------------------------------
def _payload(names: list[str]) -> dict:
    return {
        "daemon": {"paused": False},
        "mode": "BUILD",
        "perms": "SMART",
        "gui": "LOCKED",
        "route": "alpha",
        "daemons": [
            {
                "name": name,
                "unit": f"faraday-{name}.service",
                "enabled": True,
                "cadence": "continuous",
                "approval": "smart",
                "gpu_policy": "cpu_only",
                "state": "running",
            }
            for name in names
        ],
        "providers": [
            {
                "name": "alpha",
                "family": "one",
                "mode": "batch",
                "capabilities": ["code"],
                "installed": True,
                "state": "ok",
                "cooldown_s": 0,
            }
        ],
        "journal": [],
    }


def test_the_selected_daemon_and_fleet_row_survive_a_reordered_refresh():
    from textual.widgets import DataTable

    from faraday_ops.dashboard import app

    instance = app.NexusDashboard({"daemon": {}, "models": {}, "offload": {}})

    async def flow():
        async with instance.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            instance._apply(_payload(["alpha", "beta", "gamma"]))
            instance.query_one("#daemons", DataTable).move_cursor(row=1, column=0)
            instance.query_one("#fleet", DataTable).move_cursor(row=2, column=0)
            assert instance._daemon() == "beta"
            assert instance._selected("fleet", instance._fleet_keys) == "gamma"

            instance._apply(_payload(["gamma", "alpha", "beta"]))
            await pilot.pause()
            # beta moved from row 1 to row 2; the old code reset the cursor to 0
            # and the next `s` would have stopped gamma instead.
            assert instance._daemon() == "beta"
            assert instance._selected("fleet", instance._fleet_keys) == "gamma"
            assert instance.query_one("#daemons", DataTable).cursor_row == 2
            assert instance.query_one("#fleet", DataTable).cursor_row == 0

    asyncio.run(flow())

