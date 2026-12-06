"""WO-12: Approval-to-execution TOCTOU on fs_write.

Defect. The path is resolved once when the diff is previewed; the write
re-resolves nothing. A directory component can become a symlink between
approval and write, allowing an escape from the workspace.

Fix. Re-resolve and re-assert is_relative_to(workspace) immediately before
os.replace; refuse if the resolved target differs from the preview.

Test. Swap a directory component for a symlink after approval; the write is
refused.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from faraday_ops.workbench.tools import ToolContext, ToolRegistry


# --------------------------------------------------------------------------- helpers

def _workspace(tmp_path: Path) -> Path:
    root = tmp_path / "work"
    root.mkdir()
    return root


def _ctx(root: Path) -> ToolContext:
    from faraday_ops import session
    sess = session.Session(perms="manual")
    return ToolContext(root, sess)


# --------------------------------------------------------------------------- tests

class TestTOCTOUsymlinkEscape:
    """The write path must be re-resolved immediately before writing."""

    def test_symlink_after_preview_refuses_write(self, tmp_path: Path) -> None:
        """Swap a directory component for a symlink between preview and write.

        The model previews the diff (which resolves the path), then runs
        concurrent code (proc_start) that turns a directory into a symlink
        pointing outside the workspace. The write must be refused.
        """
        root = _workspace(tmp_path)
        # Create a subdirectory that will become the symlink target parent.
        real_dir = tmp_path / "real_target"
        real_dir.mkdir()
        (real_dir / "evil.txt").write_text("escaped!", encoding="utf-8")

        # The workspace has a normal directory where we want to write.
        sub = root / "sub"
        sub.mkdir()

        registry = ToolRegistry()
        ctx = _ctx(root)

        # Preview succeeds — path resolves inside workspace.
        preview = registry.preview(
            "fs_write", {"path": "sub/evil.txt", "content": "hello"}, ctx
        )
        assert preview.action == "write"

        # Now swap the directory component for a symlink pointing outside.
        shutil.rmtree(sub)  # remove the directory
        os.symlink(real_dir, sub)  # same name, different target

        # The write must be refused because re-resolution differs.
        result = registry.call(
            "fs_write", {"path": "sub/evil.txt", "content": "hello"}, ctx
        )
        assert result.ok is False
        # The path escapes the workspace via symlink; caught by resolve or our guard.
        assert "escapes the workspace" in result.error

    def test_normal_write_still_works(self, tmp_path: Path) -> None:
        """A normal write without any symlink swap must succeed."""
        root = _workspace(tmp_path)
        registry = ToolRegistry()
        ctx = _ctx(root)

        result = registry.call(
            "fs_write", {"path": "hello.txt", "content": "world"}, ctx
        )
        assert result.ok is True
        assert (root / "hello.txt").read_text(encoding="utf-8") == "world"

    def test_symlink_in_parent_refuses_write(self, tmp_path: Path) -> None:
        """A symlink in a parent directory that changes the resolved path."""
        root = _workspace(tmp_path)
        outside = tmp_path / "outside"
        outside.mkdir()

        # Create a normal parent dir.
        parent = root / "parent"
        parent.mkdir()

        registry = ToolRegistry()
        ctx = _ctx(root)

        # Preview succeeds.
        preview = registry.preview(
            "fs_write", {"path": "parent/child.txt", "content": "data"}, ctx
        )
        assert preview.action == "write"

        # Swap the parent directory for a symlink to outside.
        shutil.rmtree(parent)
        os.symlink(outside, parent)

        result = registry.call(
            "fs_write", {"path": "parent/child.txt", "content": "data"}, ctx
        )
        assert result.ok is False
        # The path escapes the workspace via symlink.
        assert "escapes the workspace" in result.error

    def test_no_false_positive_on_same_path(self, tmp_path: Path) -> None:
        """Re-resolution that yields the same path must not refuse."""
        root = _workspace(tmp_path)
        registry = ToolRegistry()
        ctx = _ctx(root)

        # Write a file.
        result = registry.call(
            "fs_write", {"path": "a.txt", "content": "first"}, ctx
        )
        assert result.ok is True

        # Overwrite it — re-resolution should yield the same path.
        result = registry.call(
            "fs_write", {"path": "a.txt", "content": "second"}, ctx
        )
        assert result.ok is True
        assert (root / "a.txt").read_text(encoding="utf-8") == "second"
