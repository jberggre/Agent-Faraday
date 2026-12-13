"""Tests for the persistent Box verdict index and workspace scanner."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from faraday_ops.box.index import (
    INDEX_VERSION,
    SKIP_DIRS,
    BoxIndex,
    ScanReport,
    file_fingerprint,
    index_path,
    scan_workspace,
)


class TestFileFingerprint:
    """Test file_fingerprint stability and invalidation."""

    def test_fingerprint_stable_for_same_file(self, tmp_path: Path):
        f = tmp_path / "test.txt"
        f.write_text("hello", encoding="utf-8")
        fp1 = file_fingerprint(f)
        fp2 = file_fingerprint(f)
        assert fp1["realpath"] == fp2["realpath"]
        assert fp1["size"] == fp2["size"]
        assert fp1["mtime_ns"] == fp2["mtime_ns"]
        assert fp1["sha256_64k"] == fp2["sha256_64k"]

    def test_fingerprint_invalidated_on_content_change(self, tmp_path: Path):
        f = tmp_path / "test.txt"
        f.write_text("hello", encoding="utf-8")
        fp1 = file_fingerprint(f)
        # Preserve size and mtime but change content
        st = os.stat(f)
        f.write_text("world", encoding="utf-8")
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
        fp2 = file_fingerprint(f)
        # size and mtime should match, but sha256 should differ
        assert fp1["size"] == fp2["size"]
        assert fp1["mtime_ns"] == fp2["mtime_ns"]
        assert fp1["sha256_64k"] != fp2["sha256_64k"]

    def test_fingerprint_on_missing_file_raises(self, tmp_path: Path):
        with pytest.raises(OSError):
            file_fingerprint(tmp_path / "nonexistent.txt")


class TestBoxIndexLoad:
    """Test BoxIndex.load recovery from various failure modes."""

    def test_load_missing_file(self, tmp_path: Path):
        home = tmp_path / "fhome"
        idx = BoxIndex.load(home)
        assert idx._entries == {}

    def test_load_malformed_json(self, tmp_path: Path):
        home = tmp_path / "fhome"
        idx_file = index_path(home)
        idx_file.parent.mkdir(parents=True, exist_ok=True)
        idx_file.write_text("not json", encoding="utf-8")
        idx = BoxIndex.load(home)
        assert idx._entries == {}

    def test_load_wrong_version(self, tmp_path: Path):
        home = tmp_path / "fhome"
        idx_file = index_path(home)
        idx_file.parent.mkdir(parents=True, exist_ok=True)
        data = {"version": 999, "entries": {}}
        idx_file.write_text(json.dumps(data), encoding="utf-8")
        idx = BoxIndex.load(home)
        assert idx._entries == {}

    def test_load_non_dict_schema(self, tmp_path: Path):
        home = tmp_path / "fhome"
        idx_file = index_path(home)
        idx_file.parent.mkdir(parents=True, exist_ok=True)
        idx_file.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
        idx = BoxIndex.load(home)
        assert idx._entries == {}


class TestBoxIndexSave:
    """Test atomic save with correct permissions."""

    def test_save_creates_0700_dir_and_0600_file(self, tmp_path: Path):
        home = tmp_path / "fhome"
        idx = BoxIndex.load(home)
        f = tmp_path / "test.txt"
        f.write_text("hello", encoding="utf-8")
        from faraday_ops.box.policy import Verdict
        v = Verdict(True, "high", "secret content", "test")
        idx.put(f, v)
        saved_path = idx.save()
        assert saved_path.is_file()
        # Check directory permissions
        dir_stat = saved_path.parent.stat()
        assert oct(dir_stat.st_mode)[-3:] == "700"
        # Check file permissions
        file_stat = saved_path.stat()
        assert oct(file_stat.st_mode)[-3:] == "600"

    def test_save_and_reload(self, tmp_path: Path):
        home = tmp_path / "fhome"
        idx = BoxIndex.load(home)
        f = tmp_path / "test.txt"
        f.write_text("hello", encoding="utf-8")
        from faraday_ops.box.policy import Verdict
        v = Verdict(True, "high", "secret content", "test")
        idx.put(f, v)
        idx.save()
        # Reload
        idx2 = BoxIndex.load(home)
        v2 = idx2.get(f)
        assert v2 is not None
        assert v2.boxed == v.boxed
        assert v2.confidence == v.confidence
        assert v2.reason == v.reason
        assert v2.pattern == v.pattern


class TestBoxIndexGet:
    """Test BoxIndex.get cache hit and miss."""

    def test_get_returns_none_on_missing_file(self, tmp_path: Path):
        home = tmp_path / "fhome"
        idx = BoxIndex.load(home)
        v = idx.get(tmp_path / "nonexistent.txt")
        assert v is None

    def test_get_returns_none_on_fingerprint_mismatch(self, tmp_path: Path):
        home = tmp_path / "fhome"
        idx = BoxIndex.load(home)
        f = tmp_path / "test.txt"
        f.write_text("hello", encoding="utf-8")
        from faraday_ops.box.policy import Verdict
        v = Verdict(True, "high", "secret content", "test")
        idx.put(f, v)
        # Change content but preserve size and mtime
        st = os.stat(f)
        f.write_text("world", encoding="utf-8")
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
        v2 = idx.get(f)
        assert v2 is None


class TestBoxIndexPrune:
    """Test BoxIndex.prune."""

    def test_prune_no_op_when_under_limit(self, tmp_path: Path):
        home = tmp_path / "fhome"
        idx = BoxIndex.load(home)
        for i in range(5):
            f = tmp_path / f"file{i}.txt"
            f.write_text(f"content{i}", encoding="utf-8")
            from faraday_ops.box.policy import Verdict
            v = Verdict(False, "low", "not boxed")
            idx.put(f, v)
        removed = idx.prune(max_entries=10)
        assert removed == 0

    def test_prune_removes_oldest(self, tmp_path: Path):
        home = tmp_path / "fhome"
        idx = BoxIndex.load(home)
        from faraday_ops.box.policy import Verdict
        v = Verdict(False, "low", "not boxed")
        for i in range(10):
            f = tmp_path / f"file{i}.txt"
            f.write_text(f"content{i}", encoding="utf-8")
            idx.put(f, v)
            time.sleep(0.001)  # ensure different updated_at
        removed = idx.prune(max_entries=5)
        assert removed == 5
        assert len(idx._entries) == 5
        for i in range(5):
            assert str(tmp_path / f"file{i}.txt") not in idx._entries
        for i in range(5, 10):
            assert str(tmp_path / f"file{i}.txt") in idx._entries


class TestScanWorkspace:
    """Test scan_workspace caching, invalidation, and filtering."""

    def test_scan_caches_on_second_run(self, tmp_path: Path):
        ws = tmp_path / "workspace"
        ws.mkdir()
        home = tmp_path / "fhome"
        for i in range(3):
            f = ws / f"file{i}.txt"
            f.write_text(f"content{i}", encoding="utf-8")
        report1 = scan_workspace(ws, home=home)
        assert report1.scanned == 3
        assert report1.cached == 0
        report2 = scan_workspace(ws, home=home)
        assert report2.scanned == 0
        assert report2.cached == 3

    def test_scan_invalidates_modified_file(self, tmp_path: Path):
        ws = tmp_path / "workspace"
        ws.mkdir()
        home = tmp_path / "fhome"
        f = ws / "test.txt"
        f.write_text("hello", encoding="utf-8")
        report1 = scan_workspace(ws, home=home)
        assert report1.scanned == 1
        # Modify file
        time.sleep(0.01)
        f.write_text("world", encoding="utf-8")
        report2 = scan_workspace(ws, home=home)
        assert report2.scanned == 1
        assert report2.cached == 0

    def test_scan_ignores_skip_dirs(self, tmp_path: Path):
        ws = tmp_path / "workspace"
        ws.mkdir()
        home = tmp_path / "fhome"
        # Create files in skip dirs
        for skip_dir in [".git", ".venv", "__pycache__"]:
            d = ws / skip_dir
            d.mkdir()
            f = d / "file.txt"
            f.write_text("content", encoding="utf-8")
        # Create a file in workspace root
        f = ws / "test.txt"
        f.write_text("hello", encoding="utf-8")
        report = scan_workspace(ws, home=home)
        # Only the root file should be scanned
        assert report.scanned == 1
        assert len(report.items) == 1
        assert report.items[0]["path"] == "test.txt"

    def test_scan_ignores_escaping_symlinks(self, tmp_path: Path):
        ws = tmp_path / "workspace"
        ws.mkdir()
        home = tmp_path / "fhome"
        outside = tmp_path / "outside"
        outside.mkdir()
        secret = outside / "secret.txt"
        secret.write_text("secret", encoding="utf-8")
        # Create symlink inside workspace pointing outside
        link = ws / "escape"
        link.symlink_to(secret)
        # Create a real file
        f = ws / "test.txt"
        f.write_text("hello", encoding="utf-8")
        report = scan_workspace(ws, home=home)
        # The symlink should be skipped
        assert report.skipped >= 1
        # Only the real file should be scanned
        assert report.scanned == 1

    def test_scan_honors_refresh_flag(self, tmp_path: Path):
        ws = tmp_path / "workspace"
        ws.mkdir()
        home = tmp_path / "fhome"
        f = ws / "test.txt"
        f.write_text("hello", encoding="utf-8")
        report1 = scan_workspace(ws, home=home)
        assert report1.scanned == 1
        assert report1.cached == 0
        # Second run without refresh should cache
        report2 = scan_workspace(ws, home=home)
        assert report2.scanned == 0
        assert report2.cached == 1
        # Third run with refresh should re-scan
        report3 = scan_workspace(ws, home=home, refresh=True)
        assert report3.scanned == 1
        assert report3.cached == 0

    def test_scan_honors_max_files(self, tmp_path: Path):
        ws = tmp_path / "workspace"
        ws.mkdir()
        home = tmp_path / "fhome"
        for i in range(10):
            f = ws / f"file{i}.txt"
            f.write_text(f"content{i}", encoding="utf-8")
        report = scan_workspace(ws, home=home, max_files=5)
        # Should scan at most 5 files
        assert report.scanned <= 5
        assert len(report.items) <= 5


class TestScanReport:
    """Test ScanReport dataclass."""

    def test_scan_report_is_frozen(self):
        report = ScanReport(
            workspace="/test",
            scanned=1,
            cached=0,
            boxed_high=0,
            boxed_medium=0,
            not_boxed=1,
            skipped=0,
            took_s=0.1,
            items=[],
        )
        with pytest.raises(Exception):  # FrozenInstanceError
            report.scanned = 2

    def test_scan_report_fields(self):
        report = ScanReport(
            workspace="/test",
            scanned=1,
            cached=0,
            boxed_high=1,
            boxed_medium=0,
            not_boxed=0,
            skipped=0,
            took_s=0.1,
            items=[{"path": "test.txt", "confidence": "high", "reason": "secret content", "pattern": None}],
        )
        assert report.workspace == "/test"
        assert report.scanned == 1
        assert report.boxed_high == 1
        assert len(report.items) == 1


class TestConstants:
    """Test module constants."""

    def test_index_version(self):
        assert INDEX_VERSION == 1

    def test_skip_dirs_is_frozenset(self):
        assert isinstance(SKIP_DIRS, frozenset)
        assert ".git" in SKIP_DIRS
        assert ".venv" in SKIP_DIRS
        assert "__pycache__" in SKIP_DIRS

    def test_index_path(self, tmp_path: Path):
        home = tmp_path / "fhome"
        path = index_path(home)
        assert path == home / "box" / "index.json"