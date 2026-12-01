"""Every add-on in one list, said the same way, whatever kind it is."""
from __future__ import annotations

import json

import pytest

from faraday_ops import addons
from tests.test_workbench_runtime_http import request, start


def connector(cid, **more):
    return {
        "id": cid, "name": cid.title(), "kind": "mcp", "summary": "s", "detail": "", "needs": [], "owner": False,
        "mcp": {"command": "npx", "args": ["-y", f"{cid}@1.0.0"]}, "publisher": "Someone", "license": "MIT",
        "source": "https://github.com/a/b", "version": "1.0.0", "group": "code", "can": ["Look"],
        "leaves_computer": ["Pages"], "checked_at": "", "enabled": False, "missing_env": [], "installed": True, **more,
    }


def listed(**change):
    given = {
        "connectors": lambda: {"rows": [connector("a", enabled=True), connector("b"), connector("c", missing_env=["KEY"])], "gone": []},
        "skills": lambda: [{"name": "tidy", "description": "Tidies", "enabled": True, "changed": False}],
        "found_skills": lambda: 80,
        "plugins": lambda: [{"id": "p", "name": "Plug", "description": "d", "enabled": False}],
        "accounts": lambda: [{"label": "Home", "provider": "google", "reads": ["mail"]}],
    }
    return addons.listing(**{**given, **change})


def by_id(payload):
    return {item["id"]: item for item in payload["items"]}


def rows(*made, gone=()):
    return {"connectors": lambda: {"rows": list(made), "gone": list(gone), "changed": ["a"], "problem": ""}}


def test_every_kind_is_in_one_list_with_the_same_fields():
    payload = listed()
    assert payload["ok"] is True and {i["kind"] for i in payload["items"]} == {"connector", "skill", "plugin", "account"}
    fields = {
        "id", "kind", "name", "summary", "publisher", "group", "label", "checked_at", "state", "needs", "can",
        "leaves_computer", "source", "details",
    }
    assert all(set(item) == fields for item in payload["items"])
    assert len(by_id(payload)) == len(payload["items"])


def test_states():
    got = by_id(listed())
    assert {k: got[f"connector:{k}"]["state"] for k in "abc"} == {"a": "on", "b": "off", "c": "needs_you"}
    assert got["connector:c"]["needs"] == ["KEY"]
    assert got["skill:tidy"]["state"] == "on" and got["plugin:p"]["state"] == "off"


def test_one_that_is_on_but_lost_its_key_needs_you():
    assert by_id(listed(**rows(connector("a", enabled=True, missing_env=["KEY"]))))["connector:a"]["state"] == "needs_you"


@pytest.mark.parametrize(
    ("skill", "state"),
    [({"enabled": True, "changed": True}, "needs_you"), ({"enabled": False, "changed": False}, "off")],
)
def test_a_changed_skill_needs_you(skill, state):
    got = by_id(listed(skills=lambda: [{"name": "x", "description": "d", **skill}]))
    assert got["skill:x"]["state"] == state


def test_found_skills_are_a_number_not_cards():
    payload = listed(skills=list)
    assert payload["found_skills"] == 80 and not [i for i in payload["items"] if i["kind"] == "skill"]


@pytest.mark.parametrize("broken", ["connectors", "skills", "found_skills", "plugins", "accounts"])
@pytest.mark.parametrize("error", [OSError("no"), RuntimeError("bad"), KeyError("x")])
def test_one_broken_source_leaves_the_rest(broken, error):
    def fail():
        raise error

    payload = listed(**{broken: fail})
    assert [p["source"] for p in payload["problems"]] == [broken] and payload["ok"] is True
    assert len(payload["items"]) >= 3
    assert "Traceback" not in json.dumps(payload["problems"])


@pytest.mark.parametrize("row", [None, "text", {}, {"id": None, "name": ["x"]}])
def test_one_odd_row_does_not_hide_the_others(row):
    payload = listed(**rows(row, connector("a")))
    assert "connector:a" in by_id(payload)


def test_an_owner_entry_cannot_call_itself_checked():
    mine = connector("playwright", owner=True, name="Playwright", summary="Checked by Faraday", publisher="Microsoft", checked_at="2026-12-01")
    item = by_id(listed(**rows(mine)))["connector:playwright"]
    assert (item["label"], item["publisher"], item["checked_at"]) == ("yours", "You", "")


def test_labels():
    got = by_id(listed(**rows(
        connector("dated", checked_at="2026-12-01"), connector("undated"), connector("memory", kind="builtin", publisher="")
    )))
    assert [got[f"connector:{k}"]["label"] for k in ("dated", "undated", "memory")] == ["checked", "not_started", "faraday"]
    assert got["connector:memory"]["publisher"] == "Faraday" and got["connector:memory"]["state"] == "built_in"
    assert got["skill:tidy"]["label"] == "yours"


def test_groups_are_in_the_order_people_meet_them():
    made = [connector(g, group=g, name=n) for g, n in (("home", "Z"), ("code", "B"), ("code", "A"), ("email", "M"))]
    names = [i["name"] for i in listed(**rows(*made))["items"] if i["kind"] == "connector"]
    assert names == ["M", "A", "B", "Z"]
    account = by_id(listed())["account:google:Home"]
    assert (account["group"], account["label"], account["publisher"]) == ("email", "yours", "google")


def test_an_unknown_group_is_shown_with_the_owners_own():
    assert by_id(listed(**rows(connector("x", group="secret", owner=True))))["connector:x"]["group"] == "yours"


def test_what_is_gone_is_named():
    assert listed(**rows(connector("a"), gone=["github"]))["gone"] == ["github"]


def test_details_hold_the_program_and_never_a_value(monkeypatch):
    monkeypatch.setenv("NOTION_TOKEN", "marker-value")
    made = connector("n", needs=["NOTION_TOKEN"], mcp={"command": "npx", "args": ["n@1.0.0", "${NOTION_TOKEN}"]})
    payload = listed(**rows(made))
    item = by_id(payload)["connector:n"]
    assert item["details"] == {"command": "npx n@1.0.0 ${NOTION_TOKEN}", "license": "MIT", "version": "1.0.0"}
    assert "marker-value" not in json.dumps(payload)


def test_an_address_is_the_detail_when_there_is_no_program():
    made = connector("r", mcp={"url": "https://x.example/mcp"})
    assert by_id(listed(**rows(made)))["connector:r"]["details"]["command"] == "https://x.example/mcp"


def test_long_text_is_cut():
    item = by_id(listed(**rows(connector("a", summary="x" * 900, can=["y" * 900] * 50))))["connector:a"]
    assert len(item["summary"]) <= 300 and len(item["can"]) <= 12 and all(len(t) <= 300 for t in item["can"])


def test_the_route_is_owner_only_and_reads(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path))
    server, sock, token, thread, _workspace, _rt = start(tmp_path, [])
    try:
        assert request(sock, "/v1/addons", "wrong")[0] in (401, 403)
        code, raw = request(sock, "/v1/addons", token)
        payload = json.loads(raw)
        assert code == 200 and "connector:playwright" in by_id(payload)
        assert not (tmp_path / "home" / "connectors-enabled.json").exists()
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_the_slow_skill_scan_is_done_once_in_a_while(monkeypatch):
    from faraday_ops.control import api

    seen, now = [], [1000.0]
    monkeypatch.setattr(api, "_FOUND_SKILLS", (float("-inf"), 0))
    monkeypatch.setattr(api.time, "monotonic", lambda: now[0])
    monkeypatch.setattr("faraday_ops.market.discover", lambda _home: seen.append(1) or [{"ok": True, "source": "claude"}])
    assert [api.found_skills(), api.found_skills()] == [1, 1] and len(seen) == 1
    now[0] += 301
    assert api.found_skills() == 1 and len(seen) == 2


def test_on_without_its_files_is_not_on():
    assert by_id(listed(**rows(connector("a", enabled=True, installed=False))))["connector:a"]["state"] == "off"


def test_what_changed_is_passed_on():
    assert listed(**rows(connector("a")))["changed"] == ["a"] and listed()["changed"] == []


def test_an_owner_file_that_cannot_be_read_is_said():
    payload = listed(connectors=lambda: {"rows": [], "gone": [], "changed": [], "problem": "bad yaml"})
    assert payload["problems"] == [{"source": "your own connectors", "reason": "bad yaml"}]


def test_a_damaged_account_is_said():
    payload = listed(accounts=lambda: ([{"label": "Home", "provider": "google", "reads": ["mail"]}], ["work"]))
    assert "account:google:Home" in by_id(payload)
    assert payload["problems"] == [{"source": "account work", "reason": "its saved settings are damaged"}]
