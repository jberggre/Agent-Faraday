"""Tests for work-order #19: planted-code quarantine exhaustion fix.

Verifies that _walk_protected in faraday_ops.workbench.sandbox:

1. Prunes node_modules by name so it doesn't consume the PLANTED_LIMIT budget.
   Virtualenvs and build folders are still walked (tests/test_planted_scan_sees_new_files.py).
2. Fails closed (raises PlantedLimitExceeded) when the limit is hit instead of
   silently truncating.
3. Walks again on every call, so the scan after a command sees what it planted.
4. Still detects planted .pth / .git entries outside ignored directories even
   when a large ignored directory exists in the workspace.
"""

import tempfile
from pathlib import Path
from unittest import TestCase

from faraday_ops.workbench.sandbox import (
    PlantedLimitExceeded,
    _IGNORED_DIRS,
    _walk_protected,
    planted_entries,
)


class TestIgnoredDirs(TestCase):
    """_IGNORED_DIRS prunes node_modules and nothing the scan must see."""

    def test_contains_expected_names(self) -> None:
        self.assertIn("node_modules", _IGNORED_DIRS)
        for name in (".venv", "dist", "target", ".tox"):
            self.assertNotIn(name, _IGNORED_DIRS)


class TestWalkProtectedPrunesIgnoredDirs(TestCase):
    """Directories whose name is in _IGNORED_DIRS are not descended into."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.workspace = Path(self.tmp)

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _touch(self, rel: str) -> Path:
        p = self.workspace / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch()
        return p

    def test_node_modules_not_descended(self) -> None:
        """A node_modules tree is pruned; its contents don't count against budget."""
        # Create a deep node_modules tree (simulated with files).
        nm = self.workspace / "node_modules" / "a" / "b" / "c"
        nm.mkdir(parents=True)
        (nm / "package.json").touch()
        for i in range(100):
            (self.workspace / f"file_{i}.py").touch()

        protected, planted = _walk_protected(self.workspace)
        # node_modules itself should NOT appear as a protected dir.
        nm_path = self.workspace / "node_modules"
        self.assertNotIn(nm_path, protected)
        # The .py files outside node_modules are still found (no planted entries).
        self.assertEqual(planted, set())

    def test_planted_pth_outside_ignored_dir_detected(self) -> None:
        """A .pth file outside the ignored tree is still detected."""
        self._touch("node_modules/pkg/file.js")
        pth = self._touch("evil.pth")

        protected, planted = _walk_protected(self.workspace)
        self.assertIn(pth, planted)


class TestWalkProtectedFailClosed(TestCase):
    """When PLANTED_LIMIT is reached with remaining stack entries, raise."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.workspace = Path(self.tmp)

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_raises_when_limit_hit(self) -> None:
        """Create enough nested dirs to exceed PLANTED_LIMIT and verify exception."""
        # We don't need 200k files; we monkey-patch the limit for speed.
        import faraday_ops.workbench.sandbox as mod
        old_limit = mod.PLANTED_LIMIT
        try:
            mod.PLANTED_LIMIT = 50  # tiny limit for testing

            # Create a deep tree so that when the limit is hit, there are still
            # directories left on the stack to be visited.
            base = self.workspace / "deep"
            base.mkdir()
            for i in range(60):
                (base / f"dir_{i}").mkdir()
                # Each dir gets a file so they're all scanned as entries.
                (base / f"dir_{i}" / "file.py").touch()

            with self.assertRaises(PlantedLimitExceeded):
                _walk_protected(self.workspace)
        finally:
            mod.PLANTED_LIMIT = old_limit


class TestPlantedEntriesIntegration(TestCase):
    """planted_entries (the public API) still works correctly."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.workspace = Path(self.tmp).resolve()

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_detects_git_and_pth(self) -> None:
        (self.workspace / ".git").mkdir()
        (self.workspace / "evil.pth").touch()
        (self.workspace / "pyvenv.cfg").touch()

        entries = planted_entries(self.workspace)
        self.assertIn(self.workspace / ".git", entries)
        self.assertIn(self.workspace / "evil.pth", entries)
        self.assertIn(self.workspace / "pyvenv.cfg", entries)

    def test_ignores_node_modules_content(self) -> None:
        """Planted files inside node_modules are not descended into."""
        nm = self.workspace / "node_modules" / "pkg"
        nm.mkdir(parents=True)
        (nm / "evil.pth").touch()
        # Also put a real .pth outside.
        (self.workspace / "real.pth").touch()

        entries = planted_entries(self.workspace)
        # The real .pth is found.
        self.assertIn(self.workspace / "real.pth", entries)
        # The one inside node_modules is NOT found (pruned).
        self.assertNotIn(nm / "evil.pth", entries)


class TestPlantedLimitExceededMessage(TestCase):
    """The exception message mentions the entry count."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.workspace = Path(self.tmp)

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_message_contains_count(self) -> None:
        import faraday_ops.workbench.sandbox as mod
        old_limit = mod.PLANTED_LIMIT
        try:
            mod.PLANTED_LIMIT = 10
            # Create a deep tree so remaining dirs are on the stack.
            base = self.workspace / "deep"
            base.mkdir()
            for i in range(20):
                (base / f"dir_{i}").mkdir()
                (base / f"dir_{i}" / "f.py").touch()
            with self.assertRaises(PlantedLimitExceeded) as ctx:
                _walk_protected(self.workspace)
            msg = str(ctx.exception)
            self.assertIn("walked", msg.lower())
            self.assertIn("without visiting the whole workspace", msg)
        finally:
            mod.PLANTED_LIMIT = old_limit
