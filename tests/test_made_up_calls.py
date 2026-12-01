"""A tool nobody has is refused without asking the owner; a promise to do something is not an ending."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from faraday_ops import paths
from faraday_ops.workbench import driver, promises
from faraday_ops.workbench.mcp import McpManager
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from test_workbench_runtime import make_runtime


def call(tool):
    return ModelReply(tool_calls=[{"name": "mcp_call", "arguments": {"tool": tool, "arguments": {}}}])


def go(tmp_path, monkeypatch, replies, prompt="go", **kw):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    runtime, fake, workspace, _s, _b = make_runtime(tmp_path, replies, **kw)
    started = runtime.start(RunRequest(prompt, str(workspace)))
    payload = driver.drive(runtime, started["run_id"], timeout_s=20)
    return payload, fake


def told(fake):
    return next(str(m["content"]) for m in fake.calls[-1]["messages"] if m.get("role") == "tool")


@pytest.mark.parametrize("mcp", [None, SimpleNamespace(knows=lambda _n: False)])
def test_a_made_up_tool_is_refused_and_the_owner_is_not_asked(tmp_path, monkeypatch, mcp):
    payload, fake = go(tmp_path, monkeypatch, [call("calendar_magic"), ModelReply(text="done")], mcp=mcp)
    assert payload["approvals"] == [] and "no connected tool" in told(fake)


@pytest.mark.parametrize("name", ["pdf_to_text", "excel_read", "read_docx", "xlsx.reader", "notebook_open"])
def test_a_made_up_reader_is_pointed_at_fs_read(tmp_path, monkeypatch, name):
    _payload, fake = go(tmp_path, monkeypatch, [call(name), ModelReply(text="done")])
    assert "fs_read" in told(fake)


def test_a_tool_that_is_there_still_asks(tmp_path, monkeypatch):
    mcp = SimpleNamespace(knows=lambda n: n == "mail.send", call_by_tool=lambda *_a, **_k: {"success": True, "result": {}})
    payload, _fake = go(tmp_path, monkeypatch, [call("mail.send"), ModelReply(text="done")], mcp=mcp)
    assert [a["tool"] for a in payload["approvals"]] == ["mcp_call"]


def test_the_tool_is_not_offered_when_nothing_is_connected(tmp_path, monkeypatch):
    _p, fake = go(tmp_path, monkeypatch, [ModelReply(text="done")])
    assert "mcp_call" not in {t["function"]["name"] for t in fake.calls[0]["tools"]}
    _p, fake = go(tmp_path / "b", monkeypatch, [ModelReply(text="done")], mcp=SimpleNamespace(knows=lambda _n: True))
    assert "mcp_call" in {t["function"]["name"] for t in fake.calls[0]["tools"]}


def test_the_manager_knows_names_by_their_prefix_and_never_starts_a_connector(monkeypatch):
    manager = McpManager.__new__(McpManager)
    rows = {
        "a": SimpleNamespace(id="a", prefix="", connector=False), "ops": SimpleNamespace(id="ops", prefix="ops_", connector=False),
        "mine": SimpleNamespace(id="mine", prefix="", connector=True),
    }
    asked = []
    monkeypatch.setattr(manager, "_load", lambda: rows)
    monkeypatch.setattr(manager, "tools", lambda sid: asked.append(sid) or {"tools": [{"name": "a.read", "remote": "read"}]})
    assert manager.knows("a.x") and manager.knows("ops_health") and manager.knows("mine.send") and asked == []
    assert manager.knows("read") and not manager.knows("nope") and not manager.knows("")
    assert "mine" not in asked


# --- promises --------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "Please wait a moment while I gather these details.", "**Step 1**\nI am executing: `hostname -I` and `whoami`.",
    "I will provide the final command in my next response once the tool output is in.",
    "Let me check that for you now.", "I'll run the tests and get back to you.", "I am running this now to get the info.",
])
def test_these_promise_something(text):
    assert promises.made(text)


@pytest.mark.parametrize("text", [
    "Run `ssh you@host` and wait for the prompt.", "I ran the tests; they pass.", "Please wait for the light to turn green.",
    "The server will run on port 80.", "If you like, I will add tests.", "I will not change this file.",
    "Done. Let me know if you want more.", "It checks the file and runs the tests.", "You will need to wait a moment.",
    "I'll leave the tests as they are.",
])
def test_these_do_not(text):
    assert not promises.made(text)


def test_a_promise_is_asked_to_be_kept_once(tmp_path, monkeypatch):
    payload, fake = go(tmp_path, monkeypatch, [ModelReply(text="I am executing: `ls`."), ModelReply(text="Here it is: nothing.")])
    asked = next(m["content"] for m in fake.calls[1]["messages"] if "nothing was run" in str(m["content"]))
    assert "tool call" in asked and payload["run"]["status"] == "succeeded"
    payload, fake = go(tmp_path / "b", monkeypatch, [ModelReply(text="Please wait a moment while I look."), ModelReply(text="Please wait a moment while I look.")])
    assert payload["run"]["status"] == "succeeded" and len(fake.calls) == 2
