"""Reverting a finished run: what it would touch, what it restores, and what it refuses."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from faraday_ops import paths
from faraday_ops.control import server as control_server
from faraday_ops.workbench import driver
from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from test_workbench_projects import request
from test_workbench_runtime import make_runtime


def _write(path: str, content: str) -> ModelReply:
    return ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": path, "content": content}}])


def _wait_inactive(runtime, run_id: str, *, timeout: float = 10.0) -> None:
    """Wait for the worker thread's `finally` block to pop `run_id` from `_controls`."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with runtime._lock:
            if run_id not in runtime._controls:
                return
        time.sleep(0.01)
    raise AssertionError(f"run {run_id!r} still active in runtime._controls after {timeout}s")


def _finished_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path, [ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": "a.txt"}}]), _write("a.txt", "new\n"), _write("fresh.txt", "made by the run\n"), ModelReply(text="done")]
    )
    (workspace / "a.txt").write_text("old\n")
    started = runtime.start(RunRequest("change things", str(workspace)))
    driver.drive(runtime, started["run_id"], timeout_s=20, approve="sandboxed")
    _wait_inactive(runtime, started["run_id"])
    return runtime, workspace, started["run_id"]


def test_finished_run_waits_until_worker_releases_control(tmp_path: Path, monkeypatch) -> None:
    """Worker cleanup pops `_controls[run_id]` after marking status terminal; waiting avoids `run_active`."""
    runtime, workspace, run_id = _finished_run(tmp_path, monkeypatch)
    runtime._controls[run_id] = object()  # type: ignore[assignment]

    def release_soon() -> None:
        time.sleep(0.05)
        with runtime._lock:
            runtime._controls.pop(run_id, None)

    t = threading.Thread(target=release_soon, daemon=True)
    t.start()
    try:
        _wait_inactive(runtime, run_id, timeout=5.0)
        result = runtime.rollback(run_id)
        assert sorted(result["restored"]) == ["a.txt", "fresh.txt"]
        assert (workspace / "a.txt").read_text() == "old\n"
    finally:
        t.join(timeout=2.0)
        with runtime._lock:
            runtime._controls.pop(run_id, None)


def test_preview_lists_the_files_a_revert_would_touch(tmp_path: Path, monkeypatch) -> None:
    runtime, _workspace, run_id = _finished_run(tmp_path, monkeypatch)
    preview = runtime.rollback_preview(run_id)
    assert preview["can_revert"] and preview["files"] == ["a.txt", "fresh.txt"]


def test_revert_puts_old_files_back_and_removes_files_the_run_created(tmp_path: Path, monkeypatch) -> None:
    runtime, workspace, run_id = _finished_run(tmp_path, monkeypatch)
    result = runtime.rollback(run_id)
    assert sorted(result["restored"]) == ["a.txt", "fresh.txt"] and result["refused"] == []
    assert (workspace / "a.txt").read_text() == "old\n" and not (workspace / "fresh.txt").exists()
    assert runtime.rollback_preview(run_id)["can_revert"] is False  # nothing left to revert


def test_a_file_the_owner_changed_afterwards_is_refused_until_forced(tmp_path: Path, monkeypatch) -> None:
    runtime, workspace, run_id = _finished_run(tmp_path, monkeypatch)
    (workspace / "a.txt").write_text("the owner edited this later\n")
    result = runtime.rollback(run_id)
    assert [item["path"] for item in result["refused"]] == ["a.txt"]
    assert (workspace / "a.txt").read_text() == "the owner edited this later\n"
    forced = runtime.rollback(run_id, force=True)
    assert forced["forced"] and (workspace / "a.txt").read_text() == "old\n"


def test_an_unknown_run_is_a_404_and_a_run_in_progress_is_refused(tmp_path: Path, monkeypatch) -> None:
    runtime, _workspace, run_id = _finished_run(tmp_path, monkeypatch)
    with pytest.raises(WorkbenchError) as unknown:
        runtime.rollback("run-nope")
    assert unknown.value.status == 404
    runtime._controls[run_id] = object()  # type: ignore[assignment]
    try:
        with pytest.raises(WorkbenchError) as active:
            runtime.rollback(run_id)
        assert active.value.code == "run_active"
    finally:
        runtime._controls.pop(run_id, None)


class _Stub:
    def __init__(self) -> None:
        self.forced: list[bool] = []

    def rollback_preview(self, run_id: str) -> dict:
        return {"ok": True, "run_id": run_id, "can_revert": True, "files": ["a.txt"], "steps": 1}

    def rollback(self, run_id: str, force: bool = False) -> dict:
        self.forced.append(force)
        return {"ok": True, "run_id": run_id, "forced": force, "restored": ["a.txt"], "refused": [], "skipped": []}


def test_the_rollback_routes_need_the_token_and_only_a_real_true_forces(tmp_path: Path) -> None:
    stub = _Stub()
    socket_path, token_path = tmp_path / "control.sock", tmp_path / "control.token"
    server = control_server.make_server(
        {}, socket_path=socket_path, token_path=token_path, snapshot_fn=lambda _cfg: {"ok": True}, workbench=stub
    )
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        route = "/v1/workbench/runs/run-1/rollback"
        assert request(socket_path, route, "")[0] == 401
        assert request(socket_path, route, "", method="POST", body={})[0] == 401
        assert request(socket_path, route, token)[1]["files"] == ["a.txt"]
        assert request(socket_path, route, token, method="POST", body={"force": "yes"})[1]["forced"] is False
        assert request(socket_path, route, token, method="POST", body={"force": True})[1]["forced"] is True
        assert stub.forced == [False, True]
    finally:
        server.shutdown()
