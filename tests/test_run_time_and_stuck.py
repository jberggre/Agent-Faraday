"""A run that is short of time or going in circles is told, and its ending is told truthfully."""
from __future__ import annotations

import io
import json
import time

import pytest

from faraday_ops import budget, headless, paths
from faraday_ops.workbench import driver, review, sandbox
from faraday_ops.workbench.model import FakeModel, ModelReply
from faraday_ops.workbench.runtime import RunRequest
from test_workbench_runtime import make_runtime, wait_for


class Slow(FakeModel):
    """Answers like FakeModel, `pause` seconds at a time."""

    def __init__(self, replies, pause):
        super().__init__(replies)
        self.pause = pause

    def chat(self, *args, should_cancel=None, **kwargs):
        until = time.monotonic() + self.pause
        while time.monotonic() < until:
            if should_cancel is not None and should_cancel():
                break
            time.sleep(0.01)
        return super().chat(*args, should_cancel=should_cancel, **kwargs)


def read(path="note.txt") -> ModelReply:
    return ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": path}}])


def write(path, content) -> ModelReply:
    return ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": path, "content": content}}])


def shell(*argv) -> ModelReply:
    return ModelReply(tool_calls=[{"name": "shell_run", "arguments": {"argv": list(argv)}}])


def said(fake) -> str:
    return "\n".join(str(m.get("content")) for m in fake.calls[-1]["messages"])


def test_the_model_is_told_once_when_time_is_running_out(tmp_path):
    fake = Slow([read("a"), read("b"), read("c"), read("d"), ModelReply(text="done")], 0.5)
    runtime, _f, workspace, _s, _b = make_runtime(tmp_path, [], model=fake, runtime_s=2.6)
    run = runtime.start(RunRequest("go", str(workspace)))
    wait_for(runtime, run["run_id"], {"succeeded", "failed"}, timeout=10)
    text = said(fake)
    assert text.count("[time:") == 1
    assert "Run the tests now" in text


def test_a_run_with_plenty_of_time_hears_nothing_about_it(tmp_path):
    runtime, fake, workspace, _s, _b = make_runtime(tmp_path, [read(), ModelReply(text="done")], runtime_s=600)
    run = runtime.start(RunRequest("go", str(workspace)))
    wait_for(runtime, run["run_id"], {"succeeded"})
    assert "[time:" not in said(fake)


def test_a_timeout_is_not_called_the_owner_stopping_it(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    runtime, _f, workspace, store, _b = make_runtime(
        tmp_path, [], model=Slow([read(f"f{i}.txt") for i in range(50)], 0.35), runtime_s=60
    )
    run = runtime.start(RunRequest("go", str(workspace)))
    driver.drive(runtime, run["run_id"], timeout_s=0.5, approve="none")
    row = store.run(run["run_id"])
    assert row["status"] == "cancelled" and row["reason"] == "timed out after 0.5s"
    events = store.events(run["run_id"]) if hasattr(store, "events") else runtime.inspect(run["run_id"])["events"]
    found = review.review(row, events, [])
    assert found["ending"] == "It ran out of time before finishing."
    assert any("longer" in line for line in found["advice"])


def test_a_run_the_owner_stops_still_says_so(tmp_path):
    runtime, _f, workspace, store, _b = make_runtime(
        tmp_path, [], model=Slow([read(f"f{i}.txt") for i in range(50)], 0.35)
    )
    run = runtime.start(RunRequest("go", str(workspace)))
    time.sleep(0.3)
    runtime.cancel(run["run_id"])
    wait_for(runtime, run["run_id"], {"cancelled"})
    row = store.run(run["run_id"])
    assert row["reason"] == "owner cancelled the run"
    assert review.review(row, runtime.inspect(run["run_id"])["events"], [])["ending"] == "You stopped it."


def test_the_command_line_says_it_once(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    work = tmp_path / "w"
    work.mkdir()
    out = io.StringIO()
    code = headless.run_headless(
        {"workbench": {"workspaces": {"roots": [str(tmp_path)]}}}, "go", str(work), approve="none", fmt="json",
        timeout_s=0.6, out=out, model_factory=lambda *_a: Slow([read(f"f{i}.txt") for i in range(50)], 0.35), store_path=tmp_path / "s.db",
        budget_path=tmp_path / "b.json",
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
    )
    report = json.loads(out.getvalue())
    assert code == 3 and report["timed_out"] is True
    assert report["text"].startswith("timed out after 0.6s") and "owner cancelled" not in report["text"]


@pytest.mark.skipif(not sandbox.available(), reason="no usable bwrap")
def test_the_owners_check_is_run_before_time_is_up(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    fake = Slow([write("a.txt", "good"), *[read("a.txt")] * 60], 0.4)
    runtime, _f, workspace, _s, _b = make_runtime(tmp_path, [], model=fake, runtime_s=12)
    run = runtime.start(RunRequest("make it good", str(workspace), until="grep -q good a.txt"))
    driver.drive(runtime, run["run_id"], timeout_s=12, approve="sandboxed")
    payload = runtime.inspect(run["run_id"])
    assert payload["run"]["status"] == "succeeded", payload["run"]
    text = [e["data"]["text"] for e in payload["events"] if e["kind"] == "run.done"][-1]
    assert "time was nearly up" in text.lower() and "passed (try 1)" in text


@pytest.mark.skipif(not sandbox.available(), reason="no usable bwrap")
def test_a_failing_early_check_leaves_it_working(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    fake = Slow([write("a.txt", "bad"), *[read("a.txt")] * 60], 0.4)
    runtime, _f, workspace, _s, _b = make_runtime(tmp_path, [], model=fake, runtime_s=12)
    run = runtime.start(RunRequest("make it good", str(workspace), until="grep -q good a.txt"))
    driver.drive(runtime, run["run_id"], timeout_s=12, approve="sandboxed")
    payload = runtime.inspect(run["run_id"])
    assert payload["run"]["status"] != "succeeded"
    assert sum(e["kind"] == "run.check" for e in payload["events"]) == 1


@pytest.mark.skipif(not sandbox.available(), reason="no usable bwrap")
def test_changing_and_failing_again_and_again_gets_a_word(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    replies = []
    for n in range(3):
        replies += [write("a.py", f"# {n}\n"), shell("python3", "-c", f"raise SystemExit('broken {n}')")]
    runtime, fake, workspace, _s, _b = make_runtime(tmp_path, [*replies, ModelReply(text="done")])
    run = runtime.start(RunRequest("fix", str(workspace)))
    driver.drive(runtime, run["run_id"], timeout_s=30, approve="sandboxed")
    text = said(fake)
    assert text.count("You have changed the code and run it 3 times") == 1
    assert "one cause" in text


@pytest.mark.skipif(not sandbox.available(), reason="no usable bwrap")
def test_fixing_one_test_after_another_is_not_going_in_circles(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    replies = []
    for n in range(4):
        replies += [
            write(f"t{n}.py", "x = 1\n"), shell("python3", "-c", "raise SystemExit(1)"),
            write(f"t{n}.py", "x = 2\n"), shell("python3", "-c", "print('1 passed')"),
        ]
    runtime, fake, workspace, _s, _b = make_runtime(tmp_path, [*replies, ModelReply(text="done")])
    run = runtime.start(RunRequest("fix", str(workspace)))
    driver.drive(runtime, run["run_id"], timeout_s=30, approve="sandboxed")
    assert "You have changed the code and run it" not in said(fake)


def _ask(tmp_path, *calls):
    runtime, fake, workspace, _s, _b = make_runtime(tmp_path, [*calls, ModelReply(text="done")])
    (workspace / "a.txt").write_text("one two\n")
    run = runtime.start(RunRequest("edit", str(workspace)))
    driver.drive(runtime, run["run_id"], timeout_s=30, approve="sandboxed")
    return workspace, fake


EDIT = {"old": "one", "new": "ONE"}


@pytest.mark.parametrize(
    "arguments",
    [
        {"path": "a.txt", "edits": json.dumps([EDIT])},
        {"path": "a.txt", "edits": EDIT},
        {"path": "a.txt", **EDIT},
    ],
)
def test_an_edit_in_a_slightly_wrong_shape_is_understood(tmp_path, arguments):
    workspace, _f = _ask(
        tmp_path, read("a.txt"), ModelReply(tool_calls=[{"name": "fs_multi_edit", "arguments": arguments}])
    )
    assert (workspace / "a.txt").read_text() == "ONE two\n"


@pytest.mark.skipif(not sandbox.available(), reason="no usable bwrap")
@pytest.mark.parametrize("argv", [json.dumps(["python3", "-c", "print(6*7)"]), "python3 -c 'print(6*7)'"])
def test_a_command_given_as_text_is_understood(tmp_path, argv):
    _w, fake = _ask(tmp_path, ModelReply(tool_calls=[{"name": "shell_run", "arguments": {"argv": argv}}]))
    assert "42" in said(fake)


def test_a_broken_list_is_refused_with_the_shape_to_use(tmp_path):
    _w, fake = _ask(tmp_path, ModelReply(tool_calls=[{"name": "shell_run", "arguments": {"argv": '["python3", "-c'}}]))
    assert 'argv must be a list such as ["python3", "-c", "print(1)"]' in said(fake)


DITHER = "".join(f"Hmm, {'that is one way to see it and there are others ' * 8}. Actually, no. Wait, again.\n" for _ in range(20))


class Talker(FakeModel):
    """Streams each text reply piece by piece, and stops when told to, as a real model does."""

    def chat(self, messages, tools, *, on_delta=None, should_cancel=None):
        from faraday_ops.workbench.model import ModelCancelled

        self.calls.append({"messages": list(messages), "tools": tools})
        reply = self.responses.pop(0)
        for start in range(0, len(reply.text or ""), 200):
            if should_cancel is not None and should_cancel():
                raise ModelCancelled("stopped")
            on_delta(reply.text[start : start + 200])
        return reply


def _talk(tmp_path, replies):
    runtime, fake, workspace, store, _b = make_runtime(tmp_path, [], model=Talker(replies))
    run = runtime.start(RunRequest("fix it", str(workspace)))
    payload = wait_for(runtime, run["run_id"], {"succeeded", "failed"})
    return payload, fake, store


def test_an_answer_that_goes_back_and_forth_is_stopped_and_asked_for_one_step(tmp_path):
    payload, fake, store = _talk(tmp_path, [ModelReply(text=DITHER), ModelReply(text="It cannot be done: a contradicts b.")])
    assert payload["run"]["status"] == "succeeded"
    last = fake.calls[-1]["messages"]
    assert "Choose one now" in str(last[-1]["content"])
    assert len(str(last[-2]["content"])) <= 1500
    found = review.review(store.run(payload["run"]["id"]), payload["events"], [])
    assert any("back and forth" in note for note in found["notes"])


def test_it_is_stopped_twice_at_most(tmp_path):
    payload, fake, _s = _talk(tmp_path, [ModelReply(text=DITHER)] * 3)
    assert payload["run"]["status"] == "succeeded" and len(fake.calls) == 3


@pytest.mark.parametrize(
    "text",
    [
        "The report follows. " + "This section explains one part of the design in full. " * 200,
        "```\n" + "Wait\nHmm\nActually, no\n" * 300 + "```\n" + "Done. " * 10,
        "Hmm, interesting. Actually, it is simple. " + "The rest is plain explanation of what was done. " * 150,
    ],
)
def test_a_long_plain_answer_is_left_alone(tmp_path, text):
    payload, fake, _s = _talk(tmp_path, [ModelReply(text=text)])
    assert payload["run"]["status"] == "succeeded" and len(fake.calls) == 1


def _piece(offset, limit=20):
    return ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": "big.py", "offset": offset, "limit": limit}}])


@pytest.mark.parametrize(("limit", "times"), [(20, 1), (200, 0)])
def test_reading_one_file_in_slivers_gets_a_word_once(tmp_path, limit, times):
    runtime, fake, workspace, _s, _b = make_runtime(
        tmp_path, [*[_piece(n * 30 + 1, limit) for n in range(8)], ModelReply(text="done")]
    )
    (workspace / "big.py").write_text("\n".join(f"line {n} of a file" for n in range(900)))
    run = runtime.start(RunRequest("read", str(workspace)))
    wait_for(runtime, run["run_id"], {"succeeded"})
    assert said(fake).count("read 300 lines at a time") == times


@pytest.mark.skipif(not sandbox.available(), reason="no usable bwrap")
def test_a_failing_commands_last_lines_are_kept(tmp_path):
    body = "print('first line'); [print('ok', n, 'x' * 80) for n in range(2000)]; print('FAILED the_one'); raise SystemExit(1)"
    _w, fake = _ask(tmp_path, shell("python3", "-c", body))
    text = said(fake)
    assert "FAILED the_one" in text and "first line" in text
    assert text.count("… output truncated …") == 1


@pytest.mark.skipif(not sandbox.available(), reason="no usable bwrap")
@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("printf 'a\\nb\\nc\\n' 2>&1 | tail -1", "c"),
        ("echo one && echo two > two.txt && cat two.txt", "two"),
        ("cat a.t*", "one two"),
        ("python3 -c \"print('x | y')\"", "x | y"),
        ("grep -e '|' a.txt ; echo status $?", "status 1"),
    ],
)
def test_shell_syntax_in_command_text_means_what_it_says(tmp_path, command, expected):
    _w, fake = _ask(tmp_path, ModelReply(tool_calls=[{"name": "shell_run", "arguments": {"command": command}}]))
    result = [m for m in fake.calls[-1]["messages"] if m.get("role") == "tool"][-1]["content"]
    assert expected in result, result


def test_shell_syntax_stays_refused_without_the_sandbox():
    from faraday_ops.workbench import argshape

    args = {"command": "echo a | tail -1"}
    assert argshape.repair("shell_run", args, sandboxed=False) == args
    assert argshape.repair("shell_run", args, sandboxed=True) == {"script": "echo a | tail -1"}
    plain = {"command": "pytest -q tests/a.py", "network": True}
    assert argshape.repair("shell_run", plain, sandboxed=True) == plain
    kept = argshape.repair("shell_run", {"command": "a | b", "network": True}, sandboxed=True)
    assert kept == {"script": "a | b", "network": True}


def test_a_refused_command_stays_refused_as_a_script(tmp_path):
    _w, fake = _ask(tmp_path, ModelReply(tool_calls=[{"name": "shell_run", "arguments": {"command": "echo hi && sudo id"}}]))
    assert "uid=" not in said(fake)


@pytest.mark.parametrize(
    "arguments",
    [
        {'items"': json.dumps([{"content": "one", "status": "pending"}])},
        {"items": json.dumps([{"content": "one", "status": "pending"}])},
        {"items": {"content": "one", "status": "pending"}},
    ],
)
def test_a_todo_list_in_a_slightly_wrong_shape_is_understood(arguments):
    from faraday_ops.workbench import argshape

    assert argshape.repair("todo_write", arguments) == {"items": [{"content": "one", "status": "pending"}]}
