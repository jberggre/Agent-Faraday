"""In-flight agent runs: a small, self-cleaning registry under machine state.

The registry is only JSON files, so a crashed provider leaves a stale pid that
the next reader reaps; nothing has to stay running for Faraday to say how many
agents are at work.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from faraday_ops import active_agents, offload


def _registry(state_dir: Path) -> Path:
    return state_dir / "active_agents"


def _files(state_dir: Path) -> list[Path]:
    directory = _registry(state_dir)
    return sorted(directory.glob("*.json")) if directory.is_dir() else []


def _write(state_dir: Path, name: str, payload: dict) -> Path:
    directory = _registry(state_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _payload(pid: int, provider: str, started: float) -> dict:
    return {"pid": pid, "provider": provider, "kind": "offload", "started": started}


def test_register_release_round_trip(tmp_path: Path):
    state_dir = tmp_path / "state"
    before = time.time()
    token = active_agents.register("copilot", state_dir=state_dir)
    after = time.time()

    files = _files(state_dir)
    assert len(files) == 1
    assert files[0].name == f"{token}.json"
    payload = json.loads(files[0].read_text(encoding="utf-8"))
    assert payload["pid"] == os.getpid()
    assert payload["provider"] == "copilot"
    assert payload["kind"] == "offload"
    assert before <= payload["started"] <= after
    entries = active_agents.active(state_dir=state_dir)
    assert [entry["token"] for entry in entries] == [token]
    assert entries[0]["provider"] == "copilot"

    active_agents.release(token, state_dir=state_dir)
    assert _files(state_dir) == []
    active_agents.release(token, state_dir=state_dir)


def test_register_keeps_a_custom_kind(tmp_path: Path):
    state_dir = tmp_path / "state"
    token = active_agents.register("opencode", kind="brief", state_dir=state_dir)

    assert active_agents.active(state_dir=state_dir)[0]["kind"] == "brief"
    active_agents.release(token, state_dir=state_dir)


def test_a_finished_pids_entry_is_dropped_and_deleted(tmp_path: Path):
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    dead_pid = process.pid
    process.wait(timeout=10)
    state_dir = tmp_path / "state"
    path = _write(state_dir, "gone", _payload(dead_pid, "copilot", time.time()))

    assert active_agents.active(state_dir=state_dir) == []
    assert not path.exists()


def test_an_old_entry_is_dropped_and_deleted(tmp_path: Path):
    state_dir = tmp_path / "state"
    active_agents.register("gemini", state_dir=state_dir)
    path = _files(state_dir)[0]
    started = json.loads(path.read_text(encoding="utf-8"))["started"]

    assert active_agents.count(state_dir=state_dir, now=started + 60) == 1
    assert active_agents.active(
        state_dir=state_dir, now=started + 60, max_age_s=30
    ) == []
    assert not path.exists()


def test_an_unparsable_file_is_ignored_and_left_alone(tmp_path: Path):
    state_dir = tmp_path / "state"
    bad = _write(state_dir, "broken", {})
    bad.write_text("{not json", encoding="utf-8")

    assert active_agents.active(state_dir=state_dir) == []
    assert bad.read_text(encoding="utf-8") == "{not json"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_symlink_is_ignored_and_left_alone(tmp_path: Path):
    state_dir = tmp_path / "state"
    target = tmp_path / "outside.json"
    target.write_text(
        json.dumps(_payload(os.getpid(), "copilot", time.time())), encoding="utf-8"
    )
    link = _registry(state_dir) / "linked.json"
    link.parent.mkdir(parents=True)
    link.symlink_to(target)

    assert active_agents.active(state_dir=state_dir) == []
    assert link.is_symlink()
    assert target.exists()


def test_release_refuses_a_token_with_a_path_separator(tmp_path: Path):
    state_dir = tmp_path / "state"
    for token in ("../outside", "sub/outside", "..\\outside"):
        with pytest.raises(ValueError, match="separator"):
            active_agents.release(token, state_dir=state_dir)
    assert not (tmp_path / "outside.json").exists()


def test_tracking_releases_on_exception(tmp_path: Path):
    state_dir = tmp_path / "state"
    with pytest.raises(RuntimeError, match="provider failed"):
        with active_agents.tracking("copilot", state_dir=state_dir):
            assert active_agents.count(state_dir=state_dir) == 1
            raise RuntimeError("provider failed")

    assert active_agents.active(state_dir=state_dir) == []


def test_tracking_swallows_a_registry_write_failure(tmp_path: Path):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("a file", encoding="utf-8")

    with active_agents.tracking("copilot", state_dir=blocker):
        pass

    assert list(tmp_path.iterdir()) == [blocker]


def test_count_is_the_number_of_live_entries(tmp_path: Path):
    state_dir = tmp_path / "state"
    first = active_agents.register("copilot", state_dir=state_dir)
    active_agents.register("antigravity", state_dir=state_dir)

    assert active_agents.count(state_dir=state_dir) == 2
    active_agents.release(first, state_dir=state_dir)
    assert active_agents.count(state_dir=state_dir) == 1


def test_active_returns_newest_first(tmp_path: Path):
    state_dir = tmp_path / "state"
    _write(state_dir, "old", _payload(os.getpid(), "copilot", 100.0))
    _write(state_dir, "new", _payload(os.getpid(), "antigravity", 200.0))

    entries = active_agents.active(state_dir=state_dir, now=300.0)

    assert [entry["provider"] for entry in entries] == ["antigravity", "copilot"]


def test_active_reads_at_most_200_files(tmp_path: Path):
    state_dir = tmp_path / "state"
    for index in range(250):
        _write(state_dir, f"{index:03d}", _payload(os.getpid(), "copilot", 0.0))

    assert active_agents.active(state_dir=state_dir) == []
    assert len(_files(state_dir)) == 50


STREAM_SCRIPT = (
    "import time\n"
    "print('ALPHA', flush=True)\n"
    "time.sleep(0.3)\n"
    "print('BETA', flush=True)\n"
)


def test_offload_registers_only_while_the_provider_runs(tmp_path: Path):
    spec = {
        "name": "fake",
        "mode": "batch",
        "command": [sys.executable, "-c", STREAM_SCRIPT, "{prompt}"],
        "timeout_s": 10,
    }
    cfg = {
        "offload": {
            "enabled": True,
            "cwd_roots": [str(tmp_path)],
            "providers": [spec],
        }
    }
    seen: list[int] = []

    result = offload.run(
        cfg,
        "fake",
        "hi",
        cwd=str(tmp_path),
        log_dir=tmp_path / "logs",
        on_delta=lambda _: seen.append(active_agents.count()),
    )

    assert result["ok"] is True, result["reason"]
    assert seen and set(seen) == {1}
    assert active_agents.count() == 0

    dry = offload.run(cfg, "fake", "hi", cwd=str(tmp_path), dry_run=True)
    assert dry["ok"] is True
    assert active_agents.count() == 0
