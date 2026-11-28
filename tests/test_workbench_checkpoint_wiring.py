"""Tests for the checkpoint wiring in ToolContext / _written / runtime.

These drive the real ToolRegistry and ToolContext (like test_workbench_tools.py)
and the real AgentRuntime with FakeModel (like test_workbench_runtime.py), all
under tmp_path so nothing touches the real filesystem.
"""
from __future__ import annotations

import json
import time
from pathlib import Path


from faraday_ops import budget, paths, session
from faraday_ops.workbench.checkpoint import CheckpointStore
from faraday_ops.workbench.model import FakeModel, ModelReply
from faraday_ops.workbench.runtime import AgentRuntime, RunRequest
from faraday_ops.workbench.store import WorkbenchStore
from faraday_ops.workbench.tools import ToolContext, ToolRegistry


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def make_runtime(tmp_path: Path, responses, *, model=None, **kwargs):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    store = WorkbenchStore(tmp_path / "workbench.db")
    runtime = AgentRuntime(
        kwargs.pop("cfg", {}),
        store=store,
        model_factory=lambda _cfg, _agent: (model or FakeModel(responses)),
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "daemon_budget.json",
        **kwargs,
    )
    return runtime, model or FakeModel(responses), workspace, store


def wait_for(runtime: AgentRuntime, run_id: str, statuses: set[str], timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = runtime.inspect(run_id)
        if payload["run"]["status"] in statuses:
            return payload
        time.sleep(0.02)
    raise AssertionError(f"run {run_id} did not reach {sorted(statuses)}")


# ---------------------------------------------------------------------------
# 1. fs_write over an existing file leaves a snapshot with the old bytes,
#    result data has "checkpoint": 1, and store.restore brings the old content back
# ---------------------------------------------------------------------------

class TestFsWriteExisting:
    def test_restore_old_bytes(self, tmp_path: Path) -> None:
        root = tmp_path / "rollback"
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "file.txt").write_text("original content\n", encoding="utf-8")
        store = CheckpointStore(root)

        registry = ToolRegistry()
        ctx = ToolContext(
            ws,
            session.Session(perms="manual"),
            checkpoints=store,
            run_id="run-existing",
        )
        # Read first (required by the tool)
        registry.call("fs_read", {"path": "file.txt"}, ctx)
        result = registry.call(
            "fs_write", {"path": "file.txt", "content": "new content\n"}, ctx
        )
        assert result.ok, result.error
        assert result.data.get("checkpoint") == 1

        # Verify snapshot has old bytes
        snap_dir = root / "run-existing" / "1" / "files"
        assert (snap_dir / "file.txt").read_text(encoding="utf-8") == "original content\n"

        # Restore should bring back the old content
        result2 = store.restore("run-existing", ws)
        assert "file.txt" in result2["restored"]
        assert (ws / "file.txt").read_text(encoding="utf-8") == "original content\n"


# ---------------------------------------------------------------------------
# 2. fs_patch and fs_multi_edit each create a step (steps 2 and 3 in one run)
# ---------------------------------------------------------------------------

class TestPatchAndMultiEditSteps:
    def test_patch_and_multi_edit_steps(self, tmp_path: Path) -> None:
        root = tmp_path / "rollback"
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "file.txt").write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
        store = CheckpointStore(root)

        registry = ToolRegistry()
        ctx = ToolContext(
            ws,
            session.Session(perms="manual"),
            checkpoints=store,
            run_id="run-steps",
        )
        # Read first
        registry.call("fs_read", {"path": "file.txt"}, ctx)

        # fs_write -> step 1
        result0 = registry.call(
            "fs_write", {"path": "file.txt", "content": "alpha\nbeta\ngamma\n"}, ctx
        )
        assert result0.ok, result0.error
        assert result0.data.get("checkpoint") == 1

        # Read again (required)
        registry.call("fs_read", {"path": "file.txt"}, ctx)

        # fs_patch -> step 2
        result1 = registry.call(
            "fs_patch", {"path": "file.txt", "old": "beta", "new": "BETA"}, ctx
        )
        assert result1.ok, result1.error
        assert result1.data.get("checkpoint") == 2

        # Read again (required)
        registry.call("fs_read", {"path": "file.txt"}, ctx)

        # fs_multi_edit -> step 3
        result2 = registry.call(
            "fs_multi_edit",
            {
                "path": "file.txt",
                "edits": [
                    {"old": "alpha", "new": "ALPHA"},
                    {"old": "gamma", "new": "GAMMA"},
                ],
            },
            ctx,
        )
        assert result2.ok, result2.error
        assert result2.data.get("checkpoint") == 3

        # Verify steps exist
        steps = store.steps("run-steps")
        assert len(steps) == 3


# ---------------------------------------------------------------------------
# 3. Writing a brand-new file records it as absent, and restore deletes it
# ---------------------------------------------------------------------------

class TestNewFileAbsent:
    def test_new_file_restored_by_deletion(self, tmp_path: Path) -> None:
        root = tmp_path / "rollback"
        ws = tmp_path / "ws"
        ws.mkdir()
        store = CheckpointStore(root)

        registry = ToolRegistry()
        ctx = ToolContext(
            ws,
            session.Session(perms="manual"),
            checkpoints=store,
            run_id="run-new",
        )
        result = registry.call(
            "fs_write", {"path": "new.txt", "content": "brand new\n"}, ctx
        )
        assert result.ok, result.error
        assert result.data.get("checkpoint") == 1

        # Verify it was recorded as absent
        steps = store.steps("run-new")
        assert len(steps) == 1
        manifest = json.loads((root / "run-new" / "1" / "manifest.json").read_text())
        entry = next(e for e in manifest["paths"] if e["path"] == "new.txt")
        assert entry["status"] == "absent"

        # Restore should delete the file
        result2 = store.restore("run-new", ws)
        assert "new.txt" in result2["restored"]
        assert not (ws / "new.txt").exists()


# ---------------------------------------------------------------------------
# 4. With MAX_RUN_BYTES monkeypatched to 1 and an existing non-empty file,
#    the write still succeeds, the output contains "not checkpointed",
#    and no "checkpoint" key is in data
# ---------------------------------------------------------------------------

class TestBudgetExhausted:
    def test_write_succeeds_without_checkpoint(self, tmp_path: Path) -> None:
        from faraday_ops.workbench import checkpoint as mod

        root = tmp_path / "rollback"
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "file.txt").write_text("original\n", encoding="utf-8")
        store = CheckpointStore(root)

        original_max = mod.MAX_RUN_BYTES
        mod.MAX_RUN_BYTES = 1  # tiny budget

        try:
            registry = ToolRegistry()
            ctx = ToolContext(
                ws,
                session.Session(perms="manual"),
                checkpoints=store,
                run_id="run-budget",
            )
            registry.call("fs_read", {"path": "file.txt"}, ctx)

            result = registry.call(
                "fs_write", {"path": "file.txt", "content": "changed\n"}, ctx
            )
            assert result.ok, result.error
            # The output should contain the "not checkpointed" note
            assert "not checkpointed" in result.output.lower() or "cannot be rolled back" in result.output.lower()
            # No checkpoint key in data
            assert "checkpoint" not in result.data
        finally:
            mod.MAX_RUN_BYTES = original_max


# ---------------------------------------------------------------------------
# 5. With ctx.checkpoints None (the default) behaviour is exactly as before
#    — an existing test file covers this, so just assert the result has no
#    "checkpoint" key
# ---------------------------------------------------------------------------

class TestNoCheckpoints:
    def test_no_checkpoint_key_when_disabled(self, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "file.txt").write_text("original\n", encoding="utf-8")

        registry = ToolRegistry()
        ctx = ToolContext(
            ws,
            session.Session(perms="manual"),
            # checkpoints is None by default
        )
        registry.call("fs_read", {"path": "file.txt"}, ctx)
        result = registry.call(
            "fs_write", {"path": "file.txt", "content": "changed\n"}, ctx
        )
        assert result.ok, result.error
        assert "checkpoint" not in result.data


# ---------------------------------------------------------------------------
# 6. Runtime-level test: with a FakeModel script that writes a file then answers,
#    the run ends and the store holds a step for that run id;
#    with config workbench.checkpoints.enabled false it holds none
# ---------------------------------------------------------------------------

def _write_run(tmp_path: Path, cfg: dict | None = None) -> tuple[str, Path]:
    """Run a one-write session through the real runtime; returns (run id, workspace)."""
    runtime, _fake, workspace, _store = make_runtime(
        tmp_path,
        [
            ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": "made.txt", "content": "from the run\n"}}]),
            ModelReply(text="done"),
        ],
        cfg=cfg or {},
    )
    started = runtime.start(RunRequest("write a file", str(workspace)))
    waiting = wait_for(runtime, started["run_id"], {"awaiting_approval"})
    runtime.approve(started["run_id"], waiting["approvals"][0]["id"], True)
    wait_for(runtime, started["run_id"], {"succeeded"})
    assert (workspace / "made.txt").read_text(encoding="utf-8") == "from the run\n"
    return started["run_id"], workspace


class TestRuntimeCheckpointing:
    def test_runtime_creates_checkpoint(self, tmp_path: Path) -> None:
        run_id, workspace = _write_run(tmp_path)
        store = CheckpointStore(paths.home() / "rollback")  # where the runtime keeps them
        assert [s["paths"] for s in store.steps(run_id)] == [["made.txt"]]
        assert store.restore(run_id, workspace)["restored"] == ["made.txt"]
        assert not (workspace / "made.txt").exists()  # the run created it, so rollback removes it

    def test_runtime_no_checkpoint_when_disabled(self, tmp_path: Path) -> None:
        run_id, _workspace = _write_run(tmp_path, {"workbench": {"checkpoints": {"enabled": False}}})
        assert CheckpointStore(paths.home() / "rollback").steps(run_id) == []

    def test_a_malformed_checkpoint_setting_does_not_crash_the_runtime(self, tmp_path: Path) -> None:
        run_id, _workspace = _write_run(tmp_path, {"workbench": {"checkpoints": "yes"}})
        assert len(CheckpointStore(paths.home() / "rollback").steps(run_id)) == 1  # a bad value means the default: on


class _BrokenStore:
    """A checkpoint store whose disk is failing."""

    def __init__(self, *, fail_begin: Exception | None = None, fail_finish: Exception | None = None) -> None:
        self.fail_begin, self.fail_finish = fail_begin, fail_finish

    def begin(self, run_id, workspace, rel_paths):
        if self.fail_begin:
            raise self.fail_begin
        return 1

    def finish(self, run_id, step, workspace):
        if self.fail_finish:
            raise self.fail_finish


def _ctx_with(store, workspace: Path) -> ToolContext:
    return ToolContext(workspace, session.Session(perms="manual"), checkpoints=store, run_id="run-x")


class TestSnapshotTroubleNeverBlocksAWrite:
    def test_a_disk_error_while_snapshotting_still_lets_the_write_happen(self, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        ws.mkdir()
        ctx = _ctx_with(_BrokenStore(fail_begin=OSError(28, "No space left on device")), ws)
        result = ToolRegistry().call("fs_write", {"path": "a.txt", "content": "x\n"}, ctx)
        assert result.ok and (ws / "a.txt").read_text() == "x\n"
        assert "not checkpointed" in result.output and "checkpoint" not in (result.data or {})

    def test_a_failing_finish_does_not_turn_a_good_write_into_an_error(self, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        ws.mkdir()
        ctx = _ctx_with(_BrokenStore(fail_finish=OSError("disk went away")), ws)
        result = ToolRegistry().call("fs_write", {"path": "a.txt", "content": "x\n"}, ctx)
        assert result.ok and (ws / "a.txt").read_text() == "x\n"
        assert "not checkpointed" in result.output


# ---------------------------------------------------------------------------
# 7. Ordinary content: write "python 3.12" to "src/app/main.py" and restore it
#    byte for byte
# ---------------------------------------------------------------------------

class TestOrdinaryContentRoundTrip:
    def test_nested_path_byte_for_byte(self, tmp_path: Path) -> None:
        root = tmp_path / "rollback"
        ws = tmp_path / "ws"
        store = CheckpointStore(root)

        # Create the file first so we can modify it
        (ws / "src" / "app").mkdir(parents=True)
        (ws / "src" / "app" / "main.py").write_text("python 3.12\n", encoding="utf-8")

        registry = ToolRegistry()
        ctx = ToolContext(
            ws,
            session.Session(perms="manual"),
            checkpoints=store,
            run_id="run-ordinary",
        )
        registry.call("fs_read", {"path": "src/app/main.py"}, ctx)

        result = registry.call(
            "fs_write",
            {"path": "src/app/main.py", "content": "python 3.13\n"},
            ctx,
        )
        assert result.ok, result.error
        assert result.data.get("checkpoint") == 1

        # Restore should bring back the original byte-for-byte
        result2 = store.restore("run-ordinary", ws)
        assert "src/app/main.py" in result2["restored"]
        assert (ws / "src" / "app" / "main.py").read_bytes() == b"python 3.12\n"
