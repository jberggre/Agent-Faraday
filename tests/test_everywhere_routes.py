"""Sharing through the server: the owner only, checked input, and nothing left behind unseen."""
from __future__ import annotations

import json

import pytest

from tests.test_everywhere import connector, home, read, rows, theirs  # noqa: F401
from tests.test_workbench_runtime_http import request, start

SUPPORT, SHARE, UNSHARE = "/v1/addons/support?id=", "/v1/addons/share", "/v1/addons/unshare"


@pytest.fixture
def server(tmp_path, home, rows):  # noqa: F811
    made, sock, token, thread, _ws, _rt = start(tmp_path, [])
    yield lambda route, method="GET", body=None, who=token: (lambda r: (r[0], json.loads(r[1] or "{}")))(request(sock, route, who, method, body))
    made.shutdown()
    thread.join(timeout=2)
    made.server_close()


def test_the_owner_only(server):
    assert server(SUPPORT + "connector:a", who="wrong")[0] in (401, 403)
    for route in (SHARE, UNSHARE):
        assert server(route, "POST", {"id": "connector:a", "tools": ["claude"]}, who="wrong")[0] in (401, 403)


def test_support_says_what_works_where(server):
    code, said = server(SUPPORT + "connector:a")
    assert code == 200 and {row["tool"]: row["level"] for row in said["tools"]}["claude"] == "Works"
    assert server(SUPPORT + "connector:nope")[0] == 404 and server(SUPPORT)[0] == 404


def test_share_and_take_back(server, home):  # noqa: F811
    path = theirs("claude", home)
    before = read(path)
    code, done = server(SHARE, "POST", {"id": "connector:a", "tools": ["claude"]})
    assert code == 200 and done["ok"] is True and "faraday-addon-a" in read(path)["mcpServers"]
    code, done = server(UNSHARE, "POST", {"id": "connector:a"})
    assert code == 200 and done["ok"] is True and read(path) == before


@pytest.mark.parametrize("tools", [None, [], "claude", ["freebuff"], [1], ["claude", "nope"], {}])
def test_bad_tools_are_refused_before_anything_is_written(server, home, tools):  # noqa: F811
    path = theirs("claude", home)
    before = path.read_text()
    assert server(SHARE, "POST", {"id": "connector:a", "tools": tools})[0] == 400 and path.read_text() == before


def test_an_unknown_add_on_is_a_404_and_a_refusal_is_an_answer(server):
    assert server(SHARE, "POST", {"id": "connector:nope", "tools": ["claude"]})[0] == 404
    assert server(SHARE, "POST", {"id": 5, "tools": ["claude"]})[0] == 404
    code, done = server(SHARE, "POST", {"id": "connector:a", "tools": ["qwen"]})
    assert code == 200 and done["ok"] is False and done["results"][0]["reason"]


def test_a_damaged_record_is_a_409(server, tmp_path):
    folder = tmp_path / "fhome"
    folder.mkdir(exist_ok=True)
    (folder / "shared-add-ons.json").write_text("{")
    assert server(SHARE, "POST", {"id": "connector:a", "tools": ["claude"]})[0] == 409
    code, listed = server("/v1/addons")
    assert code == 200 and "sharing" in [p["source"] for p in listed["problems"]]
    assert all(item["shared_with"] == [] for item in listed["items"])


def test_the_list_says_who_has_it_and_what_was_left_behind(server, home, monkeypatch):  # noqa: F811
    from faraday_ops import connectors

    real = connectors.rows
    monkeypatch.setattr(connectors, "rows", lambda **k: [{**connector("a").as_dict(), "enabled": True, "installed": True, "missing_env": []}])
    theirs("claude", home)
    theirs("copilot", home)
    server(SHARE, "POST", {"id": "connector:a", "tools": ["claude", "copilot"]})
    items = {item["id"]: item for item in server("/v1/addons")[1]["items"]}
    assert len(items["connector:a"]["shared_with"]) == 2 and server("/v1/addons")[1]["left_behind"] == []
    monkeypatch.setattr(connectors, "rows", real)
    left = server("/v1/addons")[1]["left_behind"]
    assert [row["id"] for row in left] == ["connector:a"] and len(left[0]["tools"]) == 2


def test_a_list_that_could_not_be_read_calls_nothing_left_behind(server, home, monkeypatch):  # noqa: F811
    from faraday_ops import connectors

    theirs("claude", home)
    server(SHARE, "POST", {"id": "connector:a", "tools": ["claude"]})
    monkeypatch.setattr(connectors, "rows", lambda **_k: (_ for _ in ()).throw(OSError("unreadable")))
    listed = server("/v1/addons")[1]
    assert listed["left_behind"] == [] and "connectors" in [p["source"] for p in listed["problems"]]


def test_an_owner_file_that_cannot_be_read_calls_nothing_left_behind(server, home, monkeypatch):  # noqa: F811
    from faraday_ops import connectors

    theirs("claude", home)
    server(SHARE, "POST", {"id": "connector:a", "tools": ["claude"]})
    monkeypatch.setattr(connectors, "owner_file_error", lambda: "bad yaml")
    assert server("/v1/addons")[1]["left_behind"] == []
