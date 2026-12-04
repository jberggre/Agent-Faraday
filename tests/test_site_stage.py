"""A site's staging branch: edits land in a worktree on their own branch, and merging asks first and never pushes."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from faraday_ops.workbench import site_stage


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(repo), *args],
        capture_output=True, text=True, check=True,
    )
    return done.stdout.strip()


@pytest.fixture
def site(tmp_path: Path) -> Path:
    root = tmp_path / "site"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "index.html").write_text("<h1>Hello</h1>\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "first")
    return root


def test_start_makes_a_staging_branch_in_its_own_folder_and_leaves_the_site_alone(site):
    info = site_stage.start(site)
    assert info["branch"] == "faraday/conv-staging"
    staging = Path(info["path"])
    assert staging.is_dir() and staging != site
    assert git(site, "rev-parse", "--abbrev-ref", "HEAD") == "main"  # the live folder is not switched
    assert (staging / "index.html").read_text() == "<h1>Hello</h1>\n"


def test_start_twice_reuses_the_same_branch(site):
    assert site_stage.start(site)["path"] == site_stage.start(site)["path"]


def test_an_edit_in_staging_does_not_touch_the_live_folder_until_merged(site):
    info = site_stage.start(site)
    (Path(info["path"]) / "index.html").write_text("<h1>Hello there</h1>\n")
    site_stage.commit(site, "Change the heading")
    assert (site / "index.html").read_text() == "<h1>Hello</h1>\n"


def test_the_diff_shows_the_change_and_names_it_with_a_digest(site):
    info = site_stage.start(site)
    (Path(info["path"]) / "index.html").write_text("<h1>Hello there</h1>\n")
    site_stage.commit(site, "Change the heading")
    shown = site_stage.diff(site)
    assert shown["files"] == ["index.html"]
    assert "+<h1>Hello there</h1>" in shown["diff"]
    assert shown["digest"]
    assert site_stage.diff(site)["digest"] == shown["digest"]


def test_merge_without_confirmation_changes_nothing(site):
    info = site_stage.start(site)
    (Path(info["path"]) / "index.html").write_text("<h1>New</h1>\n")
    site_stage.commit(site, "x")
    shown = site_stage.diff(site)
    result = site_stage.merge(site, shown["digest"], confirmed=False)
    assert result["ok"] is False
    assert (site / "index.html").read_text() == "<h1>Hello</h1>\n"


def test_merge_with_a_digest_that_is_not_the_diff_shown_is_refused(site):
    info = site_stage.start(site)
    (Path(info["path"]) / "index.html").write_text("<h1>New</h1>\n")
    site_stage.commit(site, "x")
    result = site_stage.merge(site, "0" * 64, confirmed=True)
    assert result["ok"] is False
    assert (site / "index.html").read_text() == "<h1>Hello</h1>\n"


def test_a_confirmed_merge_lands_the_edit_on_the_current_branch(site):
    info = site_stage.start(site)
    (Path(info["path"]) / "index.html").write_text("<h1>New</h1>\n")
    site_stage.commit(site, "x")
    shown = site_stage.diff(site)
    result = site_stage.merge(site, shown["digest"], confirmed=True)
    assert result["ok"] is True
    assert (site / "index.html").read_text() == "<h1>New</h1>\n"
    assert git(site, "rev-parse", "--abbrev-ref", "HEAD") == "main"


def test_after_a_merge_the_staging_folder_is_gone_so_the_next_edit_starts_from_the_new_live_site(site):
    info = site_stage.start(site)
    (Path(info["path"]) / "index.html").write_text("<h1>New</h1>\n")
    site_stage.commit(site, "x")
    site_stage.merge(site, site_stage.diff(site)["digest"], confirmed=True)
    assert site_stage.status(site) is None
    assert not Path(info["path"]).exists()
    assert "faraday/conv-staging" not in git(site, "branch", "--list")


def test_nothing_is_pushed_and_no_remote_is_needed(site):
    info = site_stage.start(site)
    (Path(info["path"]) / "index.html").write_text("<h1>New</h1>\n")
    site_stage.commit(site, "x")
    shown = site_stage.diff(site)
    assert site_stage.merge(site, shown["digest"], confirmed=True)["ok"] is True
    assert git(site, "remote") == ""
    source = Path(site_stage.__file__).read_text()
    assert '"push"' not in source and "'push'" not in source


def test_a_site_that_is_not_a_git_project_cannot_be_staged(tmp_path):
    folder = tmp_path / "plain"
    folder.mkdir()
    (folder / "index.html").write_text("x")
    with pytest.raises(site_stage.StageError):
        site_stage.start(folder)


def test_discard_removes_the_staging_folder_and_branch(site):
    info = site_stage.start(site)
    (Path(info["path"]) / "index.html").write_text("<h1>New</h1>\n")
    site_stage.discard(site)
    assert not Path(info["path"]).exists()
    assert site_stage.status(site) is None
    assert "faraday/conv-staging" not in git(site, "branch")
