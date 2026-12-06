"""The planted-code scan must see what a command plants, including inside a virtualenv.

e13ce90 cached the scan per workspace for the life of the process, so the scan after a
command returned the scan from before it and a planted file was never found. It also
skipped `.venv` and `.tox` by name, so the virtualenvs the scan protects were never seen.
"""

from __future__ import annotations

from pathlib import Path

from faraday_ops.workbench.sandbox import _walk_protected, planted_entries


def test_a_second_scan_sees_a_file_planted_after_the_first(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    before = planted_entries(tmp_path)
    (tmp_path / "evil.pth").write_text("import os\n", encoding="utf-8")
    after = planted_entries(tmp_path)
    assert (tmp_path / "evil.pth").resolve() in after - before


def test_a_dot_venv_is_protected(tmp_path: Path) -> None:
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "pyvenv.cfg").write_text("home = /usr\n", encoding="utf-8")
    protected, planted = _walk_protected(tmp_path)
    assert tmp_path / ".venv" in protected
    assert tmp_path / ".venv" / "pyvenv.cfg" in planted


def test_a_tox_virtualenv_is_protected(tmp_path: Path) -> None:
    env = tmp_path / ".tox" / "py312"
    env.mkdir(parents=True)
    (env / "pyvenv.cfg").write_text("home = /usr\n", encoding="utf-8")
    protected, _planted = _walk_protected(tmp_path)
    assert env in protected


def test_a_pth_planted_in_a_build_folder_is_found(tmp_path: Path) -> None:
    for folder in ("dist", "target"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "evil.pth").write_text("import os\n", encoding="utf-8")
    _protected, planted = _walk_protected(tmp_path)
    assert tmp_path / "dist" / "evil.pth" in planted
    assert tmp_path / "target" / "evil.pth" in planted
