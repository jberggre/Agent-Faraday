"""Tests for the shared atomic_io helpers."""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import atomic_io


def test_the_three_modules_use_the_shared_helpers():
    from faraday_ops import account_watcher, morning_brief
    from faraday_ops.workbench import make_outputs

    assert account_watcher._atomic_write is atomic_io.write_text_atomic
    assert morning_brief._atomic_write is atomic_io.write_text_atomic
    assert account_watcher._data_dir is atomic_io.data_dir_from
    assert morning_brief._data_dir is atomic_io.data_dir_from
    assert make_outputs._data_dir is atomic_io.data_dir_from


def test_write_text_atomic_replaces_the_file_and_leaves_no_temp_file(tmp_path: Path):
    target = tmp_path / "out.txt"
    atomic_io.write_text_atomic(target, "one")
    atomic_io.write_text_atomic(target, "two")
    assert target.read_text(encoding="utf-8") == "two"
    assert list(tmp_path.glob("*.tmp")) == []


def test_write_text_atomic_makes_missing_folders(tmp_path: Path):
    target = tmp_path / "a" / "b" / "out.txt"
    atomic_io.write_text_atomic(target, "hello")
    assert target.read_text(encoding="utf-8") == "hello"


def test_a_failed_replace_keeps_the_old_file_and_removes_the_temp_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    target = tmp_path / "out.txt"
    atomic_io.write_text_atomic(target, "original")

    def _boom(*args, **kwargs):
        raise OSError("simulated failure")

    monkeypatch.setattr(atomic_io.os, "replace", _boom)
    with pytest.raises(OSError):
        atomic_io.write_text_atomic(target, "new content")

    assert target.read_text(encoding="utf-8") == "original"
    assert list(tmp_path.glob("*.tmp")) == []


def test_data_dir_from_prefers_paths_then_top_level_then_config(tmp_path: Path):
    a = str(tmp_path / "a")
    b = str(tmp_path / "b")

    assert atomic_io.data_dir_from({"paths": {"data_dir": a}, "data_dir": b}) == Path(a)
    assert atomic_io.data_dir_from({"data_dir": b}) == Path(b)
    assert atomic_io.data_dir_from({}) == Path(__import__("faraday_ops.config", fromlist=["data_dir"]).data_dir({}))
