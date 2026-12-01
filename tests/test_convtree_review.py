"""What the first review of conversation worktrees found (2026-12-01)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from faraday_ops import session as session_mod
from faraday_ops.workbench import convtree, gitsafe, recall, sandbox, tools
from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from faraday_ops.workbench.service import WorkbenchService
from test_conversation_worktree_runs import event, go, setup, write
from test_convtree import ID, git, repo  # noqa: F401 - the fixture


def evil(tmp_path: Path) -> tuple[Path, Path]:
    marker = tmp_path / "ran"
    script = tmp_path / "evil.sh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\n")
    script.chmod(0o755)
    return script, marker


def test_an_external_diff_program_is_never_run_by_a_safe_git_call(repo, tmp_path):  # noqa: F811
    script, marker = evil(tmp_path)
    git(repo, "config", "diff.external", str(script))
    (repo / "a.txt").write_text("two\n")
    gitsafe.run(["git", *gitsafe.SAFE_OPTIONS, "-C", str(repo), "diff"], repo, write=True)
    assert not marker.exists()
    shown = gitsafe.run(["git", *gitsafe.SAFE_OPTIONS, "-C", str(repo), "diff", "--no-ext-diff"], repo, write=True)
    assert "+two" in shown.stdout


class Roots:
    def resolve(self, value):
        return Path(value)


def service_for(runtime=None) -> WorkbenchService:
    service = WorkbenchService.__new__(WorkbenchService)
    service.workspace_service, service.runtime = Roots(), runtime
    return service


@pytest.mark.parametrize("key", ["diff.external", "core.fsmonitor", "diff.x.textconv", "filter.x.clean"])
def test_the_apps_diff_never_runs_what_a_project_names(repo, tmp_path, key):  # noqa: F811
    script, marker = evil(tmp_path)
    (repo / ".gitattributes").write_text("*.txt diff=x filter=x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "m")
    git(repo, "config", key, str(script))
    (repo / "a.txt").write_text("two\n")
    marker.unlink(missing_ok=True)
    assert "+two" in service_for().diff(str(repo), "a.txt")["diff"]
    (repo / "new.txt").write_text("n\n")
    assert service_for().diff(str(repo), "new.txt")["diff"] == "+n"
    assert not marker.exists()


def test_the_apps_diff_of_a_conversation_shows_its_copy(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(tmp_path, monkeypatch, [write("n.txt", "x\n"), ModelReply(text="done")])
    run = go(runtime, workspace)["run"]
    service = service_for(runtime)
    assert service.diff(str(workspace), "n.txt", run["id"])["diff"] == "+x"
    assert service.diff(str(workspace), "n.txt")["diff"] == ""
    with pytest.raises(WorkbenchError):
        service.diff(str(tmp_path), "n.txt", run["id"])  # another project's run


@pytest.mark.skipif(not sandbox.available(), reason="no usable bwrap")
def test_a_copy_made_while_a_command_runs_is_not_quarantined(repo, monkeypatch):  # noqa: F811
    ctx = tools.ToolContext(repo, session_mod.Session(), sandbox="workspace-write")
    real = tools._run_argv_unscanned

    def meanwhile(*args, **kwargs):
        convtree.open(repo, ID)
        return real(*args, **kwargs)

    monkeypatch.setattr(tools, "_run_argv_unscanned", meanwhile)
    result = tools._run_argv(ctx, [sys.executable, "-c", "print(1)"])
    assert result.ok, result.error
    assert convtree.state(repo, ID) is not None


@pytest.mark.skipif(not sandbox.available(), reason="no usable bwrap")
def test_a_planted_folder_that_only_looks_like_a_copy_is_still_quarantined(repo, tmp_path):  # noqa: F811
    ctx = tools.ToolContext(repo, session_mod.Session(), sandbox="workspace-write")
    planted = f".worktrees/conv-{ID}"
    result = tools._run_argv(
        ctx, ["sh", "-c", f"mkdir -p {planted} && echo 'gitdir: {tmp_path}' > {planted}/.git"]
    )
    assert not result.ok and "quarantined" in result.error
    assert not (repo / planted / ".git").exists()


def test_a_helper_agent_recalls_the_projects_conversations(tmp_path, monkeypatch):
    searched = []
    monkeypatch.setattr(recall, "search", lambda cfg, store, where, q, **kw: searched.append(where) or [])
    runtime, _f, workspace, _s = setup(
        tmp_path, monkeypatch,
        [ModelReply(tool_calls=[{"name": "agent_spawn", "arguments": {"prompt": "what did we decide"}}]),
         ModelReply(tool_calls=[{"name": "session_search", "arguments": {"query": "decide"}}]),
         ModelReply(text="nothing"), ModelReply(text="done")],
    )
    go(runtime, workspace)
    assert searched == [workspace]


@pytest.mark.parametrize("which", ["file", "record"])
def test_a_null_byte_in_a_git_file_is_refused_not_a_crash(repo, which):  # noqa: F811
    tree = convtree.open(repo, ID)
    if which == "file":
        (tree.path / ".git").write_bytes(b"gitdir: /a\0b\n")
    else:
        (repo / ".git" / "worktrees" / tree.path.name / "gitdir").write_bytes(b"/a\0b\n")
    with pytest.raises(convtree.Unavailable):
        convtree.state(repo, ID)


def test_a_client_that_can_ask_is_asked_about_uncommitted_work(tmp_path, monkeypatch):
    runtime, _f, workspace, store = setup(tmp_path, monkeypatch, [write("n.txt", "x"), ModelReply(text="done")])
    (workspace / "a.txt").write_text("owner is typing\n")
    with pytest.raises(WorkbenchError) as info:
        runtime.start(RunRequest("go", str(workspace), worktree="ask"), own_tree=True)
    assert (info.value.status, info.value.code) == (409, "worktree_choice")
    assert "1 uncommitted change" in str(info.value)
    assert not runtime._workspaces and runtime._gpu_token is None
    assert store.list_runs(workspace=str(workspace)) == []
    assert not (workspace / "n.txt").exists()


def test_a_client_that_can_ask_is_not_asked_when_there_is_nothing_to_choose(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(tmp_path, monkeypatch, [write("n.txt", "x"), ModelReply(text="done")])
    (workspace / ".gitmodules").write_text("")
    git(workspace, "add", "-A")
    git(workspace, "commit", "-qm", "m")
    payload = go(runtime, workspace, worktree="ask")
    assert payload["run"]["worktree"] == "" and "submodules" in event(payload, "run.started")["worktree_note"]


def test_asking_is_read_from_a_request():
    assert RunRequest.from_body({"prompt": "p", "workspace": "/w", "worktree": "ask"}).worktree == "ask"


def test_the_service_passes_the_run_to_the_diff_route(tmp_path):
    from faraday_ops.control import server as control_server
    from test_workbench_projects import request
    import threading

    class Stub:
        seen: list = []

        def diff(self, *args):
            self.seen.append(args)
            return {"ok": True}

    stub, sock, token_path = Stub(), tmp_path / "c.sock", tmp_path / "c.token"
    server = control_server.make_server({}, socket_path=sock, token_path=token_path,
                                        snapshot_fn=lambda _cfg: {"ok": True}, workbench=stub)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    try:
        token = token_path.read_text().strip()
        request(sock, "/v1/workbench/diff?project=/p&file=a", token)
        request(sock, "/v1/workbench/diff?project=/p&file=a&run=run-1", token)
        assert stub.seen == [("/p", "a", ""), ("/p", "a", "run-1")]
    finally:
        server.shutdown()
        server.server_close()


def test_git_still_works_for_a_project_with_no_external_diff(repo):  # noqa: F811
    (repo / "a.txt").write_text("two\n")
    done = gitsafe.run(["git", *gitsafe.SAFE_OPTIONS, "-C", str(repo), "diff"], repo)
    assert "+two" in done.stdout and isinstance(done, subprocess.CompletedProcess)
