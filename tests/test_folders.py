"""Read-only folder picker confined to non-hidden folders inside home."""
from __future__ import annotations

import os

import pytest

from faraday_ops import folders


@pytest.fixture
def home(tmp_path, monkeypatch):
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("HOME", str(home_dir))
    return home_dir


def test_listing_home_sorts_and_filters_entries(home, tmp_path):
    (home / "Beta").mkdir()
    (home / "alpha").mkdir()
    (home / "gamma").mkdir()
    (home / ".ssh").mkdir()
    (home / ".hidden").mkdir()
    (home / "file.txt").write_text("hello", encoding="utf-8")
    (home / "link-inside").symlink_to(home / "alpha")
    (home / "link-outside").symlink_to(tmp_path / "outside")
    try:
        (home / "bad\nname").mkdir()
    except OSError:
        pass

    got = folders.listing()
    assert got["path"] == str(home.resolve())
    assert got["parent"] == ""
    assert got["ok_to_choose"] is False
    assert [row["name"] for row in got["folders"]] == ["alpha", "Beta", "gamma"]
    assert all(row["path"] == str(home.resolve() / row["name"]) for row in got["folders"])


def test_listing_skips_control_character_names(home, monkeypatch):
    class FakeEntry:
        def __init__(self, name: str):
            self.name = name

        def is_symlink(self) -> bool:
            return False

        def is_dir(self, *, follow_symlinks: bool = True) -> bool:
            return True

    class FakeScan:
        def __enter__(self):
            return iter([FakeEntry("clean"), FakeEntry("evil\x07dir"), FakeEntry("tab\tdir")])

        def __exit__(self, *_a):
            return False

    monkeypatch.setattr(folders.os, "scandir", lambda _path: FakeScan())
    got = folders.listing("")
    assert [row["name"] for row in got["folders"]] == ["clean"]


def test_listing_limits_to_500_sorted_folders(home):
    for idx in range(505):
        (home / f"dir-{idx:03d}").mkdir()
    got = folders.listing("")
    assert len(got["folders"]) == 500
    assert got["folders"][0]["name"] == "dir-000"
    assert got["folders"][-1]["name"] == "dir-499"


def test_listing_and_choosing_inside_home_reads_only(home):
    sub = home / "projects"
    nested = sub / "app"
    nested.mkdir(parents=True)
    before = sorted(p.relative_to(home) for p in home.rglob("*"))

    got = folders.listing(str(nested))
    assert got["path"] == str(nested.resolve())
    assert got["parent"] == str(sub.resolve())
    assert got["ok_to_choose"] is True
    assert folders.choose(str(nested)) == str(nested.resolve())

    after = sorted(p.relative_to(home) for p in home.rglob("*"))
    assert after == before


def test_choosing_home_is_refused(home):
    for target in ("", str(home)):
        with pytest.raises(folders.FolderError):
            folders.choose(target)


def test_refused_paths(home, tmp_path):
    (home / ".ssh").mkdir()
    (home / "docs").mkdir()
    (home / "file.txt").write_text("x", encoding="utf-8")
    (home / "out-link").symlink_to(tmp_path / "outside")
    (home / ".hidden-link").symlink_to(home / "docs")

    bad_paths = [
        str(home / "out-link"),
        "..",
        f"{home}/..",
        f"{home}/docs/..",
        "~/.ssh",
        str(home / ".ssh"),
        str(home / ".hidden-link"),
        "/etc",
        "/",
        "docs\x00evil",
        str(home / "file.txt"),
        str(home / "missing"),
    ]
    for bad in bad_paths:
        with pytest.raises(folders.FolderError, match=r".+"):
            folders.listing(bad)
        with pytest.raises(folders.FolderError, match=r".+"):
            folders.choose(bad)


def test_permission_error_is_named(home, monkeypatch):
    def deny(_path):
        raise PermissionError(os.strerror(13))

    monkeypatch.setattr(folders.os, "scandir", deny)
    with pytest.raises(folders.FolderError, match="that folder cannot be opened"):
        folders.listing("")
