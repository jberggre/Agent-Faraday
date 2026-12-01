"""Runs whose tools work in the conversation's own worktree while the project stays its identity."""
from __future__ import annotations

import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from faraday_ops import paths, session
from faraday_ops.workbench import consent, convtree, delegate, driver, recall, trust
from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from faraday_ops.workbench.service import WorkbenchService
from faraday_ops.workbench.store import WorkbenchStore
from test_workbench_runtime import make_runtime

ON = {"workbench": {"runtime": {"worktree_per_conversation": True}}}


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(repo), *args],
        capture_output=True, text=True, check=True,
    )
    return done.stdout.strip()


def write(path: str, content: str) -> ModelReply:
    return ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": path, "content": content}}])


def setup(tmp_path: Path, monkeypatch, replies, cfg=ON):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    runtime, fake, workspace, store, bus = make_runtime(tmp_path, replies, cfg=cfg)
    git(workspace, "init", "-q", "-b", "main")
    git(workspace, "config", "user.name", "t")
    git(workspace, "config", "user.email", "t@example.invalid")
    (workspace / "a.txt").write_text("old\n")
    git(workspace, "add", "-A")
    git(workspace, "commit", "-qm", "first")
    return runtime, fake, workspace, store


def go(runtime, workspace: Path, session_id: str = "", own_tree: bool = True, **extra) -> dict:
    request = RunRequest("change things", str(workspace), session_id=session_id, **extra)
    started = runtime.start(request, own_tree=own_tree)
    driver.drive(runtime, started["run_id"], timeout_s=20, approve="sandboxed")
    return runtime.inspect(started["run_id"])


def final(payload: dict) -> str:
    return [e for e in payload["events"] if e["kind"] == "run.done"][-1]["data"]["text"]


def event(payload: dict, kind: str) -> dict:
    return next(e["data"] for e in payload["events"] if e["kind"] == kind)


def test_off_by_default(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(tmp_path, monkeypatch, [write("n.txt", "x"), ModelReply(text="done")], cfg={})
    payload = go(runtime, workspace)
    assert (workspace / "n.txt").exists()
    assert payload["run"]["worktree"] == ""
    assert not (workspace / ".worktrees").exists()


def test_edits_land_in_the_worktree_and_the_run_keeps_the_projects_name(tmp_path, monkeypatch):
    runtime, fake, workspace, store = setup(tmp_path, monkeypatch, [write("n.txt", "x"), ModelReply(text="done")])
    payload = go(runtime, workspace)
    tree = Path(payload["run"]["worktree"])
    assert (tree / "n.txt").read_text() == "x" and not (workspace / "n.txt").exists()
    assert payload["run"]["workspace"] == str(workspace)
    assert [r["id"] for r in store.list_runs(workspace=str(workspace))] == [payload["run"]["id"]]
    record = session.load_session(payload["run"]["session_id"], directory=paths.sessions_dir())
    assert record["cwd"] == str(workspace)
    assert event(payload, "run.started")["worktree"] == str(tree)


def test_the_report_says_where_the_changes_are(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(tmp_path, monkeypatch, [write("n.txt", "x"), ModelReply(text="done")])
    payload = go(runtime, workspace)
    text = final(payload)
    assert str(Path(payload["run"]["worktree"]).relative_to(workspace)) in text
    assert "faraday/conv-" in text and "1 changed file is" in text


def test_a_run_that_changed_nothing_does_not_mention_it(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(tmp_path, monkeypatch, [ModelReply(text="just an answer")])
    assert final(go(runtime, workspace)) == "just an answer"


def test_the_second_turn_uses_the_same_worktree(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(
        tmp_path, monkeypatch,
        [write("n.txt", "x"), ModelReply(text="done"), write("m.txt", "y"), ModelReply(text="done")],
    )
    first = go(runtime, workspace)["run"]
    second = go(runtime, workspace, first["session_id"])["run"]
    assert first["worktree"] == second["worktree"]
    assert (Path(second["worktree"]) / "n.txt").exists() and (Path(second["worktree"]) / "m.txt").exists()


def test_a_conversation_keeps_its_worktree_after_the_setting_is_turned_off(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(
        tmp_path, monkeypatch,
        [write("n.txt", "x"), ModelReply(text="done"), write("m.txt", "y"), ModelReply(text="done")],
    )
    first = go(runtime, workspace)["run"]
    runtime.cfg = {}
    second = go(runtime, workspace, first["session_id"], own_tree=False)["run"]
    assert second["worktree"] == first["worktree"] and not (workspace / "m.txt").exists()


def test_a_conversation_begun_in_the_project_stays_there(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(
        tmp_path, monkeypatch,
        [write("n.txt", "x"), ModelReply(text="done"), write("m.txt", "y"), ModelReply(text="done")], cfg={},
    )
    first = go(runtime, workspace)["run"]
    git(workspace, "add", "-A")
    git(workspace, "commit", "-qm", "clean again")
    runtime.cfg = ON
    second = go(runtime, workspace, first["session_id"])["run"]
    assert second["worktree"] == "" and (workspace / "m.txt").exists()


def test_a_start_the_budget_refused_does_not_decide_where_the_conversation_works(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(tmp_path, monkeypatch, [write("n.txt", "x"), ModelReply(text="done")])
    real = runtime._preflight_budget
    runtime._preflight_budget = lambda: (False, "no minutes", {"allowed": False, "minutes": 0})
    refused = runtime.start(RunRequest("change things", str(workspace)), own_tree=True)
    assert not (workspace / ".worktrees").exists()
    runtime._preflight_budget = real
    assert go(runtime, workspace, refused["session_id"])["run"]["worktree"]


def test_only_an_interactive_start_gets_one(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(tmp_path, monkeypatch, [write("n.txt", "x"), ModelReply(text="done")])
    assert go(runtime, workspace, own_tree=False)["run"]["worktree"] == ""
    assert (workspace / "n.txt").exists()


def test_the_service_start_is_interactive(tmp_path, monkeypatch):
    runtime, _f, workspace, store = setup(tmp_path, monkeypatch, [ModelReply(text="hi")])
    seen = {}
    monkeypatch.setattr(runtime, "start", lambda request, **kw: seen.update(kw) or {"session_id": ""})
    service = WorkbenchService.__new__(WorkbenchService)
    service.runtime, service.workspace_service = runtime, None
    service.start_run({"prompt": "p", "workspace": str(workspace)})
    assert seen == {"own_tree": True}


def test_uncommitted_work_keeps_the_project_folder_and_says_why(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(tmp_path, monkeypatch, [write("n.txt", "x"), ModelReply(text="done")])
    (workspace / "a.txt").write_text("owner is typing\n")
    payload = go(runtime, workspace)
    assert payload["run"]["worktree"] == "" and (workspace / "n.txt").exists()
    assert "1 uncommitted change" in event(payload, "run.started")["worktree_note"]


def test_the_owner_can_start_from_the_last_commit_or_stay_in_the_folder(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(
        tmp_path, monkeypatch, [ModelReply(text="one"), ModelReply(text="two")]
    )
    (workspace / "a.txt").write_text("owner is typing\n")
    tree = Path(go(runtime, workspace, worktree="commit")["run"]["worktree"])
    assert (tree / "a.txt").read_text() == "old\n"
    assert go(runtime, workspace, worktree="off")["run"]["worktree"] == ""


@pytest.mark.parametrize(("sent", "kept"), [("commit", "commit"), ("off", "off"), ("", ""), ("../x", ""), (7, "")])
def test_only_the_known_choices_are_read_from_a_request(sent, kept):
    assert RunRequest.from_body({"prompt": "p", "workspace": "/w", "worktree": sent}).worktree == kept


def test_a_damaged_worktree_stops_the_turn_instead_of_moving_to_the_project(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(
        tmp_path, monkeypatch, [write("n.txt", "x"), ModelReply(text="done"), write("m.txt", "y"), ModelReply(text="d")]
    )
    first = go(runtime, workspace)["run"]
    (Path(first["worktree"]) / ".git").write_text("gitdir: /nowhere\n")
    with pytest.raises(WorkbenchError) as info:
        runtime.start(RunRequest("again", str(workspace), session_id=first["session_id"]), own_tree=True)
    assert info.value.code == "worktree_unavailable"
    assert not runtime._workspaces and runtime._gpu_token is None


def test_two_conversations_in_one_project_do_not_block_each_other(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(tmp_path, monkeypatch, [ModelReply(text="one")])
    runtime._workspaces.add(str(workspace))  # another conversation is at work in the project itself
    assert go(runtime, workspace)["run"]["status"] == "succeeded"


def test_one_conversation_still_cannot_run_twice_at_once(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(tmp_path, monkeypatch, [ModelReply(text="one")])
    first = go(runtime, workspace)["run"]
    runtime._workspaces.add(first["worktree"])
    with pytest.raises(WorkbenchError) as info:
        runtime.start(RunRequest("again", str(workspace), session_id=first["session_id"]), own_tree=True)
    assert info.value.code == "workspace_busy"


def test_falling_back_to_a_busy_project_is_refused(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(tmp_path, monkeypatch, [ModelReply(text="one")])
    (workspace / "a.txt").write_text("owner is typing\n")
    runtime._workspaces.add(str(workspace))
    with pytest.raises(WorkbenchError) as info:
        runtime.start(RunRequest("go", str(workspace)), own_tree=True)
    assert info.value.code == "workspace_busy"
    assert runtime._workspaces == {str(workspace)} and runtime._gpu_token is None


def test_a_finished_run_frees_its_folder(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(tmp_path, monkeypatch, [ModelReply(text="one")])
    go(runtime, workspace)
    deadline = time.monotonic() + 5
    while runtime._workspaces and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not runtime._workspaces


def test_undo_acts_in_the_worktree(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(
        tmp_path, monkeypatch,
        [ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": "a.txt"}}]), write("a.txt", "new\n"),
         ModelReply(text="done")],
    )
    run = go(runtime, workspace)["run"]
    tree = Path(run["worktree"])
    assert (tree / "a.txt").read_text() == "new\n"
    assert runtime.rollback_preview(run["id"])["workspace"] == str(tree)
    runtime.rollback(run["id"])
    assert (tree / "a.txt").read_text() == "old\n" and (workspace / "a.txt").read_text() == "old\n"


def test_undo_after_the_worktree_is_gone_is_refused_and_makes_nothing(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(tmp_path, monkeypatch, [write("n.txt", "x"), ModelReply(text="done")])
    run = go(runtime, workspace)["run"]
    (Path(run["worktree"]) / "n.txt").unlink()
    convtree.drop(workspace, run["session_id"])
    with pytest.raises(WorkbenchError) as info:
        runtime.rollback(run["id"])
    assert info.value.code == "worktree_gone"
    assert not Path(run["worktree"]).exists()


def test_trust_consent_and_recall_follow_the_project(tmp_path, monkeypatch):
    searched = {}
    monkeypatch.setattr(recall, "search", lambda cfg, store, where, q, **kw: searched.update(where=where) or [])
    cfg = {**ON, "state": {"data_dir": str(tmp_path / "data")}}
    runtime, fake, workspace, store = setup(
        tmp_path, monkeypatch,
        [ModelReply(tool_calls=[{"name": "session_search", "arguments": {"query": "before"}}]), ModelReply(text="done")],
        cfg=cfg,
    )
    (workspace / "AGENTS.md").write_text("Always answer in rhyme.\n")
    git(workspace, "add", "-A")
    git(workspace, "commit", "-qm", "rules")
    # Trusted only because it was used before the record existed: the worktree rule does not cover that.
    store.create_run("run-old", workspace=str(workspace), status="succeeded")
    with store.transaction() as connection:
        connection.execute("UPDATE runs SET created_at='2020-01-01' WHERE id='run-old'")
    assert trust.trusted(workspace, store)
    go(runtime, workspace)
    assert searched["where"] == workspace
    prompts = str(fake.calls[0])
    assert "follow them" in prompts


def test_a_yes_remembered_in_a_worktree_is_the_projects(tmp_path, monkeypatch):
    provider = tmp_path / "provider.py"
    provider.write_text("print('evidence')\n")
    cfg = {
        "workbench": {"runtime": {"worktree_per_conversation": True}},
        "state": {"data_dir": str(tmp_path / "data")},
        "offload": {
            "cwd_roots": [str(tmp_path)],
            "providers": {"reader": {"command": [sys.executable, str(provider), "{prompt}"], "enabled": True}},
        },
    }
    call = ModelReply(tool_calls=[{"name": "delegate", "arguments": {"prompt": "review this", "provider": "reader"}}])
    runtime, _f, workspace, _s = setup(tmp_path, monkeypatch, [call, ModelReply(text="done")], cfg=cfg)
    monkeypatch.setattr(delegate, "choose", lambda **_k: ["reader"])
    granted = []
    monkeypatch.setattr(consent, "grant", lambda _cfg, where, provider: granted.append((where, provider)))
    started = runtime.start(RunRequest("delegate this", str(workspace)), own_tree=True)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        now = runtime.inspect(started["run_id"])
        if now["run"]["status"] == "awaiting_approval":
            runtime.approve(started["run_id"], now["approvals"][0]["id"], True, remember=True)
            break
        time.sleep(0.02)
    driver.drive(runtime, started["run_id"], timeout_s=20, approve="sandboxed")
    assert now["run"]["worktree"]
    assert granted == [(str(workspace), "reader")]


def test_committing_in_the_worktree_leaves_the_projects_branch_alone(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(
        tmp_path, monkeypatch,
        [write("n.txt", "x"),
         ModelReply(tool_calls=[{"name": "git_commit", "arguments": {"message": "add n", "paths": ["n.txt"]}}]),
         ModelReply(text="done")],
    )
    before = git(workspace, "rev-parse", "main")
    request = RunRequest("add n.txt and commit it", str(workspace))
    started = runtime.start(request, own_tree=True)
    driver.drive(runtime, started["run_id"], timeout_s=20, approve="sandboxed")
    run = runtime.inspect(started["run_id"])["run"]
    assert git(workspace, "rev-parse", "main") == before
    assert git(Path(run["worktree"]), "log", "-1", "--format=%s") == "add n"
    now = convtree.state(workspace, run["session_id"])
    assert (now.changed, now.commits) == (0, 1)


def test_a_database_from_before_gets_the_column_and_keeps_its_version(tmp_path):
    path = tmp_path / "old.db"
    first = WorkbenchStore(path)
    first.migrate()
    first.create_run("run-old", workspace="/w", prompt="p")
    connection = sqlite3.connect(path)
    connection.execute("ALTER TABLE runs DROP COLUMN worktree")
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    connection.commit()
    connection.close()
    store = WorkbenchStore(path)
    store.migrate()
    assert store.run("run-old")["worktree"] == ""
    assert store.schema_version == version
    assert store.create_run("run-new", workspace="/w", worktree="/w/.worktrees/x")["worktree"] == "/w/.worktrees/x"
    assert WorkbenchStore(path).run("run-new")["worktree"] == "/w/.worktrees/x"


# --- bringing it back through the runtime and the service -----------------------------------

def test_the_copy_is_shown_brought_and_removed_by_run(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(tmp_path, monkeypatch, [write("n.txt", "x\n"), ModelReply(text="done")])
    run = go(runtime, workspace)["run"]
    info = runtime.copy(run["id"])
    assert info["files"] == ["n.txt"] and "+x" in info["diff"] and info["path"] == run["worktree"]
    assert runtime.copy_bring(run["id"], info["digest"])["files"] == ["n.txt"]
    assert (workspace / "n.txt").read_text() == "x\n"
    assert runtime.copy(run["id"])["files"] == []
    assert runtime.copy_drop(run["id"])["branch"].startswith("faraday/conv-")
    assert not Path(run["worktree"]).exists()
    assert not runtime._workspaces


def test_a_report_after_bringing_does_not_say_it_is_still_waiting(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(
        tmp_path, monkeypatch, [write("n.txt", "x\n"), ModelReply(text="done"), ModelReply(text="an answer")]
    )
    run = go(runtime, workspace)["run"]
    runtime.copy_bring(run["id"], runtime.copy(run["id"])["digest"])
    assert final(go(runtime, workspace, run["session_id"])) == "an answer"


def test_a_run_without_a_copy_has_nothing_to_show(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(tmp_path, monkeypatch, [ModelReply(text="done")], cfg={})
    run = go(runtime, workspace)["run"]
    for call in (lambda: runtime.copy(run["id"]), lambda: runtime.copy_bring(run["id"], "x"), lambda: runtime.copy_drop(run["id"])):
        with pytest.raises(WorkbenchError) as info:
            call()
        assert (info.value.status, info.value.code) == (409, "no_copy")
    with pytest.raises(WorkbenchError) as info:
        runtime.copy("run-nope")
    assert info.value.status == 404


@pytest.mark.parametrize("busy", ["worktree", "workspace"])
def test_nothing_is_brought_or_removed_while_a_run_is_at_work(tmp_path, monkeypatch, busy):
    runtime, _f, workspace, _s = setup(tmp_path, monkeypatch, [write("n.txt", "x\n"), ModelReply(text="done")])
    run = go(runtime, workspace)["run"]
    digest = runtime.copy(run["id"])["digest"]
    runtime._workspaces.add(run[busy])
    with pytest.raises(WorkbenchError) as info:
        runtime.copy_bring(run["id"], digest)
    assert info.value.code == "workspace_busy"
    assert not (workspace / "n.txt").exists()
    assert runtime._workspaces == {run[busy]}


def test_a_refused_bring_says_why_and_frees_the_folders(tmp_path, monkeypatch):
    runtime, _f, workspace, _s = setup(tmp_path, monkeypatch, [write("n.txt", "x\n"), ModelReply(text="done")])
    run = go(runtime, workspace)["run"]
    with pytest.raises(WorkbenchError) as info:
        runtime.copy_bring(run["id"], "stale")
    assert info.value.code == "copy_refused" and "changed since" in str(info.value)
    with pytest.raises(WorkbenchError) as info:
        runtime.copy_drop(run["id"])
    assert info.value.code == "copy_refused" and "uncommitted" in str(info.value)
    assert not runtime._workspaces


def test_the_copy_routes_need_the_token_and_pass_only_text_digests(tmp_path):
    from faraday_ops.control import server as control_server
    from test_workbench_projects import request
    import threading

    class Stub:
        digests: list = []

        def copy(self, run_id):
            return {"ok": True, "run_id": run_id, "files": []}

        def copy_bring(self, run_id, digest):
            self.digests.append(digest)
            return {"ok": True}

        def copy_drop(self, run_id):
            return {"ok": True, "dropped": run_id}

    stub = Stub()
    socket_path, token_path = tmp_path / "c.sock", tmp_path / "c.token"
    server = control_server.make_server(
        {}, socket_path=socket_path, token_path=token_path, snapshot_fn=lambda _cfg: {"ok": True}, workbench=stub
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        token = token_path.read_text().strip()
        base = "/v1/workbench/runs/run-1/copy"
        assert request(socket_path, base, "")[0] == 401
        for press in ("bring", "drop"):
            assert request(socket_path, f"{base}/{press}", "", method="POST", body={})[0] == 401
        assert request(socket_path, base, token)[1]["run_id"] == "run-1"
        request(socket_path, f"{base}/bring", token, method="POST", body={"digest": "abc"})
        request(socket_path, f"{base}/bring", token, method="POST", body={"digest": ["abc"]})
        assert stub.digests == ["abc", ""]
        assert request(socket_path, f"{base}/drop", token, method="POST", body={})[1]["dropped"] == "run-1"
    finally:
        server.shutdown()
        server.server_close()
