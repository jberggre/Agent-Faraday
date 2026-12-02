"""A search engine's robot check is reported as what it is, once, and the run is not sent back to it."""
from __future__ import annotations

import urllib.error
from pathlib import Path

from faraday_ops import session
from faraday_ops.workbench import tools_web
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from faraday_ops.workbench.tools import ToolRegistry
from faraday_ops.workbench.tools_base import ToolContext
from test_workbench_runtime import make_runtime, wait_for

CHALLENGE = (
    b"<html><body><div class='anomaly-modal__title'>Unfortunately, bots use DuckDuckGo too.</div>"
    b"<p>Please complete the following challenge to confirm this search was made by a human.</p>"
    b"</body></html>"
)


class _Resp:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self.body, self.status = body, status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        return self.body


def _opener(calls: list[str], body: bytes = CHALLENGE, status: int = 202, error: Exception | None = None):
    class _Opener:
        def open(self, request, timeout=0):
            calls.append(request.full_url)
            if error is not None:
                raise error
            return _Resp(body, status)

    return lambda allow_private: _Opener()


def _ctx(tmp_path: Path) -> ToolContext:
    root = tmp_path / "work"
    root.mkdir(exist_ok=True)
    return ToolContext(root, session.Session(perms="manual"))


def test_the_robot_check_is_named_not_called_no_results(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(tools_web, "_opener", _opener([]))
    result = ToolRegistry().call("web_search", {"query": "developer portfolio"}, _ctx(tmp_path))
    assert not result.ok
    assert "no results" not in result.error
    assert "refusing automated" in result.error
    assert "web_fetch" in result.error and "carry on" in result.error


def test_http_refusals_are_named_too(tmp_path: Path, monkeypatch) -> None:
    error = urllib.error.HTTPError("https://x", 429, "Too Many Requests", {}, None)  # type: ignore[arg-type]
    monkeypatch.setattr(tools_web, "_opener", _opener([], error=error))
    result = ToolRegistry().call("web_search", {"query": "q"}, _ctx(tmp_path))
    assert not result.ok and "refusing automated" in result.error


def test_a_real_empty_answer_is_still_no_results(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(tools_web, "_opener", _opener([], body=b"<html>nothing</html>", status=200))
    result = ToolRegistry().call("web_search", {"query": "q"}, _ctx(tmp_path))
    assert not result.ok and "no results" in result.error


def test_it_does_not_go_back_to_the_search_engine_in_the_same_run(tmp_path: Path, monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(tools_web, "_opener", _opener(calls))
    ctx = _ctx(tmp_path)
    first = ToolRegistry().call("web_search", {"query": "one"}, ctx)
    second = ToolRegistry().call("web_search", {"query": "two"}, ctx)
    assert len(calls) == 1
    assert not second.ok and second.error == first.error


def test_the_run_asks_for_one_approval_and_the_second_search_is_answered_without_one(tmp_path: Path, monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(tools_web, "_opener", _opener(calls))
    search = lambda q: {"name": "web_search", "arguments": {"query": q}}  # noqa: E731
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(tool_calls=[search("one")]),
            ModelReply(tool_calls=[search("two")]),
            ModelReply(text="carrying on from what I know"),
        ],
    )
    started = runtime.start(RunRequest("find examples", str(workspace)))
    run_id = started["run_id"]
    waiting = wait_for(runtime, run_id, {"awaiting_approval"})
    runtime.approve(run_id, waiting["approvals"][0]["id"], True)
    done = wait_for(runtime, run_id, {"succeeded", "failed"})
    assert done["run"]["status"] == "succeeded"
    assert len(done["approvals"]) == 1
    assert len(calls) == 1
    tools = [e["data"] for e in done["events"] if e["kind"] == "run.tool"]
    assert len(tools) == 2 and all("refusing automated" in t["result"]["error"] for t in tools)
