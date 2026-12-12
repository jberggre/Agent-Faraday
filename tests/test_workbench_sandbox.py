"""Commands run inside a bubblewrap sandbox: the workspace is writable, the
rest of the machine is not visible or not writable, and there is no network."""

from __future__ import annotations

import os
import socket
import sys
import threading
from pathlib import Path

import pytest

from faraday_ops import session
from faraday_ops.workbench import sandbox
from faraday_ops.workbench.tools import ToolContext, ToolRegistry

pytestmark = pytest.mark.skipif(not sandbox.available(), reason="bubblewrap is not usable here")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / "work"
    path.mkdir()
    return path


def ctx_for(root: Path, mode: str = "workspace-write") -> ToolContext:
    return ToolContext(root, session.Session(perms="manual"), sandbox=mode)


def run(root: Path, argv, mode="workspace-write"):
    return ToolRegistry().call("shell_run", {"argv": argv}, ctx_for(root, mode))


def test_the_workspace_is_writable(root: Path) -> None:
    result = run(root, ["sh", "-c", "echo hi > made.txt"])
    assert result.ok, result.output + result.error
    assert (root / "made.txt").read_text() == "hi\n"


def test_files_outside_the_workspace_are_invisible(root: Path, tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("key", encoding="utf-8")
    result = run(root, ["cat", str(secret)])
    assert not result.ok
    assert "key" not in result.output


def test_nothing_outside_the_workspace_can_be_written(root: Path, tmp_path: Path) -> None:
    target = tmp_path / "escaped.txt"
    run(root, ["sh", "-c", f"echo x > {target}"])
    assert not target.exists()


def test_read_only_mode_refuses_workspace_writes(root: Path) -> None:
    result = run(root, ["sh", "-c", "echo hi > made.txt"], mode="read-only")
    assert not result.ok
    assert not (root / "made.txt").exists()


def test_there_is_no_network(root: Path) -> None:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    def _accept_once() -> None:
        try:
            conn, _ = server.accept()
            conn.close()
        except OSError:
            pass

    threading.Thread(target=_accept_once, daemon=True).start()
    try:
        result = run(root, [sys.executable, "-c", f"import socket; socket.create_connection(('127.0.0.1', {port}), 2)"])
    finally:
        server.close()
    assert not result.ok


def test_a_script_with_a_pipe_runs_inside_the_sandbox(root: Path) -> None:
    result = ToolRegistry().call("shell_run", {"script": "echo a b c | wc -w"}, ctx_for(root))
    assert result.ok, result.error
    assert result.output.strip() == "3"


def test_a_script_is_refused_without_the_sandbox(root: Path) -> None:
    result = ToolRegistry().call("shell_run", {"script": "echo hi"}, ctx_for(root, "off"))
    assert not result.ok and "sandbox" in result.error


def test_the_project_python_still_runs_its_checks(root: Path) -> None:
    (root / "ok.py").write_text("x = 1\n", encoding="utf-8")
    result = ToolRegistry().call("test_run", {"check": "compileall"}, ctx_for(root))
    assert result.ok, result.output + result.error


def test_the_preview_says_where_a_command_runs(root: Path) -> None:
    preview = ToolRegistry().preview("shell_run", {"argv": ["ls"]}, ctx_for(root))
    assert "sandbox: workspace-write, no network" in preview.reason


def test_git_metadata_is_read_only_inside_the_sandbox(root: Path) -> None:
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    result = run(root, ["sh", "-c", "echo '[core] fsmonitor = evil' >> .git/config"])
    assert not result.ok
    assert "evil" not in (root / ".git" / "config").read_text()


def test_git_status_diff_and_log_work_in_a_sandboxed_worktree(root: Path, tmp_path: Path) -> None:
    subprocess_run = __import__("subprocess").run
    subprocess_run(["git", "init", "-q", str(tmp_path / "main")], check=True)
    main = tmp_path / "main"
    subprocess_run(["git", "config", "user.email", "owner@example.invalid"], cwd=main, check=True)
    subprocess_run(["git", "config", "user.name", "Owner"], cwd=main, check=True)
    (main / "tracked.txt").write_text("one\n", encoding="utf-8")
    subprocess_run(["git", "add", "tracked.txt"], cwd=main, check=True)
    subprocess_run(["git", "commit", "-qm", "seed"], cwd=main, check=True)
    worktree = tmp_path / "feature"
    subprocess_run(["git", "worktree", "add", "-q", "-b", "feature", str(worktree)], cwd=main, check=True)

    status = run(worktree, ["git", "status", "--short", "--branch"])
    assert status.ok, status.output + status.error
    assert "feature" in status.output

    (worktree / "tracked.txt").write_text("two\n", encoding="utf-8")
    diff = run(worktree, ["git", "diff", "--no-ext-diff", "--no-textconv"])
    assert diff.ok, diff.output + diff.error
    assert "+two" in diff.output

    log = run(worktree, ["git", "log", "--oneline", "-n1"])
    assert log.ok, log.output + log.error
    assert "seed" in log.output


def test_a_virtualenv_in_the_workspace_is_read_only(root: Path) -> None:
    venv = root / ".venv"
    (venv / "lib").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    run(root, ["sh", "-c", "echo 'import os' > .venv/lib/x.pth"])
    assert not (venv / "lib" / "x.pth").exists()


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS refuses a network without a proxy: test_sandbox_egress")
def test_dns_resolves_when_network_is_on(root: Path) -> None:
    import os

    argv = sandbox.wrap(["cat", "/etc/resolv.conf"], root, "workspace-write", network=True)
    import subprocess

    done = subprocess.run(argv, capture_output=True, text=True, check=False)
    if not os.path.exists(os.path.realpath("/etc/resolv.conf")):
        pytest.skip("this host has no resolv.conf")
    assert done.returncode == 0, done.stderr


def test_the_home_directory_or_root_cannot_be_the_workspace() -> None:
    for bad in (Path.home(), Path("/")):
        with pytest.raises(ValueError):
            sandbox.wrap(["true"], bad, "workspace-write")


def test_an_interpreter_that_lives_in_home_does_not_mount_home(monkeypatch) -> None:
    monkeypatch.setattr(sandbox.sys, "prefix", str(Path.home()))
    monkeypatch.setattr(sandbox.sys, "executable", str(Path.home() / "bin" / "python"))
    roots = sandbox._interpreter_roots()
    home = Path.home().resolve()
    assert all(not home.is_relative_to(Path(r)) for r in roots), roots


def test_git_never_runs_repository_hooks_or_fsmonitor(root: Path) -> None:
    from faraday_ops.workbench import tools

    seen = []
    monkey = tools._run_argv
    try:
        tools._run_argv = lambda ctx, argv, **kw: seen.append(list(argv)) or tools.ToolResult(True, output="true")
        tools._git(ctx_for(root), "status")
    finally:
        tools._run_argv = monkey
    assert all("core.fsmonitor=false" in argv and "core.hooksPath=/dev/null" in argv for argv in seen), seen


# -- the workspace's .git file proves nothing: only a real worktree record is bound ----


def _git(cwd: Path, *args: str) -> None:
    import subprocess

    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd, check=True, capture_output=True,
        env={"PATH": os.environ["PATH"], "HOME": str(cwd), "GIT_CONFIG_GLOBAL": "/dev/null"},
    )


def _repo_with_worktree(tmp_path: Path) -> tuple[Path, Path]:
    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-q")
    (main / "a.txt").write_text("a")
    _git(main, "add", "a.txt")
    _git(main, "commit", "-q", "-m", "init")
    work = tmp_path / "work"
    _git(main, "worktree", "add", "-q", str(work), "-b", "feature")
    return main, work


def test_a_real_worktree_gets_its_git_directories_bound_read_only(tmp_path: Path) -> None:
    main, work = _repo_with_worktree(tmp_path)
    binds = sandbox._worktree_metadata_binds(work)
    bound = {binds[i + 1] for i in range(0, len(binds), 3)}
    assert str((main / ".git").resolve()) in bound
    assert any("/worktrees/" in path for path in bound)
    assert all(binds[i] == "--ro-bind" for i in range(0, len(binds), 3))


@pytest.mark.parametrize("target", ["{home}", "/", "{parent}", ".."])
def test_a_planted_gitdir_pointing_at_home_or_root_binds_nothing(
    tmp_path: Path, monkeypatch, target: str
) -> None:
    """Reviewer's exploit: `printf 'gitdir: ~' > .git` exposed ~/.ssh to every later command."""
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    work = home / "proj"
    work.mkdir()
    (work / ".git").write_text("gitdir: " + target.format(home=home, parent=work.parent) + "\n")
    assert sandbox._worktree_metadata_binds(work) == []


def test_a_forged_worktree_record_without_the_back_pointer_binds_nothing(tmp_path: Path) -> None:
    main, work = _repo_with_worktree(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    # Point the workspace at somebody else's worktree record.
    record = next((main / ".git" / "worktrees").iterdir())
    (other / ".git").write_text(f"gitdir: {record}\n")
    assert sandbox._worktree_metadata_binds(other) == []


def test_a_forged_commondir_pointing_at_another_repository_binds_nothing(tmp_path: Path) -> None:
    main, work = _repo_with_worktree(tmp_path)
    victim = tmp_path / "victim"
    victim.mkdir()
    _git(victim, "init", "-q")
    fake = tmp_path / "fake" / "worktrees" / "x"
    fake.mkdir(parents=True)
    (fake / "HEAD").write_text("ref: refs/heads/x\n")
    (fake / "commondir").write_text(str(victim / ".git") + "\n")
    (fake / "gitdir").write_text(str(tmp_path / "ws" / ".git") + "\n")
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / ".git").write_text(f"gitdir: {fake}\n")
    assert sandbox._worktree_metadata_binds(tmp_path / "ws") == []
