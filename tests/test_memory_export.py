import os
import stat

import pytest

from faraday_ops import memory_export as me
from faraday_ops import memoryfiles


@pytest.fixture
def fhome(tmp_path):
    home = tmp_path / "fhome"
    home.mkdir()
    return home


def _block(fhome, user="Prefers short answers.", memory="Box runs Linux."):
    if user:
        memoryfiles.write("USER.md", user, home=fhome)
    if memory:
        memoryfiles.write("MEMORY.md", memory, home=fhome)
    return me.render({}, home=fhome)


def test_render_carries_both_markers_and_both_memory_files(fhome):
    block = _block(fhome)
    assert block.startswith(me.START) and block.endswith(me.END)
    assert "## Profile" in block and "## USER.md" in block and "## MEMORY.md" in block
    assert "Prefers short answers." in block and "Box runs Linux." in block


def test_render_omits_an_empty_memory_file(fhome):
    block = _block(fhome, memory="")
    assert "## USER.md" in block
    assert "## MEMORY.md" not in block


def test_render_uses_the_bounded_copy_and_keeps_the_truncation_note(fhome):
    path = memoryfiles.path_for("MEMORY.md", home=fhome)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("word " * 1200)
    block = me.render({}, home=fhome)
    assert "[truncated: this file exceeds the 800-token memory budget" in block
    assert len(block) < 800 * 4 + 1500


def test_apply_appends_to_a_file_without_markers_and_keeps_its_text(tmp_path, fhome):
    target = tmp_path / "AGENTS.md"
    target.write_text("# Mine\nkeep me\n", encoding="utf-8")
    block = _block(fhome)
    result = me.apply(target, block)
    text = target.read_text(encoding="utf-8")
    assert result["state"] == "updated"
    assert text.startswith("# Mine\nkeep me\n\n" + me.START)
    assert text.endswith(me.END + "\n")


def test_apply_replaces_only_the_marked_region(tmp_path, fhome):
    target = tmp_path / "CLAUDE.md"
    target.write_text("before\n" + me.START + "\nold\n" + me.END + "\nafter\n", encoding="utf-8")
    block = _block(fhome)
    me.apply(target, block)
    assert target.read_text(encoding="utf-8") == "before\n" + block + "\nafter\n"


def test_apply_twice_is_byte_identical(tmp_path, fhome):
    target = tmp_path / "AGENTS.md"
    block = _block(fhome)
    assert me.apply(target, block)["state"] == "created"
    first = target.read_bytes()
    assert me.apply(target, block)["state"] == "unchanged"
    assert target.read_bytes() == first


def test_apply_creates_a_missing_file_with_the_header_comment(tmp_path, fhome):
    target = tmp_path / "new.md"
    block = _block(fhome)
    result = me.apply(target, block)
    lines = target.read_text(encoding="utf-8").splitlines()
    assert result["state"] == "created"
    assert lines[0].startswith("<!--") and lines[0].endswith("-->")
    assert lines[1] == "" and lines[2] == me.START
    assert stat.S_IMODE(target.stat().st_mode) == 0o644


def test_apply_refuses_a_symlinked_target(tmp_path, fhome):
    real = tmp_path / "real.md"
    real.write_text("x\n", encoding="utf-8")
    link = tmp_path / "link.md"
    link.symlink_to(real)
    with pytest.raises(me.ExportError):
        me.apply(link, _block(fhome))
    assert real.read_text(encoding="utf-8") == "x\n"


def test_apply_refuses_a_missing_parent_directory(tmp_path, fhome):
    target = tmp_path / "nope" / "AGENTS.md"
    with pytest.raises(me.ExportError):
        me.apply(target, _block(fhome))
    assert not (tmp_path / "nope").exists()


def test_apply_refuses_a_secret_shaped_line_and_writes_nothing(tmp_path, fhome):
    target = tmp_path / "AGENTS.md"
    block = _block(fhome, user="api_key = abcdefgh12345678")
    with pytest.raises(me.ExportError) as err:
        me.apply(target, block)
    assert "AGENTS.md" in str(err.value)
    assert not target.exists()


def test_check_reports_ok_stale_and_missing(tmp_path, fhome):
    target = tmp_path / "AGENTS.md"
    block = _block(fhome)
    assert me.check(target, block) == "missing"
    me.apply(target, block)
    assert me.check(target, block) == "ok"
    memoryfiles.write("USER.md", "Changed.", home=fhome)
    assert me.check(target, me.render({}, home=fhome)) == "stale"
    target.write_text("no block\n", encoding="utf-8")
    assert me.check(target, block) == "missing"
