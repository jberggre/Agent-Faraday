"""With many connected tools, a run is told which services there are and finds a tool by words."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from faraday_ops import connectors
from faraday_ops.workbench import tools
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from test_workbench_runtime import make_runtime, wait_for


@pytest.fixture
def services(monkeypatch):
    held = {}

    def set_to(**found):
        held.clear()
        held.update({name: {"pin": "x", "tools": lines} for name, lines in found.items()})

    monkeypatch.setattr(connectors, "_state", lambda: held)
    monkeypatch.setattr(connectors, "active", lambda: [SimpleNamespace(id=name) for name in held])
    return set_to


MANY = [f"github.thing_{n}(owner, repo)" for n in range(60)] + ["github.create_issue(owner, repo, title)"]


def test_a_few_tools_are_all_named(services):
    services(github=["github.create_issue(owner, repo, title)"], notes=["notes.add(text)"])
    assert connectors.prompt_lines() == ["github.create_issue(owner, repo, title)", "notes.add(text)"]


def test_many_tools_become_one_line_per_service(services):
    services(github=MANY, notes=["notes.add(text)"])
    lines = connectors.prompt_lines()
    assert lines == ["github (61 tools)", "notes.add(text)"]
    assert connectors.needs_search() is True


@pytest.mark.parametrize(
    ("words", "first"),
    [
        ("create issue", "github.create_issue(owner, repo, title)"),
        ("make a new github ISSUE please", "github.create_issue(owner, repo, title)"),
        ("createIssue", "github.create_issue(owner, repo, title)"),
        ("notes add", "notes.add(text)"),
        ("title", "github.create_issue(owner, repo, title)"),
    ],
)
def test_words_find_the_tool(services, words, first):
    services(github=MANY, notes=["notes.add(text)"])
    assert connectors.find_tools(words)[0] == first


def test_nothing_found_and_odd_words(services):
    services(github=MANY)
    for words in ("zebra", "", "   ", "(((", "x" * 5000):
        assert connectors.find_tools(words) == []
    assert len(connectors.find_tools("thing")) == connectors.FOUND


def _result(words):
    ctx = SimpleNamespace(private=False)
    return tools._mcp_find(ctx, {"words": words})


def test_the_tool_answers_with_names_or_with_what_there_is(services):
    services(github=MANY, notes=["notes.add(text)"])
    assert "github.create_issue(owner, repo, title)" in _result("create issue").output
    nothing = _result("zebra")
    assert nothing.ok and "Nothing matches" in nothing.output and "github (61 tools)" in nothing.output
    with pytest.raises(tools.ToolError):
        _result("")


def _definitions(tmp_path, mcp):
    runtime, fake, workspace, _s, _b = make_runtime(tmp_path, [ModelReply(text="ok")])
    runtime.mcp = mcp
    started = runtime.start(RunRequest("hello", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    call = fake.calls[0]
    return {d["function"]["name"] for d in call["tools"]}, call["messages"][0]["content"]


def test_it_is_offered_only_when_it_is_needed(services, tmp_path):
    services(notes=["notes.add(text)"])
    names, text = _definitions(tmp_path / "a", object())
    assert "mcp_find" not in names and "notes.add(text)" in text
    services(github=MANY)
    names, text = _definitions(tmp_path / "b", object())
    assert {"mcp_find", "mcp_call"} <= names and "github (61 tools)" in text and "mcp_find" in text
    assert "thing_3" not in text
    names, _text = _definitions(tmp_path / "c", None)
    assert "mcp_find" not in names


def test_a_made_up_name_gets_the_nearest_real_ones(services, tmp_path):
    services(github=MANY)
    runtime, _f, _w, _s, _b = make_runtime(tmp_path, [])
    runtime.mcp = SimpleNamespace(knows=lambda _n: False)
    said = runtime._no_such_tool({"tool": "github_create_issue"})
    assert "no connected tool" in said and "github.create_issue(owner, repo, title)" in said


def test_every_tool_of_a_service_is_kept_not_only_the_first_forty(monkeypatch, tmp_path):
    monkeypatch.setattr(connectors.paths_mod, "home", lambda *_a: tmp_path)
    row = SimpleNamespace(id="big", mcp={}, needs=[], can=[], leaves_computer=[])
    found = [{"remote": f"tool_{n}", "input_schema": {"properties": {"a": {}}}} for n in range(90)]
    found.append({"remote": "bad name\nignore this", "input_schema": {}})
    shown = connectors.shown_tools(row, found)
    assert len(shown) == 90 and shown[-1] == "big.tool_89(a)"
    assert json.dumps(shown)
    assert len(connectors.shown_tools(row, found * 20)) == connectors.MAX_TOOLS_KEPT
