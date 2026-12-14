"""Directories through the server: the owner only, asked only on a press, and nothing taken from the request but a key."""
from __future__ import annotations

import json

import pytest

from faraday_ops import directories, parts, tool_addons
from faraday_ops.workbench import host
from tests.test_directories import getter
from tests.test_everywhere import home, rows  # noqa: F401
from tests.test_workbench_runtime_http import request, start

D = "/v1/addons/directories"
KEY = "https://github.com/acme/one#"


@pytest.fixture
def server(tmp_path, home, rows, monkeypatch):  # noqa: F811
    monkeypatch.setattr(directories, "fetch", lambda *_a, **_k: pytest.fail("asked the internet"))
    made, sock, token, thread, _ws, _rt = start(tmp_path, [])
    yield lambda route, method="GET", body=None, who=token: (lambda r: (r[0], json.loads(r[1] or "{}")))(request(sock, route, who, method, body))
    made.shutdown()
    thread.join(timeout=2)
    made.server_close()


def test_the_owner_only(server):
    assert server(D, who="wrong")[0] in (401, 403)
    for route in (f"{D}/refresh", f"{D}/fetch", f"{D}/install", "/v1/addons/tools"):
        assert server(route, "POST", {}, who="wrong")[0] in (401, 403), route


def test_looking_asks_nobody_and_says_who_would_be_asked(server):
    code, said = server(f"{D}?q=anything")
    assert code == 200 and said["results"] == [] and said["hosts"] == list(directories.HOSTS)


def test_search_after_a_refresh(server, monkeypatch):
    monkeypatch.setattr(directories, "refresh", lambda real=directories.refresh: real(getter()))
    assert server(f"{D}/refresh", "POST", {})[1]["directories"][0]["count"] == 4
    assert [r["key"] for r in server(f"{D}?q=acme%20one")[1]["results"]] == [KEY]
    code, browsed = server(f"{D}?browse=1&source=claude")
    assert code == 200
    assert browsed["results"] and all("claude" in r["in"] for r in browsed["results"])


def filled():
    directories.refresh(getter())
    return directories.read()[KEY]


def test_only_a_known_key_at_the_shown_commit_is_fetched(server, monkeypatch):
    entry = filled()
    seen = []
    monkeypatch.setattr(parts, "fetch", lambda e, **_k: seen.append(e) or "folder")
    monkeypatch.setattr(parts, "parts", lambda _f: {"connections": [], "skills": [], "license": "MIT"})
    for body in ({}, {"key": "https://evil.example/a/b#"}, {"key": 3}, {"key": KEY}, {"key": KEY, "commit": "c" * 40}, []):
        code, said = server(f"{D}/fetch", "POST", body)
        assert code in (400, 409) and said["ok"] is False
    assert seen == []
    code, said = server(f"{D}/fetch", "POST", {"key": KEY, "commit": entry["commit"], "repository": "https://evil.example/a/b", "path": "x"})
    assert code == 200 and said["license"] == "MIT" and seen[0]["repository"] == "https://github.com/acme/one"


def test_install_passes_only_the_choice(server, monkeypatch):
    entry = filled()
    seen = []
    monkeypatch.setattr(parts, "install", lambda e, c: seen.append((e["key"], c)) or {"ok": True, "results": []})
    body = {"key": KEY, "commit": entry["commit"], "connections": ["a"], "skills": ["b"], "repository": "x"}
    assert server(f"{D}/install", "POST", body)[0] == 200
    assert seen == [(KEY, {"connections": ["a"], "skills": ["b"]})]


def test_a_refusal_says_why(server, monkeypatch):
    entry = filled()

    def refuse(*_a, **_k):
        raise parts.PartsError("its license is not one of the open ones")

    monkeypatch.setattr(parts, "install", refuse)
    code, said = server(f"{D}/install", "POST", {"key": KEY, "commit": entry["commit"]})
    assert code == 409 and "license" in said["error"]["message"]


def test_the_tools_are_asked_on_a_press(server, monkeypatch):
    monkeypatch.setattr(tool_addons, "installed", lambda: [{"tool": "gemini"}])
    assert server("/v1/addons/tools", "POST", {})[1]["tools"] == [{"tool": "gemini"}]
    assert server("/v1/addons/tools")[0] in (404, 405)


def test_the_apps_host_waits_as_long_as_these_can_take():
    assert host.upstream_timeout(f"{D}/refresh") > 5 * directories.TIMEOUT_S
    assert host.upstream_timeout(f"{D}/fetch") > parts.FETCH_S + parts.READ_S
    assert host.upstream_timeout("/v1/addons/tools") > tool_addons.TIMEOUT_S
    for route in ("/v1/workbench/runs", "/v1/workbench/runs/run-1/copy", "/v1/workbench/runs/run-1/copy/bring", "/v1/workbench/runs/run-1/copy/drop"):
        assert host.upstream_timeout(route) > 120, route
    assert host.upstream_timeout("/v1/workbench/runs/run-1/copy/review") == 900.0
    for route in (D, "/v1/addons", "/v1/workbench/runs/run-1", "/v1/workbench/runs/run-1/rollback"):
        assert host.upstream_timeout(route) == 30.0, route
