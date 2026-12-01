from __future__ import annotations

import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from faraday_ops import session
from faraday_ops.workbench.tools import ToolContext, ToolError, ToolRegistry


def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "work"
    root.mkdir()
    return root


def context(root: Path, **kwargs) -> ToolContext:
    owner_session = kwargs.pop("session", session.Session(perms="manual"))
    return ToolContext(root, owner_session, **kwargs)


def test_paths_are_rooted_after_resolution(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("do not read me", encoding="utf-8")
    (root / "link.txt").symlink_to(outside)
    (root / "escape").symlink_to(tmp_path, target_is_directory=True)
    registry = ToolRegistry()
    ctx = context(root)

    for path in ("../outside.txt", str(outside), "link.txt", "escape/outside.txt"):
        assert registry.call("fs_read", {"path": path}, ctx).ok is False
    assert (
        registry.call("fs_write", {"path": "../escaped.txt", "content": "x"}, ctx).ok
        is False
    )
    assert not (tmp_path / "escaped.txt").exists()
    assert (
        registry.call("fs_write", {"path": "escape/owned.txt", "content": "x"}, ctx).ok
        is False
    )
    assert not (tmp_path / "owned.txt").exists()


def test_fs_write_and_patch_preview_and_apply(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    registry = ToolRegistry()
    ctx = context(root)

    preview = registry.preview(
        "fs_write", {"path": "hello.txt", "content": "one\ntwo\n"}, ctx
    )
    assert preview.action == "write"
    assert "+one" in preview.diff
    assert registry.call(
        "fs_write", {"path": "hello.txt", "content": "one\ntwo\n"}, ctx
    ).ok
    assert (root / "hello.txt").read_text(encoding="utf-8") == "one\ntwo\n"

    patch = registry.preview(
        "fs_patch", {"path": "hello.txt", "old": "two", "new": "three"}, ctx
    )
    assert "-two" in patch.diff and "+three" in patch.diff
    assert registry.call(
        "fs_patch", {"path": "hello.txt", "old": "two", "new": "three"}, ctx
    ).ok
    assert (root / "hello.txt").read_text(encoding="utf-8") == "one\nthree\n"
    assert (
        registry.call(
            "fs_patch", {"path": "hello.txt", "old": "missing", "new": "x"}, ctx
        ).ok
        is False
    )


def test_fs_list_and_search_are_bounded(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("needle = 1\n", encoding="utf-8")
    (root / "readme.md").write_text("no match\n", encoding="utf-8")
    registry = ToolRegistry()
    ctx = context(root)

    listed = registry.call("fs_list", {}, ctx)
    assert listed.ok and "src" in listed.output
    found = registry.call("fs_search", {"query": "NEEDLE", "path": "src"}, ctx)
    assert found.ok and "app.py:1" in found.output
    assert (
        registry.call("fs_search", {"query": "needle", "path": ".."}, ctx).ok is False
    )


def test_shell_run_refuses_deny_rules_and_shell_true(tmp_path: Path) -> None:
    registry = ToolRegistry()
    ctx = context(workspace(tmp_path))
    denied = registry.call("shell_run", {"argv": ["rm", "-rf", "/"]}, ctx)
    assert denied.ok is False and "recursive delete" in denied.error
    assert registry.call("shell_run", {"command": "rm -rf /"}, ctx).ok is False
    assert (
        registry.call("shell_run", {"command": "echo hi", "shell": True}, ctx).ok
        is False
    )
    ok = registry.call(
        "shell_run", {"argv": [sys.executable, "-c", "print('ok')"]}, ctx
    )
    assert ok.ok and ok.output.strip() == "ok"


def test_tool_output_is_bounded(tmp_path: Path) -> None:
    registry = ToolRegistry()
    ctx = context(workspace(tmp_path), max_output=1000)
    result = registry.call(
        "shell_run",
        {"argv": [sys.executable, "-c", "print('x' * 50000)"]},
        ctx,
    )
    assert result.ok
    assert result.truncated
    assert len(result.output) < 1100


def test_shell_run_keeps_stderr_in_the_visible_output(tmp_path: Path) -> None:
    registry = ToolRegistry()
    ctx = context(workspace(tmp_path))
    result = registry.call(
        "shell_run",
        {
            "argv": [
                sys.executable,
                "-c",
                "import sys; sys.stderr.write('traceback detail\\n'); sys.exit(3)",
            ]
        },
        ctx,
    )
    assert result.ok is False
    assert result.exit_code == 3
    assert "traceback detail" in result.output


def test_git_tools_only_work_in_the_workspace_repo(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(
        ["git", "config", "user.email", "owner@example.invalid"], cwd=root, check=True
    )
    subprocess.run(["git", "config", "user.name", "Owner"], cwd=root, check=True)
    (root / "tracked.txt").write_text("one\n", encoding="utf-8")
    subprocess.run(["git", "add", "tracked.txt"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "seed"], cwd=root, check=True)
    registry = ToolRegistry()
    ctx = context(root)

    status = registry.call("git_status", {}, ctx)
    assert status.ok and "tracked.txt" not in status.output
    (root / "tracked.txt").write_text("two\n", encoding="utf-8")
    diff = registry.call("git_diff", {}, ctx)
    assert diff.ok and "+two" in diff.output
    log = registry.call("git_log", {"limit": 1}, ctx)
    assert log.ok and "seed" in log.output

    other = tmp_path / "other"
    other.mkdir()
    assert registry.call("git_status", {}, context(other)).ok is False


def test_git_commit_success_returns_hash_and_commit_exists(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "owner@example.invalid"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Owner"], cwd=root, check=True)
    (root / "a.txt").write_text("one\n", encoding="utf-8")
    registry = ToolRegistry()
    ctx = context(root)

    result = registry.call("git_commit", {"paths": ["a.txt"], "message": "add a file"}, ctx)

    assert result.ok, result.output + result.error
    assert result.output.strip()
    assert len(result.output.strip()) >= 7
    assert subprocess.run(
        ["git", "show", "-s", "--format=%H", "HEAD"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip().startswith(result.output.strip())


def _repo(tmp_path: Path) -> Path:
    root = workspace(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "owner@example.invalid"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Owner"], cwd=root, check=True)
    return root


def _commits(root: Path) -> int:
    done = subprocess.run(["git", "rev-list", "--count", "HEAD"], cwd=root, capture_output=True, text=True)
    return int(done.stdout.strip()) if done.returncode == 0 else 0


@pytest.mark.parametrize(
    "message",
    ["Add x\n\nCo-Authored-By: Some Model <m@example.invalid>", "Generated with a tool", "robot \U0001F916 commit",
     "Fix y\n\nSigned-off-by: Tool <t@example.invalid>"],
)
def test_git_commit_refuses_ai_attribution_itself_and_commits_nothing(tmp_path: Path, message: str) -> None:
    """The commit-msg hook no longer runs for agent commits, so the tool enforces AGENTS.md."""
    root = _repo(tmp_path)
    (root / "a.txt").write_text("one\n", encoding="utf-8")
    result = ToolRegistry().call("git_commit", {"paths": ["a.txt"], "message": message}, context(root))
    assert result.ok is False and "attribution" in result.error
    assert _commits(root) == 0


def test_git_commit_never_runs_a_repository_hook_or_program(tmp_path: Path) -> None:
    """Reviewer's exploit: a hook the agent planted ran on the owner's side, outside the sandbox."""
    root = _repo(tmp_path)
    marker = tmp_path / "ran"
    hooks = root / ".githooks"
    hooks.mkdir()
    for name in ("pre-commit", "commit-msg", "post-commit"):
        (hooks / name).write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
        (hooks / name).chmod(0o755)
        (root / ".git" / "hooks" / name).write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
        (root / ".git" / "hooks" / name).chmod(0o755)
    subprocess.run(["git", "config", "core.hooksPath", ".githooks"], cwd=root, check=True)
    program = tmp_path / "prog.sh"
    program.write_text(f"#!/bin/sh\ntouch {marker}\nexit 0\n", encoding="utf-8")
    program.chmod(0o755)
    subprocess.run(["git", "config", "core.fsmonitor", str(program)], cwd=root, check=True)
    subprocess.run(["git", "config", "commit.gpgsign", "true"], cwd=root, check=True)
    subprocess.run(["git", "config", "gpg.program", str(program)], cwd=root, check=True)
    (root / "a.txt").write_text("one\n", encoding="utf-8")
    result = ToolRegistry().call("git_commit", {"paths": ["a.txt"], "message": "add a"}, context(root))
    assert result.ok, result.output + result.error
    assert not marker.exists(), "a hook or configured program ran on the owner's side"
    assert _commits(root) == 1


def test_git_commit_commits_exactly_the_listed_paths(tmp_path: Path) -> None:
    """Reviewer's exploit: an already staged file rode along in the commit."""
    root = _repo(tmp_path)
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    (root / "b.txt").write_text("b\n", encoding="utf-8")
    subprocess.run(["git", "add", "b.txt"], cwd=root, check=True)
    result = ToolRegistry().call("git_commit", {"paths": ["a.txt"], "message": "only a"}, context(root))
    assert result.ok, result.output + result.error
    names = subprocess.run(["git", "show", "--name-only", "--format=", "HEAD"], cwd=root, capture_output=True, text=True).stdout.split()
    assert names == ["a.txt"]
    assert "b.txt" in result.output  # still staged, reported as not committed


def test_git_commit_treats_a_pathspec_looking_name_literally(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    (root / "b.txt").write_text("b\n", encoding="utf-8")
    odd = root / ":(glob)*.txt"
    odd.write_text("odd\n", encoding="utf-8")
    result = ToolRegistry().call("git_commit", {"paths": [":(glob)*.txt"], "message": "odd"}, context(root))
    assert result.ok, result.output + result.error
    names = subprocess.run(["git", "show", "--name-only", "--format=", "HEAD"], cwd=root, capture_output=True, text=True).stdout.split("\n")
    assert [n for n in names if n] == [":(glob)*.txt"]


def test_git_commit_uses_the_owners_global_identity_without_reading_other_global_config(tmp_path: Path, monkeypatch) -> None:
    root = workspace(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("[user]\n\tname = Global Owner\n\temail = g@example.invalid\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    result = ToolRegistry().call("git_commit", {"paths": ["a.txt"], "message": "add a"}, context(root))
    assert result.ok, result.output + result.error
    author = subprocess.run(["git", "show", "-s", "--format=%an <%ae>", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip()
    assert author == "Global Owner <g@example.invalid>"


def test_git_commit_refuses_outside_path_and_plan_mode(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    registry = ToolRegistry()

    refused = registry.call(
        "git_commit",
        {"paths": [str(outside)], "message": "outside"},
        context(root),
    )
    assert refused.ok is False

    (root / "a.txt").write_text("inside\n", encoding="utf-8")
    plan = ToolRegistry().call(
        "git_commit",
        {"paths": ["a.txt"], "message": "inside"},
        context(root, session=session.Session(mode="plan", perms="manual")),
    )
    assert plan.ok is False


def test_git_commit_preview_shows_paths_and_full_message(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    (root / "a.txt").write_text("one\n", encoding="utf-8")
    registry = ToolRegistry()
    preview = registry.preview(
        "git_commit",
        {"paths": ["a.txt", "b.txt"], "message": "full\nmulti-line message"},
        context(root),
    )
    assert "a.txt" in preview.diff
    assert "b.txt" in preview.diff
    assert "full\nmulti-line message" in preview.diff


def test_test_run_maps_only_named_fixed_checks(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    (root / "small.py").write_text("value = 1\n", encoding="utf-8")
    registry = ToolRegistry()
    ctx = context(root)

    compiled = registry.call("test_run", {"check": "compileall"}, ctx)
    assert compiled.ok
    assert registry.call("test_run", {"check": "pytest; rm -rf /"}, ctx).ok is False


def test_mcp_call_refuses_without_a_registry(tmp_path: Path) -> None:
    registry = ToolRegistry()
    ctx = context(workspace(tmp_path))
    result = registry.call("mcp_call", {"tool": "any", "arguments": {}}, ctx)
    assert result.ok is False
    assert "not wired" in result.error


def test_specs_and_context_validation(tmp_path: Path) -> None:
    names = {spec.name for spec in ToolRegistry().specs("builder")}
    assert {"fs_read", "fs_write", "shell_run", "test_run", "mcp_call"} <= names
    with pytest.raises(ToolError):
        ToolContext(tmp_path / "missing", session.Session(perms="manual"))


def test_shell_run_cancellation_stops_the_process_group(tmp_path: Path) -> None:
    registry = ToolRegistry()
    cancel = threading.Event()
    ctx = context(workspace(tmp_path), cancel=cancel)
    results = []
    worker = threading.Thread(
        target=lambda: results.append(
            registry.call(
                "shell_run",
                {"argv": [sys.executable, "-c", "import time; time.sleep(30)"]},
                ctx,
            )
        )
    )
    worker.start()
    time.sleep(0.2)
    began = time.monotonic()
    cancel.set()
    worker.join(timeout=2)
    assert not worker.is_alive()
    assert time.monotonic() - began < 2.0
    assert results and results[0].ok is False
    assert results[0].data.get("cancelled") is True


def test_git_commit_reports_uncommitted_files(tmp_path: Path) -> None:
    """When git_commit leaves files uncommitted, output includes 'not committed:' line."""
    root = workspace(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(
        ["git", "config", "user.email", "owner@example.invalid"], cwd=root, check=True
    )
    subprocess.run(
        ["git", "config", "user.name", "Owner"], cwd=root, check=True
    )
    (root / "a.txt").write_text("one\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "seed"], cwd=root, check=True)

    # Modify two tracked files; only a.txt is staged for commit.
    (root / "a.txt").write_text("changed\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=root, check=True)
    # b.txt is modified but NOT added — it stays uncommitted.
    (root / "b.txt").write_text("other\n", encoding="utf-8")

    registry = ToolRegistry()
    ctx = context(root)
    result = registry.call(
        "git_commit", {"paths": ["a.txt"], "message": "commit a only"}, ctx
    )

    assert result.ok, result.output + result.error
    # Must contain the short hash
    assert len(result.output.strip()) >= 7
    # Must list the uncommitted file (b.txt was modified but not staged)
    assert "not committed:" in result.output
    assert "b.txt" in result.output


def test_git_commit_nothing_left_returns_hash_only(tmp_path: Path) -> None:
    """When everything is committed, output is exactly the short hash."""
    root = workspace(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(
        ["git", "config", "user.email", "owner@example.invalid"], cwd=root, check=True
    )
    subprocess.run(
        ["git", "config", "user.name", "Owner"], cwd=root, check=True
    )
    (root / "a.txt").write_text("one\n", encoding="utf-8")
    registry = ToolRegistry()
    ctx = context(root)
    result = registry.call(
        "git_commit", {"paths": ["a.txt"], "message": "add a"}, ctx
    )

    assert result.ok, result.output + result.error
    # Output should be exactly the short hash (no trailing newline beyond strip)
    assert "not committed:" not in result.output
    # exactly a short commit hash: hex only, nothing else on the line
    assert re.fullmatch(r"[0-9a-f]{7,40}", result.output.strip()), result.output
    assert result.output.strip() == subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()[: len(result.output.strip())]


def test_git_commit_lists_untracked_not_ignored(tmp_path: Path) -> None:
    """Untracked files are listed; ignored files are not."""
    root = workspace(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(
        ["git", "config", "user.email", "owner@example.invalid"], cwd=root, check=True
    )
    subprocess.run(
        ["git", "config", "user.name", "Owner"], cwd=root, check=True
    )
    (root / "a.txt").write_text("one\n", encoding="utf-8")
    registry = ToolRegistry()
    ctx = context(root)

    # Commit a file so the repo has a HEAD
    result = registry.call(
        "git_commit", {"paths": ["a.txt"], "message": "seed"}, ctx
    )
    assert result.ok, result.output + result.error

    # Create untracked and ignored files
    (root / "untracked.txt").write_text("x\n", encoding="utf-8")
    (root / ".gitignore").write_text("*.log\n", encoding="utf-8")
    (root / "ignored.log").write_text("y\n", encoding="utf-8")

    # Commit nothing new — just check what git_commit reports when there's
    # nothing to commit. We need a scenario where something IS left uncommitted.
    # Modify a tracked file but don't add it, so it shows as modified.
    (root / "a.txt").write_text("changed\n", encoding="utf-8")

    result = registry.call(
        "git_commit", {"paths": ["a.txt"], "message": "commit a"}, ctx
    )
    assert result.ok, result.output + result.error

    # untracked.txt should appear in the not committed list
    assert "untracked.txt" in result.output
    # ignored.log should NOT appear
    assert "ignored.log" not in result.output


def test_git_commit_caps_uncommitted_list_at_20(tmp_path: Path) -> None:
    """When more than 20 files are left uncommitted, list first 20 with '... and N more'."""
    root = workspace(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(
        ["git", "config", "user.email", "owner@example.invalid"], cwd=root, check=True
    )
    subprocess.run(
        ["git", "config", "user.name", "Owner"], cwd=root, check=True
    )
    (root / "a.txt").write_text("one\n", encoding="utf-8")
    registry = ToolRegistry()
    ctx = context(root)

    # Seed the repo
    result = registry.call(
        "git_commit", {"paths": ["a.txt"], "message": "seed"}, ctx
    )
    assert result.ok, result.output + result.error

    # Create 25 modified tracked files (modify a.txt and create+add 24 more)
    for i in range(1, 26):
        fname = f"file_{i:03d}.txt"
        (root / fname).write_text(f"{i}\n", encoding="utf-8")
        subprocess.run(["git", "add", fname], cwd=root, check=True)

    # Now modify all 25 files so they're unstaged after we commit only one
    for i in range(1, 26):
        fname = f"file_{i:03d}.txt"
        (root / fname).write_text(f"{i} changed\n", encoding="utf-8")

    # Commit only file_001.txt
    result = registry.call(
        "git_commit", {"paths": ["file_001.txt"], "message": "commit one"}, ctx
    )
    assert result.ok, result.output + result.error

    # Should have '... and N more' where N is the count of remaining
    assert "not committed:" in result.output
    assert "... and 4 more" in result.output


# ---------------------------------------------------------------------------
# Task 8: shell_run explains the argv-versus-script mistake
# ---------------------------------------------------------------------------


def test_shell_argv_refuses_built_in_commands(tmp_path: Path) -> None:
    """(a) argv with 'cd', 'export', 'source' fails with an error containing 'script'."""
    registry = ToolRegistry()
    ctx = context(workspace(tmp_path))
    for cmd in ("cd", "export", "source"):
        result = registry.call("shell_run", {"argv": [cmd, "sub"]}, ctx)
        assert result.ok is False, f"{cmd} should have been refused"
        assert (
            "script" in result.error
        ), f"error for '{cmd}' must mention 'script': {result.error!r}"


def test_shell_argv_refuses_standalone_operators(tmp_path: Path) -> None:
    """(b) argv with a standalone shell operator fails, naming the operator and mentioning 'script'."""
    registry = ToolRegistry()
    ctx = context(workspace(tmp_path))
    for op in ("&&", "||", "|", ";", ">", ">>", "<", "2>&1"):
        result = registry.call("shell_run", {"argv": [op]}, ctx)
        assert result.ok is False, f"'{op}' should have been refused"
        assert (
            "script" in result.error
        ), f"error for '{op}' must mention 'script': {result.error!r}"
        assert (
            op in result.error
        ), f"error for '{op}' must name the operator: {result.error!r}"


def test_shell_script_runs_with_sandbox(tmp_path: Path) -> None:
    """(c) script form runs and prints the directory when sandbox is on."""
    from faraday_ops.workbench import sandbox as sandbox_mod

    if not sandbox_mod.available():
        pytest.skip("bubblewrap not available")
    root = workspace(tmp_path)
    ctx_sandboxed = context(root, sandbox="workspace-write")
    result = ToolRegistry().call(
        "shell_run",
        {"script": "mkdir -p d && cd d && pwd"},
        ctx_sandboxed,
    )
    assert result.ok, f"script should run: {result.error}"
    assert str(root / "d") in result.output


def test_shell_argv_with_operator_inside_a_word_runs(tmp_path: Path) -> None:
    """(d) A normal argv where the operator is inside a single word still runs."""
    registry = ToolRegistry()
    ctx = context(workspace(tmp_path))
    result = registry.call(
        "shell_run", {"argv": [sys.executable, "-c", 'print("a && b")']}, ctx
    )
    assert result.ok, f"should run: {result.error}"
    assert "a && b" in result.output


def test_shell_run_description_mentions_argv_script_cd(tmp_path: Path) -> None:
    """(e) The tool description string contains the words 'argv', 'script' and 'cd'."""
    specs = {spec.name: spec for spec in ToolRegistry().specs("builder")}
    desc = specs["shell_run"].description
    assert "argv" in desc, f"description must mention 'argv': {desc!r}"
    assert "script" in desc, f"description must mention 'script': {desc!r}"
    assert "cd" in desc, f"description must mention 'cd': {desc!r}"


# ---------------------------------------------------------------------------
# Task 14: fs_search accepts a single file
# ---------------------------------------------------------------------------


def test_fs_search_single_file_returns_matching_lines(tmp_path: Path) -> None:
    """(a) fs_search with path set to a workspace file returns that file's matching lines.

    Output format matches directory search: "relative_path:line_number: line_text"
    and nothing from other files appears.
    """
    root = workspace(tmp_path)
    (root / "a.txt").write_text("needle here\nno match\n", encoding="utf-8")
    (root / "b.txt").write_text("needle too\n", encoding="utf-8")
    registry = ToolRegistry()
    ctx = context(root)

    result = registry.call(
        "fs_search", {"query": "NEEDLE", "path": "a.txt"}, ctx
    )
    assert result.ok, f"expected ok: {result.error}"
    # Should contain the match from a.txt
    assert "a.txt:1" in result.output
    # Should NOT contain anything from b.txt
    assert "b.txt" not in result.output


def test_fs_search_single_file_no_match_returns_empty(tmp_path: Path) -> None:
    """(b) A file with no match returns the same empty-result output a directory search gives.

    Not an error — just ok=True with empty output and matches=0.
    """
    root = workspace(tmp_path)
    (root / "a.txt").write_text("hello world\n", encoding="utf-8")
    registry = ToolRegistry()
    ctx = context(root)

    result = registry.call(
        "fs_search", {"query": "zzznotfound", "path": "a.txt"}, ctx
    )
    assert result.ok, f"expected ok: {result.error}"
    assert result.output == ""
    assert result.data.get("matches") == 0
    assert result.data.get("truncated") is False


def test_fs_search_nonexistent_path_fails(tmp_path: Path) -> None:
    """(c) A path that does not exist still fails with the existing message."""
    root = workspace(tmp_path)
    registry = ToolRegistry()
    ctx = context(root)

    result = registry.call(
        "fs_search", {"query": "x", "path": "no_such_file.txt"}, ctx
    )
    assert result.ok is False
    assert "no such file" in result.error.lower() or "not found" in result.error.lower()


def test_fs_search_path_outside_workspace_fails(tmp_path: Path) -> None:
    """(c) A path outside the workspace still fails as it does today."""
    root = workspace(tmp_path)
    registry = ToolRegistry()
    ctx = context(root)

    result = registry.call(
        "fs_search", {"query": "x", "path": "../outside.txt"}, ctx
    )
    assert result.ok is False
    assert "escapes the workspace" in result.error or "traversal" in result.error


def test_fs_search_directory_unchanged(tmp_path: Path) -> None:
    """(d) A directory search is unchanged — existing tests keep passing."""
    root = workspace(tmp_path)
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("needle = 1\n", encoding="utf-8")
    (root / "readme.md").write_text("no match\n", encoding="utf-8")
    registry = ToolRegistry()
    ctx = context(root)

    found = registry.call(
        "fs_search", {"query": "NEEDLE", "path": "src"}, ctx
    )
    assert found.ok and "app.py:1" in found.output


def test_fs_search_binary_file_handled(tmp_path: Path) -> None:
    """(e) A binary file is handled the way the directory search handles it.

    The directory search reads with errors='replace' and skips symlinks and files
    larger than MAX_FILE_BYTES. For a small binary file, it should still return ok=True
    (no crash), even if output is garbled.
    """
    root = workspace(tmp_path)
    # Write a small binary file
    binary_content = b"\x00\x01\x02needle\xff\xfe"
    (root / "binary.bin").write_bytes(binary_content)
    registry = ToolRegistry()
    ctx = context(root)

    result = registry.call(
        "fs_search", {"query": "needle", "path": "binary.bin"}, ctx
    )
    # Should not crash; binary files are read with errors='replace'
    assert result.ok, f"expected ok for binary file: {result.error}"


# ---------------------------------------------------------------------------
# Task 25: write that creates a directory named like the workspace gets a note
# ---------------------------------------------------------------------------


def test_write_creates_dir_named_like_workspace(tmp_path: Path) -> None:
    """(a) fs_write with path `proj/x.py` when `<workspace>/proj/` does not exist
    is declined on the first call; a second identical call writes the file and
    carries the Task 25 note."""
    # Create a workspace whose name is "proj"
    ws = tmp_path / "proj"
    ws.mkdir()
    registry = ToolRegistry()
    ctx = context(ws)

    # First call is declined
    r1 = registry.call("fs_write", {"path": "proj/x.py", "content": "hello"}, ctx)
    assert r1.ok is False, f"expected decline: {r1.output + r1.error}"
    assert not (ws / "proj").exists(), "decline must not create the directory"

    # Second call writes with note
    r2 = registry.call("fs_write", {"path": "proj/x.py", "content": "hello"}, ctx)
    assert r2.ok, r2.output + r2.error
    assert (ws / "proj" / "x.py").exists()
    assert (ws / "proj" / "x.py").read_text(encoding="utf-8") == "hello"
    lines = r2.output.splitlines()
    note_lines = [line for line in lines if line.startswith("note:")]
    assert len(note_lines) >= 1, f"No note: line found in output: {r2.output}"
    combined = " ".join(note_lines)
    assert "proj" in combined.lower()
    assert "x.py" in combined


def test_write_no_note_when_dir_already_exists(tmp_path: Path) -> None:
    """(b) the same call when `<workspace>/proj/` already exists as a directory
    produces no note."""
    ws = tmp_path / "proj"
    ws.mkdir()
    (ws / "proj").mkdir()  # pre-create the directory
    registry = ToolRegistry()
    ctx = context(ws)

    result = registry.call("fs_write", {"path": "proj/x.py", "content": "hello"}, ctx)
    assert result.ok, result.output + result.error

    lines = result.output.splitlines()
    note_lines = [line for line in lines if line.startswith("note:")]
    assert len(note_lines) == 0, f"Unexpected note: line found: {result.output}"


def test_write_no_note_for_normal_paths(tmp_path: Path) -> None:
    """(c) a normal path `x.py` and a nested path `src/x.py` produce no note."""
    ws = tmp_path / "proj"
    ws.mkdir()
    (ws / "src").mkdir()
    registry = ToolRegistry()
    ctx = context(ws)

    for p in ("x.py", "src/x.py"):
        result = registry.call("fs_write", {"path": p, "content": "hello"}, ctx)
        assert result.ok, f"for {p}: {result.output + result.error}"
        lines = result.output.splitlines()
        note_lines = [line for line in lines if line.startswith("note:")]
        assert len(note_lines) == 0, f"For path '{p}': unexpected note: line found: {result.output}"


def test_write_no_note_for_prefix_match(tmp_path: Path) -> None:
    """(d) a path whose first component only starts with the workspace name
    (`proj-docs/x.py`) produces no note."""
    ws = tmp_path / "proj"
    ws.mkdir()
    registry = ToolRegistry()
    ctx = context(ws)

    result = registry.call("fs_write", {"path": "proj-docs/x.py", "content": "hello"}, ctx)
    assert result.ok, result.output + result.error
    lines = result.output.splitlines()
    note_lines = [line for line in lines if line.startswith("note:")]
    assert len(note_lines) == 0, f"Unexpected note: line found: {result.output}"


def test_write_file_created_in_all_cases(tmp_path: Path) -> None:
    """(e) the file is written in every case (no rewrite)."""
    ws = tmp_path / "proj"
    ws.mkdir()
    registry = ToolRegistry()
    ctx = context(ws)

    # Case 1: proj/ doesn't exist — first call declines, second writes
    r1 = registry.call("fs_write", {"path": "proj/x.py", "content": "case1"}, ctx)
    assert r1.ok is False
    r2 = registry.call("fs_write", {"path": "proj/x.py", "content": "case1"}, ctx)
    assert r2.ok
    assert (ws / "proj" / "x.py").read_text(encoding="utf-8") == "case1"

    # Case 2: proj/ exists — no decline, writes normally
    result = registry.call("fs_write", {"path": "proj/x.py", "content": "case2"}, ctx)
    assert result.ok
    assert (ws / "proj" / "x.py").read_text(encoding="utf-8") == "case2"

    # Case 3: normal path — no decline, writes normally
    result = registry.call("fs_write", {"path": "normal.py", "content": "case3"}, ctx)
    assert result.ok
    assert (ws / "normal.py").read_text(encoding="utf-8") == "case3"


def test_patch_multi_edit_no_note(tmp_path: Path) -> None:
    """(f) the note also appears for `fs_patch`/`fs_multi_edit` only if they can
    create a new file, otherwise leave them alone and say so in your report."""
    ws = tmp_path / "proj"
    ws.mkdir()
    (ws / "proj").mkdir()  # pre-create to avoid the note for fs_write
    (ws / "proj" / "x.py").write_text("old\n", encoding="utf-8")
    registry = ToolRegistry()
    ctx = context(ws)

    # Read the file first so fs_patch can modify it
    read_result = registry.call("fs_read", {"path": "proj/x.py"}, ctx)
    assert read_result.ok, f"read failed: {read_result.error}"

    # fs_patch requires must_exist=True, so it can't create new files
    result = registry.call(
        "fs_patch", {"path": "proj/x.py", "old": "old", "new": "new"}, ctx
    )
    assert result.ok, result.output + result.error
    lines = result.output.splitlines()
    note_lines = [line for line in lines if line.startswith("note:")]
    # fs_patch should NOT produce a note because it can't create new files
    assert len(note_lines) == 0, f"fs_patch produced unexpected note: {result.output}"


# ---------------------------------------------------------------------------
# Task 26: Decline the first write into a new directory named like the workspace
# ---------------------------------------------------------------------------


def test_decline_first_write_into_new_dir(tmp_path: Path) -> None:
    """(a) The FIRST fs_write with path `proj/x.py` when `<workspace>/proj/`
    does not exist is declined: result.ok is False, nothing is written,
    and the error says the working directory is already the workspace root
    `proj`, gives the corrected path `x.py`, and says that repeating the
    identical call creates the subdirectory on purpose."""
    ws = tmp_path / "proj"
    ws.mkdir()
    registry = ToolRegistry()
    ctx = context(ws)

    assert not (ws / "proj").exists(), "precondition: proj/ must not exist"

    result = registry.call("fs_write", {"path": "proj/x.py", "content": "hello"}, ctx)
    assert result.ok is False, f"expected decline: {result.output + result.error}"
    assert not (ws / "proj").exists(), "decline must not create the directory"

    combined = result.output + result.error
    assert "proj" in combined.lower(), f"error must mention workspace name 'proj': {combined!r}"
    assert "x.py" in combined, f"error must suggest corrected path 'x.py': {combined!r}"
    assert "repeating" in combined.lower() or "repeat" in combined.lower(), \
        f"error must mention repeating creates subdirectory: {combined!r}"


def test_second_identical_call_writes_with_note(tmp_path: Path) -> None:
    """(b) The SECOND identical call (same path, same context) writes the file
    and still carries the Task 25 note."""
    ws = tmp_path / "proj"
    ws.mkdir()
    registry = ToolRegistry()
    ctx = context(ws)

    # First call declines
    r1 = registry.call("fs_write", {"path": "proj/x.py", "content": "hello"}, ctx)
    assert r1.ok is False

    # Second call writes
    r2 = registry.call("fs_write", {"path": "proj/x.py", "content": "hello"}, ctx)
    assert r2.ok, f"second call should succeed: {r2.output + r2.error}"
    assert (ws / "proj" / "x.py").exists()
    assert (ws / "proj" / "x.py").read_text(encoding="utf-8") == "hello"

    lines = r2.output.splitlines()
    note_lines = [line for line in lines if line.startswith("note:")]
    assert len(note_lines) >= 1, f"second call should carry the note: {r2.output}"


def test_corrected_path_writes_after_decline(tmp_path: Path) -> None:
    """(c) After a decline, a call with the corrected path `x.py` writes normally."""
    ws = tmp_path / "proj"
    ws.mkdir()
    registry = ToolRegistry()
    ctx = context(ws)

    # First call declines
    r1 = registry.call("fs_write", {"path": "proj/x.py", "content": "hello"}, ctx)
    assert r1.ok is False

    # Corrected path writes normally
    r2 = registry.call("fs_write", {"path": "x.py", "content": "corrected"}, ctx)
    assert r2.ok, f"corrected path should succeed: {r2.output + r2.error}"
    assert (ws / "x.py").read_text(encoding="utf-8") == "corrected"


def test_no_decline_when_dir_already_exists(tmp_path: Path) -> None:
    """(d) When `<workspace>/proj/` already exists as a directory there is no
    decline and no note."""
    ws = tmp_path / "proj"
    ws.mkdir()
    (ws / "proj").mkdir()  # pre-create the directory
    registry = ToolRegistry()
    ctx = context(ws)

    result = registry.call("fs_write", {"path": "proj/x.py", "content": "hello"}, ctx)
    assert result.ok, f"should succeed when dir exists: {result.output + result.error}"

    lines = result.output.splitlines()
    note_lines = [line for line in lines if line.startswith("note:")]
    assert len(note_lines) == 0, f"no note expected: {result.output}"


def test_normal_and_nested_paths_no_decline(tmp_path: Path) -> None:
    """(e) Normal and nested paths never decline."""
    ws = tmp_path / "proj"
    ws.mkdir()
    registry = ToolRegistry()
    ctx = context(ws)

    for p in ("x.py", "src/x.py"):
        result = registry.call("fs_write", {"path": p, "content": "hello"}, ctx)
        assert result.ok, f"for '{p}': {result.output + result.error}"


def test_prefix_only_match_no_decline(tmp_path: Path) -> None:
    """(e) A prefix-only match (`proj-docs/x.py`) never declines."""
    ws = tmp_path / "proj"
    ws.mkdir()
    registry = ToolRegistry()
    ctx = context(ws)

    result = registry.call("fs_write", {"path": "proj-docs/x.py", "content": "hello"}, ctx)
    assert result.ok, f"prefix match should succeed: {result.output + result.error}"


def test_declined_set_is_per_run(tmp_path: Path) -> None:
    """(f) The declined set is per run: a fresh context declines again."""
    ws = tmp_path / "proj"
    ws.mkdir()
    registry = ToolRegistry()

    # First context declines
    ctx1 = context(ws)
    r1 = registry.call("fs_write", {"path": "proj/x.py", "content": "hello"}, ctx1)
    assert r1.ok is False

    # Fresh context declines again (same path, same workspace)
    ctx2 = context(ws)
    r2 = registry.call("fs_write", {"path": "proj/x.py", "content": "hello"}, ctx2)
    assert r2.ok is False, f"fresh context should also decline: {r2.output + r2.error}"


def test_fs_patch_and_multi_edit_unchanged(tmp_path: Path) -> None:
    """(g) `fs_patch` and `fs_multi_edit` are unchanged."""
    ws = tmp_path / "proj"
    ws.mkdir()
    (ws / "proj").mkdir()  # avoid the note for fs_write
    (ws / "proj" / "x.py").write_text("old\n", encoding="utf-8")
    registry = ToolRegistry()
    ctx = context(ws)

    # Read first so fs_patch can modify
    read_result = registry.call("fs_read", {"path": "proj/x.py"}, ctx)
    assert read_result.ok

    # fs_patch works normally
    result = registry.call(
        "fs_patch", {"path": "proj/x.py", "old": "old", "new": "new"}, ctx
    )
    assert result.ok, f"fs_patch should work: {result.output + result.error}"
    assert (ws / "proj" / "x.py").read_text(encoding="utf-8") == "new\n"

    # fs_multi_edit works normally
    read_result2 = registry.call("fs_read", {"path": "proj/x.py"}, ctx)
    assert read_result2.ok
    result2 = registry.call(
        "fs_multi_edit",
        {"path": "proj/x.py", "edits": [{"old": "new", "new": "multi"}]},
        ctx,
    )
    assert result2.ok, f"fs_multi_edit should work: {result2.output + result2.error}"
    assert (ws / "proj" / "x.py").read_text(encoding="utf-8") == "multi\n"



def test_the_write_guard_suggests_the_root_relative_path_not_a_doubled_one(tmp_path: Path) -> None:
    """Reviewer: the hint said `use proj/proj/app.py`, steering the model into the mistake."""
    ws = tmp_path / "proj"
    ws.mkdir()
    registry = ToolRegistry()
    ctx = context(ws)
    first = registry.call("fs_write", {"path": "proj/app.py", "content": "x"}, ctx)
    assert first.ok is False
    assert "use app.py instead" in first.error
    assert "proj/proj" not in first.error
    assert not (ws / "proj").exists()
    second = registry.call("fs_write", {"path": "proj/app.py", "content": "x"}, ctx)
    assert second.ok is True
    assert "the file is at proj/app.py" in second.output
    assert "root-relative path would be app.py" in second.output
    assert "proj/proj" not in second.output


def test_argv_keeps_legitimate_uses_of_operator_looking_arguments(tmp_path: Path) -> None:
    """Reviewer: `find ... -exec rm {} ;`, `grep -e "|"` and /usr/bin/kill were refused."""
    from faraday_ops.workbench import tools as tools_mod

    ctx = context(workspace(tmp_path))
    for argv in (
        ["find", ".", "-name", "*.pyc", "-exec", "rm", "{}", ";"],
        ["grep", "-e", "|", "f"],
        ["git", "commit", "-m", ";"],
        ["kill", "-0", "1"],
        ["echo", "a", "&&", "b"],
    ):
        assert tools_mod._shell_argv(ctx, {"argv": argv}) == argv, argv


def test_argv_still_refuses_shell_syntax_and_says_what_to_do(tmp_path: Path) -> None:
    from faraday_ops.workbench import tools as tools_mod

    ctx = context(workspace(tmp_path))
    for argv in (["cd", "sub"], ["ls", "&&", "pwd"], ["ls", "|", "wc"], ["ls", ">", "out"]):
        with pytest.raises(tools_mod.ToolError, match="script"):
            tools_mod._shell_argv(ctx, {"argv": argv})
    off = context(tmp_path, sandbox="off")
    with pytest.raises(tools_mod.ToolError, match="sandbox, which is off"):
        tools_mod._shell_argv(off, {"argv": ["cd", "sub"]})


def test_a_write_without_a_path_says_what_is_missing(tmp_path: Path) -> None:
    # A local model sent a whole file as `content` and left `path` out. The old behaviour
    # defaulted to the workspace root and failed with a raw IsADirectoryError, which the
    # model could not act on: it repeated the identical call five times.
    root = workspace(tmp_path)
    registry = ToolRegistry()
    ctx = context(root)

    for tool, args in (
        ("fs_write", {"content": "x"}),
        ("fs_patch", {"old": "a", "new": "b"}),
    ):
        result = registry.call(tool, args, ctx)
        assert result.ok is False
        assert "path" in result.error
        assert "IsADirectoryError" not in result.error


def test_a_write_to_a_directory_names_the_directory_and_the_fix(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    (root / "assets").mkdir()
    registry = ToolRegistry()
    ctx = context(root)

    for target in ("assets", "."):
        result = registry.call("fs_write", {"path": target, "content": "x"}, ctx)
        assert result.ok is False
        assert "directory" in result.error
        assert "IsADirectoryError" not in result.error


def test_multi_edit_with_a_path_in_an_edit_says_it_changes_one_file(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "a.py").write_text("x = 1\n")
    (root / "b.py").write_text("x = 1\n")
    ctx = context(root)
    registry = ToolRegistry()
    edits = [{"path": "a.py", "old": "1", "new": "2"}, {"path": "b.py", "old": "1", "new": "2"}]
    result = registry.call("fs_multi_edit", {"path": "a.py", "edits": edits}, ctx)
    assert not result.ok and "one file" in result.error and "b.py" in result.error
    assert (root / "a.py").read_text() == "x = 1\n"
    registry.call("fs_read", {"path": "a.py"}, ctx)
    same = registry.call("fs_multi_edit", {"path": "a.py", "edits": edits[:1]}, ctx)
    assert same.ok, same.error
