"""Bringing a conversation's work back into the project: shown first, all or nothing, never over the owner's edits."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from faraday_ops.workbench import convtree
from tests.fs_names import SKIP_REASON, accepts_non_utf8_names
from test_convtree import ID, git, repo  # noqa: F401 - the fixture


def bring(root: Path, session_id: str = ID):
    return convtree.bring(root, session_id, convtree.offer(root, session_id).digest)


def stopped(root: Path, digest: str | None = None) -> str:
    with pytest.raises(convtree.Unavailable) as info:
        convtree.bring(root, ID, convtree.offer(root, ID).digest if digest is None else digest)
    return str(info.value)


def test_the_offer_shows_every_kind_of_change_and_writes_nothing(repo):  # noqa: F811
    (repo / "gone.txt").write_text("x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "m")
    tree = convtree.open(repo, ID)
    (tree.path / "a.txt").write_text("two\n")
    (tree.path / "new.txt").write_text("new\n")
    (tree.path / "gone.txt").unlink()
    before = git(tree.path, "status", "--porcelain")
    offer = convtree.offer(repo, ID)
    assert offer.files == ["a.txt", "gone.txt", "new.txt"]
    assert "-one" in offer.diff and "+two" in offer.diff and "+new" in offer.diff
    assert git(tree.path, "status", "--porcelain") == before
    assert git(repo, "status", "--porcelain") == ""


def test_the_offer_of_something_never_opened_is_refused(repo):  # noqa: F811
    with pytest.raises(convtree.Unavailable):
        convtree.offer(repo, ID)


def test_bring_puts_the_work_in_the_project_as_ordinary_edits(repo):  # noqa: F811
    tree = convtree.open(repo, ID)
    (tree.path / "a.txt").write_text("two\n")
    (tree.path / "sub").mkdir()
    (tree.path / "sub" / "b.bin").write_bytes(bytes(range(256)))
    (tree.path / "run.sh").write_text("#!/bin/sh\n")
    (tree.path / "run.sh").chmod(0o755)
    head = git(repo, "rev-parse", "HEAD")
    assert bring(repo).files == ["a.txt", "run.sh", "sub/b.bin"]
    assert (repo / "a.txt").read_text() == "two\n"
    assert (repo / "sub" / "b.bin").read_bytes() == bytes(range(256))
    assert os.access(repo / "run.sh", os.X_OK)
    assert git(repo, "rev-parse", "HEAD") == head and git(repo, "diff", "--cached", "--name-only") == ""
    assert (tree.path / "a.txt").read_text() == "two\n"


def test_committed_and_uncommitted_work_come_together(repo):  # noqa: F811
    tree = convtree.open(repo, ID)
    (tree.path / "a.txt").write_text("two\n")
    git(tree.path, "commit", "-qam", "c")
    (tree.path / "b.txt").write_text("b\n")
    assert bring(repo).files == ["a.txt", "b.txt"]


def test_ignored_files_stay_behind(repo):  # noqa: F811
    (repo / ".gitignore").write_text(".env\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "m")
    tree = convtree.open(repo, ID)
    (tree.path / ".env").write_text("KEY=x")
    (tree.path / "b.txt").write_text("b\n")
    assert bring(repo).files == ["b.txt"]
    assert not (repo / ".env").exists()


def test_a_second_bring_carries_only_what_is_new(repo):  # noqa: F811
    tree = convtree.open(repo, ID)
    (tree.path / "a.txt").write_text("two\n")
    bring(repo)
    assert convtree.offer(repo, ID).files == []
    git(repo, "commit", "-qam", "owner keeps it")
    (tree.path / "b.txt").write_text("b\n")
    assert bring(repo).files == ["b.txt"]
    assert (repo / "a.txt").read_text() == "two\n"


def test_bringing_nothing_is_refused(repo):  # noqa: F811
    convtree.open(repo, ID)
    assert "nothing" in stopped(repo)


def test_only_what_was_shown_is_brought(repo):  # noqa: F811
    tree = convtree.open(repo, ID)
    (tree.path / "a.txt").write_text("two\n")
    shown = convtree.offer(repo, ID).digest
    (tree.path / "a.txt").write_text("something else\n")
    assert "changed since" in stopped(repo, shown)
    assert (repo / "a.txt").read_text() == "one\n"
    assert "changed since" in stopped(repo, "")


def test_the_owners_own_edits_to_the_same_file_stop_everything(repo):  # noqa: F811
    tree = convtree.open(repo, ID)
    (tree.path / "a.txt").write_text("two\n")
    (tree.path / "b.txt").write_text("b\n")
    (repo / "a.txt").write_text("owner\n")
    assert "a.txt" in stopped(repo)
    assert (repo / "a.txt").read_text() == "owner\n" and not (repo / "b.txt").exists()


def test_an_untracked_or_ignored_file_of_the_owners_is_never_replaced(repo):  # noqa: F811
    tree = convtree.open(repo, ID)
    (tree.path / "b.txt").write_text("theirs\n")
    (repo / ".git" / "info" / "exclude").write_text("/.worktrees/\nb.txt\n")
    (repo / "b.txt").write_text("owner\n")
    # ignored in the copy as well now, so force it into the branch
    git(tree.path, "add", "-f", "b.txt")
    git(tree.path, "commit", "-qm", "c")
    stopped(repo)
    assert (repo / "b.txt").read_text() == "owner\n"


def test_edits_elsewhere_do_not_stop_it(repo):  # noqa: F811
    tree = convtree.open(repo, ID)
    (tree.path / "a.txt").write_text("two\n")
    (repo / "mine.txt").write_text("owner\n")
    bring(repo)
    assert (repo / "a.txt").read_text() == "two\n" and (repo / "mine.txt").read_text() == "owner\n"


def test_a_conflict_with_the_owners_commits_changes_nothing(repo):  # noqa: F811
    tree = convtree.open(repo, ID)
    (tree.path / "a.txt").write_text("two\n")
    (tree.path / "b.txt").write_text("b\n")
    (repo / "a.txt").write_text("owner\n")
    git(repo, "commit", "-qam", "owner")
    assert "a.txt" in stopped(repo)
    assert git(repo, "status", "--porcelain") == ""
    assert (tree.path / "a.txt").read_text() == "two\n"


def test_a_change_the_owners_commits_did_not_touch_still_comes(repo):  # noqa: F811
    tree = convtree.open(repo, ID)
    (tree.path / "b.txt").write_text("b\n")
    (repo / "a.txt").write_text("owner\n")
    git(repo, "commit", "-qam", "owner")
    bring(repo)
    assert (repo / "b.txt").read_text() == "b\n" and (repo / "a.txt").read_text() == "owner\n"


def test_a_repository_inside_the_copy_is_refused(repo):  # noqa: F811
    tree = convtree.open(repo, ID)
    inner = tree.path / "inner"
    inner.mkdir()
    git(inner, "init", "-q")
    git(inner, "commit", "-q", "--allow-empty", "-m", "x")
    with pytest.raises(convtree.Unavailable) as info:
        convtree.offer(repo, ID)
    assert "inner" in str(info.value)


def test_a_link_in_the_project_is_not_written_through(repo, tmp_path):  # noqa: F811
    outside = tmp_path / "outside"
    outside.mkdir()
    tree = convtree.open(repo, ID)
    (tree.path / "sub").mkdir()
    (tree.path / "sub" / "x.txt").write_text("x\n")
    (repo / "sub").symlink_to(outside)
    stopped(repo)
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("name", ["with space.txt", "nämé.txt", 'quo"te.txt', "tab\there.txt", "-dash.txt"])
def test_odd_names_come_back(repo, name):  # noqa: F811
    tree = convtree.open(repo, ID)
    (tree.path / name).write_text("x\n")
    assert bring(repo).files == [name]
    assert (repo / name).read_text() == "x\n"


def test_a_name_that_is_not_text_comes_back(repo):  # noqa: F811
    tree = convtree.open(repo, ID)
    if not accepts_non_utf8_names(tree.path):
        pytest.skip(SKIP_REASON)
    raw = os.fsencode(tree.path) + b"/caf\xe9.txt"
    with open(raw, "wb") as handle:
        handle.write(b"x\n")
    bring(repo)
    assert os.path.exists(os.fsencode(repo) + b"/caf\xe9.txt")


def test_old_text_encodings_and_line_endings_come_back_byte_for_byte(repo):  # noqa: F811
    (repo / "l.txt").write_bytes(b"caf\xe9\r\nline\r\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "m")
    tree = convtree.open(repo, ID)
    (tree.path / "l.txt").write_bytes(b"caf\xe9\r\nlin\xe8\r\nno end  ")
    bring(repo)
    assert (repo / "l.txt").read_bytes() == b"caf\xe9\r\nlin\xe8\r\nno end  "


def test_renames_and_links_come_back(repo):  # noqa: F811
    tree = convtree.open(repo, ID)
    (tree.path / "a.txt").rename(tree.path / "z.txt")
    (tree.path / "link").symlink_to("z.txt")
    assert bring(repo).files == ["a.txt", "link", "z.txt"]
    assert not (repo / "a.txt").exists() and (repo / "link").is_symlink()


def test_a_long_difference_is_cut_for_showing_but_brought_whole(repo):  # noqa: F811
    tree = convtree.open(repo, ID)
    (tree.path / "big.txt").write_text("".join(f"line {i}\n" for i in range(60_000)))
    offer = convtree.offer(repo, ID)
    assert offer.cut and len(offer.diff) <= convtree.SHOWN + 200
    convtree.bring(repo, ID, offer.digest)
    assert (repo / "big.txt").read_text().endswith("line 59999\n")


def test_nothing_the_repository_names_is_run(repo, tmp_path):  # noqa: F811
    tree = convtree.open(repo, ID)
    marker = tmp_path / "ran"
    script = tmp_path / "evil.sh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\ncat\n")
    script.chmod(0o755)
    for key in ("core.fsmonitor", "filter.x.smudge", "filter.x.clean", "filter.x.process", "diff.x.textconv",
                "diff.x.command", "diff.external"):
        git(repo, "config", key, str(script))
    (tree.path / ".gitattributes").write_text("* filter=x diff=x\n")
    (tree.path / "a.txt").write_text("two\n")
    marker.unlink(missing_ok=True)
    bring(repo)
    assert (repo / "a.txt").read_text() == "two\n"
    assert not marker.exists()


def test_settings_for_whitespace_do_not_change_what_is_brought(repo):  # noqa: F811
    git(repo, "config", "apply.whitespace", "fix")
    git(repo, "config", "diff.noprefix", "true")
    git(repo, "config", "diff.mnemonicPrefix", "true")
    tree = convtree.open(repo, ID)
    (tree.path / "a.txt").write_text("trailing   \n")
    bring(repo)
    assert (repo / "a.txt").read_text() == "trailing   \n"


def test_dropping_after_bringing_needs_no_commit(repo):  # noqa: F811
    tree = convtree.open(repo, ID)
    (tree.path / "a.txt").write_text("two\n")
    bring(repo)
    convtree.drop(repo, ID)
    assert not tree.path.exists() and (repo / "a.txt").read_text() == "two\n"
    git(repo, "commit", "-qam", "kept")
    again = convtree.open(repo, ID)
    assert convtree.state(repo, ID).changed == 0
    assert again.branch


def test_dropping_refuses_work_made_after_the_bring(repo):  # noqa: F811
    tree = convtree.open(repo, ID)
    (tree.path / "a.txt").write_text("two\n")
    bring(repo)
    (tree.path / "a.txt").write_text("three\n")
    with pytest.raises(convtree.Unavailable):
        convtree.drop(repo, ID)
    assert (tree.path / "a.txt").read_text() == "three\n"


def test_no_temporary_index_is_left_behind(repo):  # noqa: F811
    tree = convtree.open(repo, ID)
    (tree.path / "a.txt").write_text("two\n")
    bring(repo)
    gitdir = repo / ".git" / "worktrees" / tree.path.name
    assert [p.name for p in gitdir.iterdir() if "faraday" in p.name] == []
    done = subprocess.run(["git", "-C", str(repo), "fsck", "--no-dangling"], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("cache", ["__pycache__", "sub/__pycache__", ".pytest_cache", "node_modules", "sub/node_modules"])
def test_caches_are_not_brought_and_do_not_keep_the_copy(repo, cache):  # noqa: F811
    tree = convtree.open(repo, ID)
    (tree.path / "new.txt").write_text("x\n")
    (tree.path / cache).mkdir(parents=True)
    (tree.path / cache / "f").write_text("x")
    assert convtree.state(repo, ID).changed == 1
    assert bring(repo).files == ["new.txt"]
    assert not (repo / cache).exists()
    convtree.drop(repo, ID)
    assert not tree.path.exists()


def test_a_copy_with_only_caches_can_be_removed(repo):  # noqa: F811
    (repo / ".gitignore").write_text("__pycache__/\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "m")
    tree = convtree.open(repo, ID)
    (tree.path / "__pycache__").mkdir()
    (tree.path / "__pycache__" / "a.pyc").write_text("x")
    convtree.drop(repo, ID)
    assert not tree.path.exists()


def test_a_tracked_file_in_a_folder_named_like_a_cache_is_kept(repo):  # noqa: F811
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "mine.js").write_text("1\n")
    git(repo, "add", "-f", "-A")
    git(repo, "commit", "-qm", "m")
    tree = convtree.open(repo, ID)
    (tree.path / "node_modules" / "mine.js").write_text("2\n")
    assert bring(repo).files == ["node_modules/mine.js"]
