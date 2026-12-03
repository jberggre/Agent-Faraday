import os
import stat
import pytest
from faraday_ops import fsutil


def test_atomic_write_creates_parent_and_writes(tmp_path):
    p = tmp_path / "a" / "b.txt"
    fsutil.atomic_write_text(p, "hi")
    assert p.read_text() == "hi"


def test_new_file_defaults_to_0600(tmp_path):
    p = tmp_path / "new.txt"
    fsutil.atomic_write_text(p, "hi")
    mode = stat.S_IMODE(os.stat(p).st_mode)
    assert mode == 0o600


def test_rewrite_keeps_the_old_mode(tmp_path):
    p = tmp_path / "keep.txt"
    fsutil.atomic_write_text(p, "first")
    os.chmod(p, 0o640)
    fsutil.atomic_write_text(p, "second", mode=None)
    mode = stat.S_IMODE(os.stat(p).st_mode)
    assert mode == 0o640


def test_explicit_mode_wins(tmp_path):
    p = tmp_path / "mode.txt"
    fsutil.atomic_write_text(p, "x", mode=0o644)
    mode = stat.S_IMODE(os.stat(p).st_mode)
    assert mode == 0o644


def test_failed_replace_leaves_no_temp_file(monkeypatch, tmp_path):
    import faraday_ops.fsutil as mod

    def _raise(*a, **kw):
        raise OSError("boom")

    monkeypatch.setattr(mod.os, "replace", _raise)
    p = tmp_path / "fail.txt"
    with pytest.raises(OSError, match="boom"):
        fsutil.atomic_write_text(p, "data")
    contents = os.listdir(tmp_path)
    assert len(contents) == 0


def test_fsync_is_called(monkeypatch, tmp_path):
    import faraday_ops.fsutil as mod

    count = [0]

    def _counted(fd, *a, **kw):
        count[0] += 1
        return real_fsync(fd)

    real_fsync = os.fsync
    monkeypatch.setattr(mod.os, "fsync", _counted)
    p = tmp_path / "fs.txt"
    fsutil.atomic_write_text(p, "y")
    assert count[0] >= 1


def test_json_round_trip_and_default(tmp_path):
    p = tmp_path / "data.json"
    fsutil.write_json(p, {"b": 1, "a": 2}, mode=0o600)

    result = fsutil.read_json(p, {})
    assert result == {"b": 1, "a": 2}

    text = p.read_text()
    assert text.endswith("\n")
    # key 'a' appears before key 'b' in the file (sorted keys)
    pos_a = text.index('"a"')
    pos_b = text.index('"b"')
    assert pos_a < pos_b

    missing = tmp_path / "nope.json"
    assert fsutil.read_json(missing, {"default": True}) == {"default": True}

    bad = tmp_path / "bad.json"
    bad.write_text("not json")
    assert fsutil.read_json(bad, {"fallback": 1}) == {"fallback": 1}
