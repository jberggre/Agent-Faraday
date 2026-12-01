"""A conversation's own git worktree: opened safely, kept apart, never dropped with work in it."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from faraday_ops.workbench import convtree, sandbox, trust

ID = "fs-20261201-abc123"


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(repo), *args],
        capture_output=True, text=True, check=True,
    )
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "a.txt").write_text("one\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "first")
    return root


def refused(root: Path, session_id: str = ID) -> str:
    with pytest.raises(convtree.Unavailable) as info:
        convtree.open(root, session_id)
    return str(info.value)


def test_open_makes_a_worktree_from_head_inside_the_project(repo):
    tree = convtree.open(repo, ID)
    assert tree.path == repo / ".worktrees" / f"conv-{ID}"
    assert tree.branch == f"faraday/conv-{ID}"
    assert tree.base == git(repo, "rev-parse", "HEAD")
    assert (tree.path / "a.txt").read_text() == "one\n"
    assert git(tree.path, "branch", "--show-current") == tree.branch


def test_the_projects_own_files_and_status_do_not_change(repo):
    convtree.open(repo, ID)
    assert git(repo, "status", "--porcelain") == ""
    assert not (repo / ".gitignore").exists()
    assert git(repo, "branch", "--show-current") == "main"


def test_the_exclude_line_is_written_once(repo):
    convtree.open(repo, ID)
    convtree.open(repo, "fs-other")
    lines = (repo / ".git" / "info" / "exclude").read_text().splitlines()
    assert lines.count("/.worktrees/") == 1


def test_an_exclude_file_without_a_last_newline_keeps_its_rule(repo):
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "exclude").write_text("*.log")
    convtree.open(repo, ID)
    assert (repo / ".git" / "info" / "exclude").read_text().splitlines() == ["*.log", "/.worktrees/"]


def test_the_second_turn_reuses_the_same_worktree_and_keeps_its_edits(repo):
    first = convtree.open(repo, ID)
    (first.path / "a.txt").write_text("edited\n")
    (first.path / "new.txt").write_text("new\n")
    again = convtree.open(repo, ID)
    assert again == first
    assert (again.path / "a.txt").read_text() == "edited\n"
    assert (again.path / "new.txt").exists()


def test_the_base_stays_the_commit_it_started_from(repo):
    first = convtree.open(repo, ID)
    git(first.path, "commit", "-q", "--allow-empty", "-m", "inside")
    (repo / "b.txt").write_text("b\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "outside")
    assert convtree.open(repo, ID).base == first.base


def test_two_conversations_do_not_see_each_others_edits(repo):
    one = convtree.open(repo, "fs-one")
    (one.path / "only-one.txt").write_text("x")
    two = convtree.open(repo, "fs-two")
    assert not (two.path / "only-one.txt").exists()
    assert not (repo / "only-one.txt").exists()


def test_a_reused_worktree_does_not_mind_the_owners_later_edits(repo):
    tree = convtree.open(repo, ID)
    (repo / "a.txt").write_text("owner is typing\n")
    assert convtree.open(repo, ID) == tree


@pytest.mark.parametrize("bad", ["", "../x", "a/b", "-b", "a b", "x" * 65, ".", "a.lock/..", "a\n"])
def test_a_session_id_that_is_not_a_plain_name_is_refused(repo, bad):
    assert "conversation" in refused(repo, bad)
    assert not (repo / ".worktrees").exists()


def test_a_folder_without_git_is_refused_plainly(tmp_path):
    assert "not a git" in refused(tmp_path)


def test_a_repository_without_a_commit_is_refused(tmp_path):
    git(tmp_path, "init", "-q")
    assert "no commit" in refused(tmp_path)


def test_a_folder_inside_a_repository_is_refused(repo):
    (repo / "sub").mkdir()
    assert "top folder" in refused(repo / "sub")


def test_a_worktree_is_not_given_worktrees(repo, tmp_path):
    git(repo, "worktree", "add", "-q", str(tmp_path / "linked"))
    assert "worktree" in refused(tmp_path / "linked")


def test_uncommitted_work_is_named_and_left_alone(repo):
    (repo / "a.txt").write_text("changed\n")
    (repo / "draft.txt").write_text("draft\n")
    why = refused(repo)
    assert "2 uncommitted" in why
    assert (repo / "a.txt").read_text() == "changed\n"
    assert git(repo, "stash", "list") == ""
    assert not (repo / ".worktrees").exists()


def test_the_owner_can_choose_to_start_from_the_last_commit(repo):
    (repo / "a.txt").write_text("changed\n")
    tree = convtree.open(repo, ID, from_commit=True)
    assert (tree.path / "a.txt").read_text() == "one\n"
    assert (repo / "a.txt").read_text() == "changed\n"


def test_submodules_are_refused(repo):
    (repo / ".gitmodules").write_text("")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "m")
    assert "submodules" in refused(repo)


@pytest.mark.parametrize("where", ["tracked", "info"])
def test_filtered_files_are_refused_because_their_contents_would_be_wrong(repo, where):
    if where == "tracked":
        (repo / "sub").mkdir()
        (repo / "sub" / ".gitattributes").write_text("*.bin filter=lfs\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "m")
    else:
        (repo / ".git" / "info").mkdir(exist_ok=True)
        (repo / ".git" / "info" / "attributes").write_text("*.bin filter=lfs\n")
    assert "filter" in refused(repo)


def test_ignored_secrets_and_environments_are_not_copied(repo):
    (repo / ".gitignore").write_text(".env*\nnode_modules/\n.venv/\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "m")
    (repo / ".env").write_text("KEY=x")
    for name in ("node_modules", ".venv"):
        (repo / name).mkdir()
        (repo / name / "f").write_text("x")
    tree = convtree.open(repo, ID)
    for name in (".env", "node_modules", ".venv"):
        assert not (tree.path / name).exists()
        assert not (tree.path / name).is_symlink()


def test_nothing_the_repository_names_is_run(repo, tmp_path):
    marker = tmp_path / "ran"
    script = tmp_path / "evil.sh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\ncat\n")
    script.chmod(0o755)
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    for hook in ("post-checkout", "reference-transaction", "post-index-change"):
        (hooks / hook).write_text(script.read_text())
        (hooks / hook).chmod(0o755)
    for key in ("core.fsmonitor", "filter.x.smudge", "filter.x.clean", "filter.x.process",
                "diff.x.textconv", "diff.external", "core.sshCommand", "core.editor"):
        git(repo, "config", key, str(script))
    marker.unlink(missing_ok=True)
    tree = convtree.open(repo, ID)
    (tree.path / "a.txt").write_text("edit\n")
    convtree.state(repo, ID)
    with pytest.raises(convtree.Unavailable):
        convtree.drop(repo, ID)
    git_free = tree.path / "a.txt"
    git_free.write_text("one\n")
    convtree.drop(repo, ID)
    assert not marker.exists()


# --- something planted where the worktree would go ------------------------------------------

def test_a_planted_link_is_never_followed(repo, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / ".worktrees").mkdir()
    (repo / ".worktrees" / f"conv-{ID}").symlink_to(outside)
    assert "not a worktree Faraday made" in refused(repo)
    assert list(outside.iterdir()) == []


def test_a_linked_worktrees_folder_is_never_followed(repo, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / ".worktrees").symlink_to(outside)
    assert "link" in refused(repo)
    assert list(outside.iterdir()) == []


def test_a_planted_plain_folder_is_not_used(repo):
    planted = repo / ".worktrees" / f"conv-{ID}"
    planted.mkdir(parents=True)
    (planted / "a.txt").write_text("planted")
    assert "not a worktree Faraday made" in refused(repo)
    assert (planted / "a.txt").read_text() == "planted"


def test_a_worktree_whose_git_file_was_repointed_is_not_used(repo, tmp_path):
    tree = convtree.open(repo, ID)
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q")
    (other / ".git" / "gitdir").write_text(f"{tree.path / '.git'}\n")  # and it points back
    (tree.path / ".git").write_text(f"gitdir: {other / '.git'}\n")
    assert "not a worktree Faraday made" in refused(repo)


def test_a_worktree_moved_to_another_branch_is_not_used(repo):
    tree = convtree.open(repo, ID)
    git(tree.path, "checkout", "-q", "-b", "elsewhere")
    assert "branch" in refused(repo)


def test_a_linked_exclude_file_is_not_written_through(repo, tmp_path):
    target = tmp_path / "target"
    target.write_text("keep\n")
    exclude = repo / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.unlink(missing_ok=True)
    exclude.symlink_to(target)
    assert "exclude" in refused(repo)
    assert target.read_text() == "keep\n"


def test_a_linked_info_folder_is_not_written_through(repo, tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    info = repo / ".git" / "info"
    for entry in info.iterdir() if info.exists() else ():
        entry.unlink()
    if info.exists():
        info.rmdir()
    info.symlink_to(target)
    assert "exclude" in refused(repo)
    assert list(target.iterdir()) == []


# --- state and drop -------------------------------------------------------------------------

def test_state_counts_edits_and_commits(repo):
    assert convtree.state(repo, ID) is None
    tree = convtree.open(repo, ID)
    assert convtree.state(repo, ID) == convtree.State(tree, changed=0, commits=0)
    (tree.path / "a.txt").write_text("edit\n")
    (tree.path / "new.txt").write_text("new\n")
    assert convtree.state(repo, ID).changed == 2
    git(tree.path, "add", "-A")
    git(tree.path, "commit", "-qm", "work")
    now = convtree.state(repo, ID)
    assert (now.changed, now.commits) == (0, 1)


@pytest.mark.parametrize("name", ["a.txt", "new.txt"])
def test_drop_refuses_while_there_is_uncommitted_work(repo, name):
    tree = convtree.open(repo, ID)
    (tree.path / name).write_text("precious\n")
    with pytest.raises(convtree.Unavailable) as info:
        convtree.drop(repo, ID)
    assert "uncommitted" in str(info.value)
    assert (tree.path / name).read_text() == "precious\n"


def test_drop_refuses_while_there_are_ignored_files(repo):
    (repo / ".gitignore").write_text("*.out\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "m")
    tree = convtree.open(repo, ID)
    (tree.path / "result.out").write_text("hours of work")
    with pytest.raises(convtree.Unavailable) as info:
        convtree.drop(repo, ID)
    assert "ignored" in str(info.value)
    assert (tree.path / "result.out").exists()


def test_drop_keeps_the_branch_and_open_brings_it_back(repo):
    tree = convtree.open(repo, ID)
    (tree.path / "work.txt").write_text("work\n")
    git(tree.path, "add", "-A")
    git(tree.path, "commit", "-qm", "work")
    convtree.drop(repo, ID)
    assert not tree.path.exists()
    assert git(repo, "rev-parse", "--verify", tree.branch)
    back = convtree.open(repo, ID)
    assert (back.path / "work.txt").read_text() == "work\n"
    assert back.base == tree.base


def test_drop_of_something_never_opened_says_so(repo):
    with pytest.raises(convtree.Unavailable):
        convtree.drop(repo, ID)


def test_a_worktree_folder_the_owner_deleted_is_recreated_from_its_branch(repo):
    tree = convtree.open(repo, ID)
    (tree.path / "work.txt").write_text("work\n")
    git(tree.path, "add", "-A")
    git(tree.path, "commit", "-qm", "work")
    import shutil

    shutil.rmtree(tree.path)
    assert (convtree.open(repo, ID).path / "work.txt").read_text() == "work\n"


def test_names_git_would_quote_still_count(repo):
    tree = convtree.open(repo, ID)
    (tree.path / "nämé with space.txt").write_text("x")
    assert convtree.state(repo, ID).changed == 1


def test_a_worktree_of_a_trusted_project_is_trusted_like_its_parent(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    tree = convtree.open(repo, ID)
    assert not trust.trusted(tree.path)
    trust.trust(repo)
    assert trust.trusted(tree.path)


@pytest.mark.skipif(not sandbox.available(), reason="no usable bwrap")
def test_a_sandboxed_command_cannot_change_the_shared_repository(repo):
    tree = convtree.open(repo, ID)
    common = repo / ".git"
    before = (common / "config").read_text()
    attempts = [
        f"echo x >> {common}/config",
        f"mkdir -p {common}/hooks; echo x > {common}/hooks/post-commit",
        f"echo x > {common}/refs/heads/evil",
        f"echo x > {common}/info/attributes",
        f"echo x > {common}/worktrees/conv-{ID}/config.worktree",
        "echo 'gitdir: /tmp' > .git",
    ]
    subprocess.run(  # lands in the sandbox's own empty /tmp when the project is under it
        sandbox.wrap(["sh", "-c", f"echo x > {repo}/a.txt"], tree.path, "workspace-write"),
        capture_output=True, check=False,
    )
    for attempt in attempts:
        done = subprocess.run(
            sandbox.wrap(["sh", "-c", attempt], tree.path, "workspace-write"),
            capture_output=True, text=True, check=False,
        )
        assert done.returncode != 0, attempt
    assert (common / "config").read_text() == before
    assert not (common / "refs" / "heads" / "evil").exists()
    assert (repo / "a.txt").read_text() == "one\n"
    done = subprocess.run(
        sandbox.wrap(["sh", "-c", "git status --porcelain && echo ok > inside.txt"], tree.path, "workspace-write"),
        capture_output=True, text=True, check=False,
    )
    assert done.returncode == 0, done.stderr
    assert (tree.path / "inside.txt").exists()
