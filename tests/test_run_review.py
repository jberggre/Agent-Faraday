"""What one run did, told from its own record."""
from __future__ import annotations

import threading
from pathlib import Path

import pytest

from faraday_ops import cli, paths
from faraday_ops.control import server as control_server
from faraday_ops.workbench import driver, review
from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from test_workbench_projects import request
from test_workbench_runtime import make_runtime


def tool(name, target="", ok=True, error="", **arguments):
    return {"kind": "run.tool", "created_at": "2026-12-01T10:00:05+00:00", "data": {
        "tool": name, "target": target, "arguments": arguments, "result": {"ok": ok, "error": error, "data": {}}}}


def row(status="succeeded", reason="completed"):
    return {"id": "run-1", "prompt": "do it", "status": status, "reason": reason,
            "created_at": "2026-12-01T10:00:00+00:00", "updated_at": "2026-12-01T10:01:30+00:00"}


def end(text="done", kind="run.done", **data):
    return {"kind": kind, "data": {"text": text, "steps": 4, "usage": {"prompt": 10, "completion": 5}, **data}}


def test_the_timeline_is_plain_words_with_times_and_collapses_repeats():
    found = review.review(row(), [
        {"kind": "run.started", "data": {"model": "gemma4:12b"}},
        tool("fs_list"), tool("fs_read", "a.txt"), tool("fs_read", "a.txt"), tool("fs_write", "b.txt"),
        tool("shell_run", "pytest -q", ok=False, error="exit status 1"), end(),
    ], [])
    assert [(t["what"], t["ok"], t["times"]) for t in found["timeline"]] == [
        ("Looked at the files", True, 1), ("Read a.txt", True, 2), ("Wrote b.txt", True, 1),
        ("Ran pytest -q: exit status 1", False, 1)]
    assert found["timeline"][0]["at"] == 5 and found["seconds"] == 90
    assert (found["changed"], found["steps"], found["tokens"], found["model"]) == (["b.txt"], 4, 15, "gemma4:12b")


def test_going_round_in_circles_is_named_with_what_to_say_instead():
    found = review.review(row("failed", "tool_loop: fs_read repeated"), [tool("fs_read", "a.txt", path="a.txt")] * 5, [])
    assert "It did the same thing 5 times: read a.txt." in found["notes"]
    assert any("which file" in line for line in found["advice"])
    assert found["ending"] == "It got stuck repeating the same action."


def test_refused_and_unanswered_requests_are_named():
    asked = [{"kind": "network", "target": "pip install x", "status": "denied", "tool": "shell_run"},
             {"kind": "write", "target": "a.txt", "status": "approved", "tool": "fs_write"},
             {"kind": "write", "target": "b.txt", "status": "expired", "tool": "fs_write"}]
    found = review.review(row("failed", "x"), [], asked)
    assert [a["answer"] for a in found["asked"]] == ["refused", "allowed", "not answered in time"]
    assert any("pip install x" in n for n in found["notes"]) and any("not allowed" in a for a in found["advice"])


def test_failures_are_counted_and_numbers_do_not_split_them():
    events = [tool("fs_read", "a", ok=False, error=f"line {i} is bad", n=i) for i in range(3)] + [tool("fs_read", "b")]
    assert "3 of its 4 actions failed; most often (3×): line N is bad" in review.review(row(), events, [])["notes"]


@pytest.mark.parametrize(("event", "word"), [
    ({"kind": "run.check", "data": {"command": "pytest", "ok": False}}, "did not pass"),
    ({"kind": "run.model_retry", "data": {}}, "did not answer"),
    ({"kind": "run.resumed", "data": {"waited_s": 12.4}}, "waited 12 seconds"),
    (end("x\n\nCheck: this answer says it wrote file(s) that are not in the workspace: `a`."), "not there"),
    (end("x so they may be made up: `$3`."), "nobody gave it"),
])
def test_each_kind_of_trouble_gets_a_note(event, word):
    assert any(word in note for note in review.review(row(), [event], [])["notes"])


@pytest.mark.parametrize("reason", ["step budget spent (60)", "runtime budget spent (1800s)"])
def test_running_out_suggests_a_smaller_piece(reason):
    assert "smaller piece" in review.review(row("failed", reason), [], [])["advice"][0]


def test_a_good_run_has_nothing_to_complain_about():
    found = review.review(row(), [tool("fs_write", "a.txt"), end()], [])
    assert found["notes"] == [] and found["advice"] == []


def test_a_damaged_record_is_still_readable():
    found = review.review(
        {"id": "r", "status": "running"},
        [{"kind": "run.tool", "data": None}, {"kind": "run.tool", "data": {"result": "x", "arguments": "y"}}, {}], [{}])
    assert found["status"] == "running" and review.text(found)


def test_long_records_and_control_characters_are_bounded():
    events = [tool("fs_read", f"f{i}\x1b[31m.txt") for i in range(500)]
    found = review.review(row(), events, [])
    assert len(found["timeline"]) == review.MAX_TIMELINE + 1 and "\x1b" not in review.text(found)


# --- through the runtime, the service and the command line -----------------------------------

@pytest.fixture
def finished(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    runtime, _f, workspace, store, _b = make_runtime(tmp_path, [
        ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": "a.txt", "content": "x"}}]), ModelReply(text="done")])
    started = runtime.start(RunRequest("write a.txt", str(workspace)))
    driver.drive(runtime, started["run_id"], timeout_s=20)
    return runtime, started["run_id"], store


def test_a_real_run_can_be_reviewed(finished):
    runtime, run_id, _s = finished
    found = runtime.review(run_id)
    assert found["changed"] == ["a.txt"] and found["status"] == "succeeded"
    assert any(t["what"] == "Wrote a.txt" for t in found["timeline"])
    with pytest.raises(WorkbenchError) as info:
        runtime.review("run-nope")
    assert info.value.status == 404


def test_the_command_shows_the_latest_run_or_the_one_named(finished, tmp_path, monkeypatch, capsys):
    _runtime, run_id, _store = finished
    monkeypatch.setattr(paths, "workbench_db", lambda *_a, **_k: tmp_path / "workbench.db")
    assert cli.main(["review"]) == 0
    assert "Wrote a.txt" in capsys.readouterr().out
    assert cli.main(["review", run_id, "--json"]) == 0
    assert f'"run_id": "{run_id}"' in capsys.readouterr().out
    assert cli.main(["review", "run-nope"]) == 1


def test_the_command_with_no_runs_says_so_and_makes_no_database(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(paths, "workbench_db", lambda *_a, **_k: tmp_path / "none.db")
    assert cli.main(["review"]) == 1
    assert "no runs" in capsys.readouterr().err and not (tmp_path / "none.db").exists()


def test_the_review_route_needs_the_token(tmp_path: Path):
    class Stub:
        def review(self, run_id):
            return {"ok": True, "run_id": run_id}

    sock, token_path = tmp_path / "c.sock", tmp_path / "c.token"
    server = control_server.make_server({}, socket_path=sock, token_path=token_path,
                                        snapshot_fn=lambda _cfg: {"ok": True}, workbench=Stub())
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    try:
        route = "/v1/workbench/runs/run-1/review"
        assert request(sock, route, "")[0] == 401
        assert request(sock, route, token_path.read_text().strip())[1]["run_id"] == "run-1"
    finally:
        server.shutdown()
        server.server_close()


# --- found by review ------------------------------------------------------------------------

@pytest.mark.parametrize("data", [
    None, {}, {"tool": None}, {"tool": 123}, {"tool": []}, {"tool": {}}, {"result": {"ok": "false"}, "tool": "fs_write"},
    {"steps": "?"}, {"usage": {"prompt": {}, "completion": "1.5"}}, {"waited_s": "soon"}, {"waited_s": None}, "text", 7,
])
@pytest.mark.parametrize("kind", ["run.tool", "run.done", "run.resumed", "run.check", "run.model_fallback"])
def test_no_damaged_event_stops_a_review(kind, data):
    found = review.review(row(), [{"kind": kind, "data": data}] * 4, [])
    assert review.text(found)


def test_times_with_and_without_a_zone_can_be_mixed():
    event = {**tool("fs_list"), "created_at": "2026-12-01T10:00:07"}
    found = review.review({**row(), "updated_at": "2026-12-01T10:00:30"}, [event], [])
    assert (found["timeline"][0]["at"], found["seconds"]) == (7, 30)


def test_two_large_writes_of_the_same_text_to_different_files_are_not_a_repeat():
    events = [tool("fs_write", f"{n}.txt", content="x" * 5000, path=f"{n}.txt") for n in "abc"]
    assert review.review(row(), events, [])["notes"] == []


def test_a_write_that_did_not_say_it_worked_changed_nothing():
    event = tool("fs_write", "a.txt")
    event["data"]["result"]["ok"] = "false"
    assert review.review(row(), [event], [])["changed"] == []


def test_a_run_still_going_is_counted_from_what_it_has_done():
    found = review.review({**row("running", ""), "updated_at": row()["created_at"]}, [tool("fs_list"), tool("fs_read", "a")], [])
    assert (found["steps"], found["seconds"]) == (2, 5)


def test_nothing_recorded_reaches_the_terminal_as_control_characters():
    event = tool("fs_write", "a\x1b[2J.txt")
    found = review.review({**row(), "id": "run\x1b]0;x\x07"}, [event], [{"status": "odd\x1b[31m", "target": "t\x1b", "kind": "k"}])
    assert "\x1b" not in review.text(found) and "\x07" not in review.text(found)
