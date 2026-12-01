from __future__ import annotations

import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest

from faraday_ops.improve import apply as apply_mod
from faraday_ops.improve import trial as trial_mod
from faraday_ops.improve.store import OpportunityStore


def _git(
    project: Path,
    *args: str,
    input_text: str | None = None,
    check: bool = True,
) -> str:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("GIT_")
    }
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
    result = subprocess.run(
        ["git", "-C", str(project), *args],
        input=input_text,
        capture_output=True,
        text=True,
        check=check,
        env=env,
    )
    return result.stdout.strip()


def _project(tmp_path: Path) -> tuple[Path, str]:
    project = tmp_path / "project"
    project.mkdir()
    _git(project, "init", "-q", "--initial-branch=topic")
    _git(project, "config", "user.name", "Project Owner")
    _git(project, "config", "user.email", "owner@example.com")
    (project / "note.txt").write_text("old\n", encoding="utf-8")
    _git(project, "add", "note.txt")
    _git(project, "commit", "-qm", "base")
    return project, _git(project, "rev-parse", "HEAD")


def _patch() -> str:
    return (
        "diff --git a/note.txt b/note.txt\n"
        "index 489ce0f..3e75765 100644\n"
        "--- a/note.txt\n"
        "+++ b/note.txt\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n"
    )


class ReadingRunner:
    # Mirrors trial._fresh: "A new copy for one command, so no run can leave anything for the next."
    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, argv, cwd, env, timeout):
        args = tuple(argv)
        command = args[args.index("--") + 1 :] if "--" in args else args
        self.calls.append(tuple(command))
        if command[0] == "measure":
            value = "5\n" if (cwd / "note.txt").read_text(encoding="utf-8") == "new\n" else "10\n"
            return subprocess.CompletedProcess(args, 0, value, "")
        if command[0] == "check":
            code = 0 if (cwd / "note.txt").read_text(encoding="utf-8") == "new\n" else 1
            return subprocess.CompletedProcess(args, code, "", "")
        return subprocess.CompletedProcess(args, 127, "", "")


def _ready(
    tmp_path: Path,
    monkeypatch,
    *,
    cause: str = "measured-change",
    ready: bool = True,
):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "faraday-home"))
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    project, base = _project(tmp_path)
    store = OpportunityStore(tmp_path / "improve.db")
    row = store.add(
        project,
        "gap",
        "Make the note clearer",
        cause=cause,
        evidence={"why": "The current measure is too slow."},
    )
    store.advance(row["id"], "researched", "Read the evidence")
    store.advance(row["id"], "planned", "Choose the measured change")
    evidence = {
        "before": 10,
        "after": 5,
        "test": "measure",
        "failed_before": False,
        "passed_after": False,
        "checks": [{"argv": ["check"], "passed_after": True}],
        "files": ["note.txt"],
    }
    store.advance(row["id"], "tested", "The measure improved", evidence=evidence)
    if ready:
        store.advance(row["id"], "ready", "The measure improved", evidence=evidence)
    trial = trial_mod.Trial(
        project,
        base,
        _patch(),
        ("measure",),
        "lower",
        (("check",),),
    )
    result = trial_mod.TrialResult(
        True,
        "measured improvement",
        10,
        5,
        "measure",
        False,
        False,
        ({"argv": ("check",), "passed_after": True},),
        ("note.txt",),
        0.1,
    )
    return project, base, store, row["id"], trial, result


def test_attach_moves_tested_opportunity_to_ready(tmp_path, monkeypatch):
    _project_path, _base, store, item, trial, result = _ready(
        tmp_path, monkeypatch, ready=False
    )

    card = apply_mod.attach(store, item, trial, result, runner=ReadingRunner())

    assert card["id"] == item
    assert store.get(item)["state"] == "ready"


def test_attach_preserves_the_measured_card_and_rejects_tampering(tmp_path, monkeypatch):
    project, base, store, item, trial, result = _ready(tmp_path, monkeypatch)

    runner = ReadingRunner()
    card = apply_mod.attach(store, item, trial, result, runner=runner)

    assert card["what"] == "Make the note clearer"
    assert card["why"] == "The current measure is too slow."
    assert card["before"] == 10
    assert card["after"] == 5
    assert card["files"] == ["note.txt"]
    assert card["diff"] == trial.diff
    assert card["base"] == base
    assert card["measure"] == ["measure"]
    assert card["checks"] == [["check"]]
    assert card["digest"]

    store.save_card(item, {**card, "diff": trial.diff + "# changed\n"})
    with pytest.raises(ValueError, match="hash"):
        apply_mod.apply(store, item, store.issue_approval(item), runner=runner)


def test_apply_creates_review_branch_and_undo_restores_the_original_tree(tmp_path, monkeypatch):
    project, base, store, item, trial, result = _ready(tmp_path, monkeypatch)
    apply_mod.attach(store, item, trial, result, runner=ReadingRunner())
    token = store.issue_approval(item)
    runner = ReadingRunner()

    applied = apply_mod.apply(store, item, token, runner=runner)

    assert applied["state"] == "applied"
    assert (project / "note.txt").read_text(encoding="utf-8") == "new\n"
    assert _git(project, "symbolic-ref", "--short", "HEAD") == "topic"
    assert _git(project, "show", "HEAD:note.txt") == "new"
    assert _git(project, "show", f"faraday/improve-{item}:note.txt") == "new"
    assert _git(project, "show", "-s", "--format=%an <%ae>%n%s", "HEAD") == (
        "Project Owner <owner@example.com>\nMake the note clearer"
    )
    assert not any("Co-authored-by" in line for line in _git(project, "show", "-s", "--format=%B", "HEAD").splitlines())
    assert _git(project, "status", "--porcelain") == ""

    undone = apply_mod.undo(store, item, runner=runner)

    assert undone["state"] == "undone"
    assert (project / "note.txt").read_text(encoding="utf-8") == "old\n"
    assert _git(project, "rev-parse", "HEAD") == base


def test_apply_refuses_dirty_tree_without_changing_refs_or_files(tmp_path, monkeypatch):
    project, base, store, item, trial, result = _ready(tmp_path, monkeypatch)
    apply_mod.attach(store, item, trial, result, runner=ReadingRunner())
    token = store.issue_approval(item)
    (project / "note.txt").write_text("owner work\n", encoding="utf-8")

    with pytest.raises(ValueError, match="clean"):
        apply_mod.apply(store, item, token, runner=ReadingRunner())

    assert (project / "note.txt").read_text(encoding="utf-8") == "owner work\n"
    assert _git(project, "rev-parse", "HEAD") == base
    assert _git(
        project,
        "show-ref",
        "--verify",
        f"refs/heads/faraday/improve-{item}",
        check=False,
    ) == ""


def test_apply_retests_a_moved_base_and_undo_creates_a_revert_when_needed(tmp_path, monkeypatch):
    project, _base, store, item, trial, result = _ready(tmp_path, monkeypatch)
    apply_mod.attach(store, item, trial, result, runner=ReadingRunner())
    (project / "context.txt").write_text("kept\n", encoding="utf-8")
    _git(project, "add", "context.txt")
    _git(project, "commit", "-qm", "move the base")
    moved_head = _git(project, "rev-parse", "HEAD")

    token = store.issue_approval(item)
    applied = apply_mod.apply(store, item, token, runner=ReadingRunner())
    assert _git(project, "rev-parse", "HEAD^") == moved_head
    assert (project / "note.txt").read_text(encoding="utf-8") == "new\n"

    (project / "later.txt").write_text("keep this too\n", encoding="utf-8")
    _git(project, "add", "later.txt")
    _git(project, "commit", "-qm", "later owner work")
    undone = apply_mod.undo(store, item)

    assert undone["state"] == "undone"
    assert undone["commit"]
    assert _git(project, "show", "HEAD:note.txt") == "old"
    assert _git(project, "show", "HEAD:context.txt") == "kept"
    assert _git(project, "show", "HEAD:later.txt") == "keep this too"
    assert _git(project, "show", "-s", "--format=%s", applied["commit"]) == "Make the note clearer"


def test_head_trial_does_not_repeat_a_check_that_failed_on_base(tmp_path, monkeypatch):
    project, base, store, item, trial, result = _ready(tmp_path, monkeypatch)
    apply_mod.attach(store, item, trial, result, runner=ReadingRunner())

    class RejectCommitCheck(ReadingRunner):
        def __init__(self) -> None:
            super().__init__()
            self.checks = 0

        def __call__(self, argv, cwd, env, timeout):
            command = tuple(argv)
            command = command[command.index("--") + 1 :] if "--" in command else command
            result = super().__call__(argv, cwd, env, timeout)
            if command[0] == "check":
                self.checks += 1
                if self.checks == 3:
                    return subprocess.CompletedProcess(argv, 1, "", "check failed")
            return result

    runner = RejectCommitCheck()
    applied = apply_mod.apply(
        store,
        item,
        store.issue_approval(item),
        runner=runner,
    )

    assert applied["state"] == "applied"
    assert runner.checks == 2
    assert (project / "note.txt").read_text(encoding="utf-8") == "new\n"
    assert _git(project, "rev-parse", "HEAD") != base


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: Path) -> None:
        super().__init__("localhost", timeout=5)
        self.unix_path = str(path)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


def _request(path: Path, route: str, token: str, method: str = "GET", body=None):
    connection = UnixHTTPConnection(path)
    encoded = json.dumps(body) if body is not None else None
    headers = {"Authorization": f"Bearer {token}"}
    if encoded is not None:
        headers["Content-Type"] = "application/json"
    connection.request(method, route, body=encoded, headers=headers)
    response = connection.getresponse()
    status = response.status
    payload = json.loads(response.read().decode("utf-8"))
    connection.close()
    return status, payload


def test_control_route_serves_full_card_and_rejects_stale_display_digest(tmp_path, monkeypatch):
    from faraday_ops.control import server as control_server

    _project_path, _base, store, item, trial, result = _ready(tmp_path, monkeypatch)
    card = apply_mod.attach(store, item, trial, result, runner=ReadingRunner())
    socket_path = tmp_path / "control.sock"
    token_path = tmp_path / "control.token"
    server = control_server.make_server(
        {},
        socket_path=socket_path,
        token_path=token_path,
    )
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.05},
        daemon=True,
    )
    thread.start()
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        status, response = _request(socket_path, "/v1/improve/cards", token)
        assert status == 200
        assert response["cards"][0]["diff"] == trial.diff
        assert response["cards"][0]["digest"] == card["digest"]

        status, response = _request(
            socket_path,
            "/v1/improve/apply",
            token,
            "POST",
            {"id": item, "digest": "stale"},
        )
        assert status == 409
        assert "digest" in response["error"]
        assert store.get(item)["state"] == "ready"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_cli_lists_full_cards_and_refuses_apply_without_a_terminal(tmp_path, monkeypatch, capsys):
    from faraday_ops import cli

    _project_path, _base, store, item, trial, result = _ready(tmp_path, monkeypatch)
    apply_mod.attach(store, item, trial, result, runner=ReadingRunner())

    assert cli.cmd_improve({}, cli.build_parser().parse_args(["improve", "cards"])) == 0
    assert '"diff"' in capsys.readouterr().out
    args = cli.build_parser().parse_args(["improve", "apply", item])

    assert cli.cmd_improve({}, args) == 2
    output = capsys.readouterr()
    assert '"diff"' in output.out and "+new" in output.out
    assert "real terminal is required" in output.err
    assert store.get(item)["state"] == "ready"


def test_cli_cards_keeps_applied_card_visible_for_undo(tmp_path, monkeypatch, capsys):
    from faraday_ops import cli

    _project_path, _base, store, item, trial, result = _ready(tmp_path, monkeypatch)
    apply_mod.attach(store, item, trial, result, runner=ReadingRunner())
    apply_mod.apply(store, item, store.issue_approval(item), runner=ReadingRunner())

    assert cli.cmd_improve({}, cli.build_parser().parse_args(["improve", "cards"])) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["cards"][0]["id"] == item
    assert output["cards"][0]["state"] == "applied"
    assert output["cards"][0]["diff"] == trial.diff


_APPLY_CRASH_STEPS = (
    "commit-created",
    "journal-written",
    "ref-created",
    "file-written",
    "index-updated",
    "files-written",
    "branch-updated",
    "record-finished",
)


def _snapshot(project: Path, store: OpportunityStore, item: str) -> dict:
    files = {
        str(path.relative_to(project)): path.read_bytes()
        for path in project.rglob("*")
        if path.is_file() and ".git" not in path.relative_to(project).parts
    }
    return {
        "files": files,
        "index": _git(project, "ls-files", "--stage"),
        "branch": _git(project, "symbolic-ref", "--short", "HEAD"),
        "head": _git(project, "rev-parse", "HEAD"),
        "refs": _git(project, "show-ref", "--heads", check=False),
        "state": store.get(item)["state"],
    }


def _kill_apply_at(
    project: Path, store: OpportunityStore, item: str, token: str, step: str
):
    marker = project.parent / f"reached-{step}"
    script = r"""
import pathlib, subprocess, sys, time
from faraday_ops.improve import apply
from faraday_ops.improve.store import OpportunityStore
project, db, item, token, marker, target = sys.argv[1:]
class Runner:
    def __call__(self, argv, cwd, env, timeout):
        args = tuple(argv)
        command = args[args.index("--") + 1:] if "--" in args else args
        if command[0] == "measure":
            value = "5\n" if (cwd / "note.txt").read_text() == "new\n" else "10\n"
            return subprocess.CompletedProcess(args, 0, value, "")
        if command[0] == "check":
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 127, "", "")
def hook(name):
    if name == target:
        pathlib.Path(marker).write_text(name)
        time.sleep(120)
apply.apply(OpportunityStore(db), item, token, runner=Runner(), hook=hook)
"""
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            script,
            str(project),
            str(store.path),
            item,
            token,
            str(marker),
            step,
        ],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and proc.poll() is None and not marker.exists():
        time.sleep(0.02)
    if not marker.exists():
        if proc.poll() is None:
            os.kill(proc.pid, signal.SIGKILL)
        stderr = proc.communicate(timeout=5)[1].decode("utf-8", errors="replace")
        pytest.fail(f"apply did not reach {step}: {stderr}")
    os.kill(proc.pid, signal.SIGKILL)
    proc.wait(timeout=5)


@pytest.mark.parametrize("step", _APPLY_CRASH_STEPS)
def test_apply_recovers_sigkill_at_each_durable_step(tmp_path, monkeypatch, step):
    project, base, store, item, trial, result = _ready(tmp_path, monkeypatch)
    apply_mod.attach(store, item, trial, result, runner=ReadingRunner())
    token = store.issue_approval(item)
    before = _snapshot(project, store, item)
    _kill_apply_at(project, store, item, token, step)
    with closing(store._connect()) as connection:
        journal = connection.execute(
            "SELECT owner_token_consumed FROM improvement_journal WHERE id=?",
            (item,),
        ).fetchone()
    if step == "commit-created":
        assert journal is None
    else:
        assert journal["owner_token_consumed"] == 1

    if step == "branch-updated":
        assert apply_mod.cards(store)[0]["state"] == "applied"
    else:
        apply_mod.recover(store)

    after = _snapshot(project, store, item)
    completed = step in {"branch-updated", "record-finished"}
    if not completed:
        assert after == before
    else:
        head = _git(project, "rev-parse", "HEAD")
        note_blob = _git(project, "rev-parse", "HEAD:note.txt")
        assert after["files"] == {"note.txt": b"new\n"}
        assert after["index"] == f"100644 {note_blob} 0\tnote.txt"
        assert after["branch"] == "topic"
        assert after["head"] == head != base
        assert after["refs"] == (
            f"{head} refs/heads/faraday/improve-{item}\n{head} refs/heads/topic"
        )
        assert after["state"] == "applied"
    assert apply_mod.recover(store) == []
    assert _snapshot(project, store, item) == after
    with closing(store._connect()) as connection:
        used_at = connection.execute(
            "SELECT used_at FROM approvals WHERE opportunity_id=?", (item,)
        ).fetchone()["used_at"]
    if step == "commit-created":
        assert used_at is None
    else:
        assert used_at is not None


def test_recovery_never_overwrites_a_file_changed_after_crash(tmp_path, monkeypatch):
    project, _base, store, item, _trial, _result = _ready(tmp_path, monkeypatch)
    (project / "extra.txt").write_text("before\n", encoding="utf-8")
    _git(project, "add", "extra.txt")
    _git(project, "commit", "-qm", "add extra file")
    base = _git(project, "rev-parse", "HEAD")
    extra_patch = (
        "diff --git a/extra.txt b/extra.txt\n"
        "index 489ce0f..3e75765 100644\n"
        "--- a/extra.txt\n"
        "+++ b/extra.txt\n"
        "@@ -1 +1 @@\n"
        "-before\n"
        "+after\n"
    )
    trial = trial_mod.Trial(
        project,
        base,
        _patch() + extra_patch,
        ("measure",),
        "lower",
        (("check",),),
    )
    result = trial_mod.TrialResult(
        True,
        "measured improvement",
        10,
        5,
        "measure",
        False,
        False,
        ({"argv": ("check",), "passed_after": True},),
        ("note.txt", "extra.txt"),
        0.1,
    )
    apply_mod.attach(store, item, trial, result, runner=ReadingRunner())
    token = store.issue_approval(item)
    _kill_apply_at(project, store, item, token, "file-written")
    (project / "extra.txt").write_text("owner's newer work\n", encoding="utf-8")
    before_recovery = _snapshot(project, store, item)

    with pytest.raises(ValueError, match="extra.txt"):
        apply_mod.recover(store)

    assert (project / "note.txt").read_text(encoding="utf-8") == "new\n"
    assert (project / "extra.txt").read_text(encoding="utf-8") == "owner's newer work\n"
    assert _snapshot(project, store, item) == before_recovery


def test_improve_parser_accepts_an_id_starting_with_a_dash():
    from faraday_ops import cli

    args = cli.build_parser().parse_args(["improve", "show", "-opportunity"])

    assert args.id == "-opportunity"
    args = cli.build_parser().parse_args(
        ["improve", "show", "--project", "/tmp", "-opportunity"]
    )
    assert args.id == "-opportunity"
    project = Path.cwd()
    _git(project, "check-ref-format", apply_mod._improve_ref(args.id))


def test_cli_exposes_recover_action(tmp_path, monkeypatch, capsys):
    from faraday_ops import cli

    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    args = cli.build_parser().parse_args(["improve", "recover"])

    assert cli.cmd_improve({}, args) == 0
    assert json.loads(capsys.readouterr().out) == {"recovered": []}
