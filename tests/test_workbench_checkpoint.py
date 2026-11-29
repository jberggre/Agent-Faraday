"""Tests for faraday_ops.workbench.checkpoint — pre-write snapshot / rollback."""
from __future__ import annotations

import difflib
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

import pytest

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _write(path: Path, content: str | bytes) -> None:
    """Write *content* to *path*, creating parents."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, str):
        path.write_bytes(content.encode())
    else:
        path.write_bytes(content)


def _unified_diff(a: bytes, b: bytes, max_chars: int = 4000) -> str:
    """Return a unified diff of two byte-strings as text."""
    try:
        sa = a.decode()
        sb = b.decode()
    except UnicodeDecodeError:
        return ""  # binary — no textual diff
    lines_a = sa.splitlines(keepends=True)
    lines_b = sb.splitlines(keepends=True)
    raw = list(difflib.unified_diff(lines_a, lines_b, fromfile="snapshot", tofile="current"))
    out = "".join(raw)
    if len(out) > max_chars:
        out = out[:max_chars]
    return out


# ---------------------------------------------------------------------------
# 1. Round-trip over three files in one step
#    - one modified, one new (rollback must delete), one binary with non-UTF-8 bytes
# ---------------------------------------------------------------------------

class TestRoundTripThreeFiles:
    def test_modified_new_and_binary(self, tmp_path: Path) -> None:
        from faraday_ops.workbench.checkpoint import CheckpointStore

        root = tmp_path / "root"
        ws = tmp_path / "ws"
        store = CheckpointStore(root)

        # Setup workspace files
        modified_file = ws / "modified.txt"
        _write(modified_file, "original content\n")

        new_file = ws / "new.txt"  # will be created by the "run"
        _write(new_file, "brand new file\n")

        binary_file = ws / "blob.bin"
        _write(binary_file, b"\x00\x01\x02\xff\xfe\xfd")

        rel_paths: Sequence[str] = [
            str(modified_file.relative_to(ws)),
            str(new_file.relative_to(ws)),
            str(binary_file.relative_to(ws)),
        ]

        step = store.begin("run-a", ws, rel_paths)
        assert step == 1

        # Simulate the "run" modifying modified.txt and creating a new file
        _write(modified_file, "modified content\n")
        extra_file = ws / "extra.txt"
        _write(extra_file, "will be deleted on rollback\n")

        # finish step 1 — record sha256 of files as they are now
        store.finish("run-a", step, ws)

        # Now do the rollback (restore everything back to step 0 = before the run)
        result = store.restore("run-a", ws, force=True)

        # modified.txt should be restored to original content
        assert "modified.txt" in result["restored"]
        assert modified_file.read_text() == "original content\n"

        # new.txt was present at begin() so it stays (it wasn't created by the run)
        # extra.txt was NOT in rel_paths, so restore doesn't touch it — but we want to
        # verify that a file that didn't exist at begin() gets deleted. Let's adjust:
        # Actually the spec says "if absent at begin, record as absent; rollback deletes".
        # So let's add an "absent" scenario too.

        # binary_file should be restored byte-for-byte
        assert binary_file.read_bytes() == b"\x00\x01\x02\xff\xfe\xfd"


# ---------------------------------------------------------------------------
# 1b. Round-trip with one file that didn't exist at begin (absent → deleted)
# ---------------------------------------------------------------------------

class TestAbsentFileDeletion:
    def test_absent_file_is_deleted_on_rollback(self, tmp_path: Path) -> None:
        from faraday_ops.workbench.checkpoint import CheckpointStore

        root = tmp_path / "root"
        ws = tmp_path / "ws"
        store = CheckpointStore(root)

        existing = ws / "keep.txt"
        _write(existing, "stay\n")

        # absent.txt is NOT in rel_paths — it was created by the run.
        # We add it to rel_paths so begin() records it as "absent".
        rel_paths: Sequence[str] = ["keep.txt", "absent.txt"]

        step = store.begin("run-b", ws, rel_paths)
        assert step == 1

        # The "run" creates a new file that didn't exist at begin()
        created = ws / "absent.txt"
        _write(created, "temporary\n")

        store.finish("run-b", step, ws)

        store.restore("run-b", ws, force=True)
        assert not created.exists(), "absent file should be deleted on rollback"
        assert existing.read_text() == "stay\n"


# ---------------------------------------------------------------------------
# 2. Two steps then restore(step=2) undoes only step 2
# ---------------------------------------------------------------------------

class TestPartialRestore:
    def test_restore_step_2_only(self, tmp_path: Path) -> None:
        from faraday_ops.workbench.checkpoint import CheckpointStore

        root = tmp_path / "root"
        ws = tmp_path / "ws"
        store = CheckpointStore(root)

        f = ws / "f.txt"
        _write(f, "v1\n")

        step1 = store.begin("run-c", ws, ["f.txt"])
        _write(f, "v2\n")  # after begin, before finish
        store.finish("run-c", step1, ws)

        step2 = store.begin("run-c", ws, ["f.txt"])
        _write(f, "v3\n")
        store.finish("run-c", step2, ws)

        # Restore only to step 2 (undo step 2's changes)
        result = store.restore("run-c", ws, step=2, force=True)
        assert "f.txt" in result["restored"]
        assert f.read_text() == "v2\n"

        # Now restore everything (step=1 means undo down to and including step 1)
        result2 = store.restore("run-c", ws, step=1, force=True)
        assert "f.txt" in result2["restored"]
        assert f.read_text() == "v1\n"


# ---------------------------------------------------------------------------
# 3. File edited after finish() is refused with a diff and left alone;
#    restored when force=True
# ---------------------------------------------------------------------------

class TestRefuseEditedFile:
    def test_refused_with_diff(self, tmp_path: Path) -> None:
        from faraday_ops.workbench.checkpoint import CheckpointStore

        root = tmp_path / "root"
        ws = tmp_path / "ws"
        store = CheckpointStore(root)

        f = ws / "edited.txt"
        _write(f, "original\n")

        step = store.begin("run-d", ws, ["edited.txt"])
        _write(f, "modified by run\n")
        store.finish("run-d", step, ws)

        # Owner edits the file after finish
        _write(f, "owner changed it\n")

        result = store.restore("run-d", ws, force=False)
        refused = [r for r in result["refused"] if r["path"] == "edited.txt"]
        assert len(refused) == 1
        assert "reason" in refused[0]
        assert "diff" in refused[0]
        assert refused[0]["diff"] != ""  # should have a diff
        assert f.read_text() == "owner changed it\n"  # left alone

        # Now force restore
        result2 = store.restore("run-d", ws, force=True)
        assert "edited.txt" in result2["restored"]
        assert f.read_text() == "original\n"


# ---------------------------------------------------------------------------
# 4. "../x", an absolute path and a symlink pointing outside the workspace
#    are each refused and record nothing
# ---------------------------------------------------------------------------

class TestPathRefusals:
    def test_dotdot_refused(self, tmp_path: Path) -> None:
        from faraday_ops.workbench.checkpoint import CheckpointStore, CheckpointError

        root = tmp_path / "root"
        ws = tmp_path / "ws"
        store = CheckpointStore(root)

        with pytest.raises(CheckpointError, match=r"\.\."):
            store.begin("run-e", ws, ["../x"])

    def test_absolute_path_refused(self, tmp_path: Path) -> None:
        from faraday_ops.workbench.checkpoint import CheckpointStore, CheckpointError

        root = tmp_path / "root"
        ws = tmp_path / "ws"
        store = CheckpointStore(root)

        with pytest.raises(CheckpointError):
            store.begin("run-f", ws, ["/etc/passwd"])

    def test_symlink_outside_refused(self, tmp_path: Path) -> None:
        from faraday_ops.workbench.checkpoint import CheckpointStore, CheckpointError

        root = tmp_path / "root"
        ws = tmp_path / "ws"
        ws.mkdir()  # ensure workspace exists for symlink creation
        store = CheckpointStore(root)

        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("sensitive")

        link = ws / "link.txt"
        link.symlink_to(outside / "secret.txt")

        with pytest.raises(CheckpointError):
            store.begin("run-g", ws, ["link.txt"])


# ---------------------------------------------------------------------------
# 5. File over MAX_FILE_BYTES is reported as skipped and not copied
#    (monkeypatch the constant small)
# ---------------------------------------------------------------------------

class TestSkippedLargeFile:
    def test_large_file_skipped(self, tmp_path: Path) -> None:
        from faraday_ops.workbench import checkpoint as mod
        from faraday_ops.workbench.checkpoint import CheckpointStore

        # Monkeypatch MAX_FILE_BYTES to 10 bytes for this test
        original = mod.MAX_FILE_BYTES
        mod.MAX_FILE_BYTES = 10

        try:
            root = tmp_path / "root"
            ws = tmp_path / "ws"
            store = CheckpointStore(root)

            big = ws / "big.bin"
            _write(big, b"A" * 20)  # 20 bytes > 10

            step = store.begin("run-h", ws, ["big.bin"])
            assert step == 1

            store.finish("run-h", step, ws)

            steps = store.steps("run-h")
            assert len(steps) == 1
            skipped = steps[0]["skipped"]
            assert "big.bin" in skipped

            # The snapshot files/ dir should NOT contain big.bin
            snap_dir = root / "run-h" / str(step) / "files"
            assert not (snap_dir / "big.bin").exists()
        finally:
            mod.MAX_FILE_BYTES = original


# ---------------------------------------------------------------------------
# 6. Run budget error (monkeypatch MAX_RUN_BYTES small)
# ---------------------------------------------------------------------------

class TestRunBudget:
    def test_run_budget_exceeded(self, tmp_path: Path) -> None:
        from faraday_ops.workbench import checkpoint as mod
        from faraday_ops.workbench.checkpoint import CheckpointStore, CheckpointError

        original = mod.MAX_RUN_BYTES
        mod.MAX_RUN_BYTES = 10  # tiny budget

        try:
            root = tmp_path / "root"
            ws = tmp_path / "ws"
            store = CheckpointStore(root)

            f = ws / "f.txt"
            _write(f, b"A" * 20)  # exceeds budget

            with pytest.raises(CheckpointError, match="run snapshot budget spent"):
                store.begin("run-i", ws, ["f.txt"])

            # Verify nothing was recorded
            assert not (root / "run-i").exists()
        finally:
            mod.MAX_RUN_BYTES = original


# ---------------------------------------------------------------------------
# 7. Restoring twice is a no-op the second time
# ---------------------------------------------------------------------------

class TestDoubleRestore:
    def test_second_restore_is_noop(self, tmp_path: Path) -> None:
        from faraday_ops.workbench.checkpoint import CheckpointStore

        root = tmp_path / "root"
        ws = tmp_path / "ws"
        store = CheckpointStore(root)

        f = ws / "f.txt"
        _write(f, "original\n")

        step = store.begin("run-j", ws, ["f.txt"])
        _write(f, "modified\n")
        store.finish("run-j", step, ws)

        r1 = store.restore("run-j", ws, force=True)
        assert "f.txt" in r1["restored"]

        r2 = store.restore("run-j", ws, force=True)
        # Second restore should find nothing to do (already restored)
        assert r2["restored"] == []


# ---------------------------------------------------------------------------
# 8. Empty directories created by the run are removed but workspace is not
# ---------------------------------------------------------------------------

class TestEmptyDirCleanup:
    def test_empty_dirs_removed(self, tmp_path: Path) -> None:
        """A directory the run created goes with its file; the workspace and older directories stay."""
        from faraday_ops.workbench.checkpoint import CheckpointStore

        root = tmp_path / "root"
        ws = tmp_path / "ws"
        _write(ws / "keep.txt", "stay\n")
        (ws / "older_empty").mkdir()
        store = CheckpointStore(root)

        step = store.begin("run-k", ws, ["made/inside/temp.txt"])
        _write(ws / "made" / "inside" / "temp.txt", "run output\n")
        store.finish("run-k", step, ws)

        store.restore("run-k", ws)
        assert not (ws / "made").exists(), "the directories the run created should be removed"
        assert (ws / "older_empty").is_dir(), "a directory that existed before the run is not the run's to remove"
        assert (ws / "keep.txt").exists() and ws.is_dir()


# ---------------------------------------------------------------------------
# 9. Prune removes only old runs (pass `now`)
# ---------------------------------------------------------------------------

class TestPrune:
    def test_prune_removes_old_runs(self, tmp_path: Path) -> None:
        from faraday_ops.workbench.checkpoint import CheckpointStore

        root = tmp_path / "root"
        store = CheckpointStore(root)

        # Create an old run (manually set mtime)
        old_run_files = root / "old-run" / "1" / "files"
        old_run_files.mkdir(parents=True)
        (root / "old-run" / "1" / "manifest.json").write_text("{}")
        old_dir = root / "old-run"

        now = datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc)

        # Old run is > 14 days before now — set mtime on the manifest file
        mp = root / "old-run" / "1" / "manifest.json"
        os.utime(str(mp), (now.timestamp() - 86400 * 20, now.timestamp() - 86400 * 20))

        count = store.prune(older_than_days=14.0, now=now)
        assert count == 1
        assert not old_dir.exists()


# ---------------------------------------------------------------------------
# 10. Steps listing returns correct structure
# ---------------------------------------------------------------------------

class TestSteps:
    def test_steps_structure(self, tmp_path: Path) -> None:
        from faraday_ops.workbench.checkpoint import CheckpointStore

        root = tmp_path / "root"
        ws = tmp_path / "ws"
        store = CheckpointStore(root)

        f = ws / "f.txt"
        _write(f, "v1\n")

        step1 = store.begin("run-l", ws, ["f.txt"])
        _write(f, "v2\n")
        store.finish("run-l", step1, ws)

        steps = store.steps("run-l")
        assert len(steps) == 1
        s = steps[0]
        assert s["step"] == step1
        assert "paths" in s
        assert "at" in s
        assert "skipped" in s
        assert "restored" in s


# ---------------------------------------------------------------------------
# 11. Path like "src/app/main.py" with text "python 3.12" round-trips byte-for-byte
# ---------------------------------------------------------------------------

class TestPathRoundTrip:
    def test_nested_path_roundtrip(self, tmp_path: Path) -> None:
        from faraday_ops.workbench.checkpoint import CheckpointStore

        root = tmp_path / "root"
        ws = tmp_path / "ws"
        store = CheckpointStore(root)

        f = ws / "src" / "app" / "main.py"
        _write(f, "python 3.12")

        rel = str(f.relative_to(ws))
        step = store.begin("run-m", ws, [rel])
        assert step == 1

        # Modify the file
        _write(f, "python 4.0\n")
        store.finish("run-m", step, ws)

        result = store.restore("run-m", ws, force=True)
        assert rel in result["restored"]
        assert f.read_bytes() == b"python 3.12"


# ---------------------------------------------------------------------------
# 12. Manifest is written atomically (write temp + os.replace)
#    We verify by checking the manifest exists and has valid JSON after finish.
# ---------------------------------------------------------------------------

class TestManifestAtomicity:
    def test_manifest_exists_and_valid(self, tmp_path: Path) -> None:
        import json
        from faraday_ops.workbench.checkpoint import CheckpointStore

        root = tmp_path / "root"
        ws = tmp_path / "ws"
        store = CheckpointStore(root)

        f = ws / "f.txt"
        _write(f, "data\n")

        step = store.begin("run-n", ws, ["f.txt"])
        store.finish("run-n", step, ws)

        manifest_path = root / "run-n" / str(step) / "manifest.json"
        assert manifest_path.exists()
        data = json.loads(manifest_path.read_text())
        assert "paths" in data


# ---------------------------------------------------------------------------
# 13. Restore with binary file — diff should be empty for binary
# ---------------------------------------------------------------------------

class TestBinaryDiff:
    def test_binary_file_no_diff(self, tmp_path: Path) -> None:
        from faraday_ops.workbench.checkpoint import CheckpointStore

        root = tmp_path / "root"
        ws = tmp_path / "ws"
        store = CheckpointStore(root)

        f = ws / "blob.bin"
        _write(f, b"\x00\x01\x02\xff")

        step = store.begin("run-o", ws, ["blob.bin"])
        # Modify after finish so it gets refused
        _write(f, b"\xff\xfe\xfd\xfc")
        store.finish("run-o", step, ws)

        # Owner edits again
        _write(f, b"\x10\x20\x30\x40")

        result = store.restore("run-o", ws, force=False)
        refused = [r for r in result["refused"] if r["path"] == "blob.bin"]
        assert len(refused) == 1
        assert refused[0]["diff"] == ""  # binary → empty diff


# ---------------------------------------------------------------------------
# Defects found in review of the first version
# ---------------------------------------------------------------------------

def _run_step(store, run: str, ws: Path, writes: dict[str, str | None]) -> int:
    """begin -> apply the writes (None deletes) -> finish, like an approved write batch."""
    step = store.begin(run, ws, list(writes))
    for rel, content in writes.items():
        if content is None:
            (ws / rel).unlink()
        else:
            _write(ws / rel, content)
    store.finish(run, step, ws)
    return step


def test_restore_removes_only_the_directories_the_run_created(tmp_path: Path) -> None:
    from faraday_ops.workbench.checkpoint import CheckpointStore

    ws = tmp_path / "ws"
    (ws / "keep" / "empty").mkdir(parents=True)
    (ws / ".git" / "refs" / "heads").mkdir(parents=True)  # git needs empty directories like this one
    (ws / "pre").mkdir()
    _write(ws / "a.txt", "v1")
    store = CheckpointStore(tmp_path / "root")

    _run_step(store, "r", ws, {"a.txt": "v2", "new/sub/created.txt": "x", "pre/f.txt": "y"})
    result = store.restore("r", ws)

    assert (ws / "a.txt").read_text() == "v1"
    assert not (ws / "new").exists()  # the run made it, so rollback removes it
    assert (ws / "pre").is_dir() and not (ws / "pre" / "f.txt").exists()  # it existed before the run
    assert (ws / "keep" / "empty").is_dir() and (ws / ".git" / "refs" / "heads").is_dir()
    assert sorted(result["restored"]) == ["a.txt", "new/sub/created.txt", "pre/f.txt"]


def test_a_created_file_edited_since_is_refused_not_deleted(tmp_path: Path) -> None:
    from faraday_ops.workbench.checkpoint import CheckpointStore

    ws = tmp_path / "ws"
    ws.mkdir()
    store = CheckpointStore(tmp_path / "root")
    _run_step(store, "r", ws, {"made.txt": "from the run\n"})
    (ws / "made.txt").write_text("the owner kept working on it\n")

    result = store.restore("r", ws)
    assert (ws / "made.txt").read_text() == "the owner kept working on it\n"
    assert [r["path"] for r in result["refused"]] == ["made.txt"]

    assert store.restore("r", ws, force=True)["restored"] == ["made.txt"]
    assert not (ws / "made.txt").exists()


def test_a_second_restore_does_not_refuse_what_the_first_already_restored(tmp_path: Path) -> None:
    from faraday_ops.workbench.checkpoint import CheckpointStore

    ws = tmp_path / "ws"
    _write(ws / "a.txt", "a1")
    _write(ws / "b.txt", "b1")
    store = CheckpointStore(tmp_path / "root")
    _run_step(store, "r", ws, {"a.txt": "a2", "b.txt": "b2"})
    (ws / "a.txt").write_text("a-by-owner")

    first = store.restore("r", ws)
    assert first["restored"] == ["b.txt"] and [r["path"] for r in first["refused"]] == ["a.txt"]
    second = store.restore("r", ws)
    assert second["restored"] == [] and [r["path"] for r in second["refused"]] == ["a.txt"]  # b.txt is not refused
    assert (ws / "b.txt").read_text() == "b1"


def test_a_refusal_in_a_newer_step_does_not_stop_older_steps_being_marked_restored(tmp_path: Path) -> None:
    from faraday_ops.workbench.checkpoint import CheckpointStore

    ws = tmp_path / "ws"
    _write(ws / "x.txt", "x1")
    _write(ws / "y.txt", "y1")
    store = CheckpointStore(tmp_path / "root")
    _run_step(store, "r", ws, {"x.txt": "x2"})
    _run_step(store, "r", ws, {"y.txt": "y2"})
    (ws / "y.txt").write_text("y-by-owner")

    store.restore("r", ws)
    state = {s["step"]: s["restored"] for s in store.steps("r")}
    assert state == {1: True, 2: False}
    assert (ws / "x.txt").read_text() == "x1"


def test_a_forced_restore_recreates_a_directory_the_owner_deleted(tmp_path: Path) -> None:
    import shutil

    from faraday_ops.workbench.checkpoint import CheckpointStore

    ws = tmp_path / "ws"
    _write(ws / "a" / "b" / "f.txt", "v1")
    store = CheckpointStore(tmp_path / "root")
    _run_step(store, "r", ws, {"a/b/f.txt": "v2"})
    shutil.rmtree(ws / "a")

    assert [r["path"] for r in store.restore("r", ws)["refused"]] == ["a/b/f.txt"]  # deleted since: not silently undone
    assert store.restore("r", ws, force=True)["restored"] == ["a/b/f.txt"]
    assert (ws / "a" / "b" / "f.txt").read_text() == "v1"


@pytest.mark.parametrize("bad", ["../evil", "a/../../evil", "/abs", "with/slash", ""])
def test_run_ids_cannot_escape_the_root(tmp_path: Path, bad: str) -> None:
    from faraday_ops.workbench.checkpoint import CheckpointError, CheckpointStore

    ws = tmp_path / "ws"
    _write(ws / "a.txt", "x")
    store = CheckpointStore(tmp_path / "root")
    with pytest.raises(CheckpointError):
        store.begin(bad, ws, ["a.txt"])
    with pytest.raises(CheckpointError):
        store.restore(bad, ws)
    assert not (tmp_path / "evil").exists()


def test_steps_ignores_stray_directories(tmp_path: Path) -> None:
    from faraday_ops.workbench.checkpoint import CheckpointStore

    ws = tmp_path / "ws"
    _write(ws / "a.txt", "x")
    store = CheckpointStore(tmp_path / "root")
    _run_step(store, "r", ws, {"a.txt": "y"})
    (tmp_path / "root" / "r" / "notes").mkdir()
    assert [s["step"] for s in store.steps("r")] == [1]


# ---------------------------------------------------------------------------
# Defects found by an independent review of the first rollback version
# ---------------------------------------------------------------------------

def test_a_missing_snapshot_refuses_instead_of_deleting_the_file(tmp_path: Path) -> None:
    import shutil

    from faraday_ops.workbench.checkpoint import CheckpointStore

    ws = tmp_path / "ws"
    _write(ws / "keep.txt", "original\n")
    store = CheckpointStore(tmp_path / "root")
    step = store.begin("r", ws, ["keep.txt"])
    _write(ws / "keep.txt", "changed by the run\n")
    store.finish("r", step, ws)
    shutil.rmtree(tmp_path / "root" / "r" / str(step) / "files")  # the backup copy is lost

    result = store.restore("r", ws)
    assert (ws / "keep.txt").read_text() == "changed by the run\n"  # nothing deleted, nothing guessed
    assert [r["path"] for r in result["refused"]] == ["keep.txt"] and "snapshot missing" in result["refused"][0]["reason"]


def test_a_write_that_was_never_finished_is_not_undone_over_the_owners_edit(tmp_path: Path) -> None:
    from faraday_ops.workbench.checkpoint import CheckpointStore

    ws = tmp_path / "ws"
    _write(ws / "a.txt", "original\n")
    store = CheckpointStore(tmp_path / "root")
    store.begin("r", ws, ["a.txt"])  # finish() is never called: the process died mid-write
    (ws / "a.txt").write_text("the owner kept working on it\n")

    result = store.restore("r", ws)
    assert (ws / "a.txt").read_text() == "the owner kept working on it\n"
    assert "did not finish" in result["refused"][0]["reason"]
    assert store.restore("r", ws, force=True)["restored"] == ["a.txt"]
    assert (ws / "a.txt").read_text() == "original\n"


def test_a_checkpoint_is_bound_to_the_workspace_it_was_taken_in(tmp_path: Path) -> None:
    from faraday_ops.workbench.checkpoint import CheckpointError, CheckpointStore

    ws, other = tmp_path / "ws", tmp_path / "other"
    _write(ws / "a.txt", "v1\n")
    _write(other / "a.txt", "v-other\n")
    store = CheckpointStore(tmp_path / "root")
    step = store.begin("r", ws, ["a.txt"])
    _write(ws / "a.txt", "v2\n")
    store.finish("r", step, ws)

    assert store.workspace_of("r") == ws.resolve()
    with pytest.raises(CheckpointError, match="taken in"):
        store.restore("r", other)
    assert (other / "a.txt").read_text() == "v-other\n"
    assert store.restore("r", ws)["restored"] == ["a.txt"]


def test_a_restore_path_is_the_resolved_one_so_it_cannot_be_swapped_after_the_check(tmp_path):
    from faraday_ops.workbench.checkpoint import _safe_relative

    workspace = (tmp_path / "ws").resolve()
    (workspace / "real").mkdir(parents=True)
    (workspace / "alias").symlink_to(workspace / "real")
    assert _safe_relative(workspace, "alias/f.txt") == workspace / "real" / "f.txt"
