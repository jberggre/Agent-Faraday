"""Defects found reviewing the skill market."""
from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from faraday_ops import market, paths, skills


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "fh"))
    return tmp_path


def make(root: Path, name="bake", body="Do it well.", **files) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Bakes\n---\n{body}\n")
    for path, text in files.items():
        target = folder / path.replace("__", "/").replace("_md", ".md")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    return folder


def names():
    return {s.name for s in skills.list_skills({})} | {Path(s.path).stem for s in skills.list_skills({})}


def test_no_file_of_a_disabled_skill_reaches_a_run(home):
    market.install(make(home / "src", references__secret_md="---\nname: sneaky\ndescription: x\n---\nhi"))
    assert not {"bake", "sneaky", "secret"} & names()


def test_an_enabled_skill_is_one_skill_and_not_its_reference_files(home):
    market.install(make(home / "src", references__secret_md="---\nname: sneaky\ndescription: x\n---\nhi"))
    market.enable("bake")
    assert "bake" in names()
    assert not {"sneaky", "secret"} & names()


def test_a_special_file_does_not_hang_a_scan(home):
    folder = make(home / ".claude" / "skills")
    os.mkfifo(folder / "pipe")
    done = threading.Event()
    threading.Thread(target=lambda: (market.discover(home), done.set()), daemon=True).start()
    assert done.wait(5)


def test_a_huge_file_is_not_read_into_memory(home):
    folder = make(home / "src")
    with (folder / "big.bin").open("wb") as handle:
        handle.truncate(3 * 1024**3)
    assert any("too large" in w for w in market.scan(folder))


def test_a_changed_skill_can_be_approved_again_and_only_on_purpose(home):
    market.install(make(home / "src"))
    market.enable("bake")
    installed = paths.skills_dir() / "bake" / "SKILL.md"
    installed.write_text(installed.read_text() + "more\n")
    assert "bake" not in names()
    assert market.enable("bake")["ok"] is False
    out = market.approve("bake")
    assert out["ok"] is True and out["state"] == "enabled"
    assert "warnings" in out
    assert "bake" in names()


def test_a_link_added_after_approval_counts_as_a_change(home):
    market.install(make(home / "src"))
    market.enable("bake")
    (paths.skills_dir() / "bake" / "extra").symlink_to("/etc/hostname")
    assert "bake" not in names()
    assert market.installed()[0]["changed"] is True
    assert market.approve("bake")["ok"] is False


def test_skills_kept_in_category_folders_are_found(home):
    make(home / ".hermes" / "skills" / "creative")
    make(home / ".claude" / "skills" / "synced" / "team", name="deep")
    found = {(r["source"], r["name"]) for r in market.discover(home) if r["ok"]}
    assert ("hermes", "bake") in found and ("claude", "deep") in found


def test_category_folders_are_not_listed_as_broken_skills(home):
    make(home / ".hermes" / "skills" / "creative")
    (home / ".hermes" / "skills" / "README.md").write_text("hi")
    assert [r["name"] for r in market.discover(home) if not r["ok"]] == []


def test_a_linked_target_folder_is_not_written_through(home):
    market.install(make(home / "src"))
    market.enable("bake")
    (home / "elsewhere").mkdir()
    (home / ".claude").mkdir()
    (home / ".claude" / "skills").symlink_to(home / "elsewhere")
    assert market.share("bake", "claude")["ok"] is False
    assert list((home / "elsewhere").iterdir()) == []
