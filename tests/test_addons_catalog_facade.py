"""Tests for the unified addons.catalog() and addons.counts() facade."""
from __future__ import annotations

from faraday_ops import addons


def _connector(cid: str, **more):
    return {
        "id": cid,
        "name": cid.title(),
        "kind": "mcp",
        "summary": "summary",
        "detail": "",
        "needs": [],
        "owner": False,
        "mcp": {"command": "npx", "args": ["-y", f"{cid}@1.0.0"]},
        "publisher": "Publisher",
        "license": "MIT",
        "source": "https://example.invalid/repo",
        "version": "1.0.0",
        "group": "code",
        "can": ["Read"],
        "leaves_computer": [],
        "checked_at": "",
        "enabled": False,
        "missing_env": [],
        "installed": True,
        **more,
    }


def test_counts_summarizes_by_kind_and_state():
    summary = addons.counts(
        [
            {"id": "connector:a", "kind": "connector", "state": "on"},
            {"id": "connector:b", "kind": "connector", "state": "needs_you"},
            {"id": "skill:s", "kind": "skill", "state": "on"},
            {"id": "plugin:p", "kind": "plugin", "state": "off"},
        ]
    )
    assert summary == {
        "total": 4,
        "by_kind": {"connector": 2, "skill": 1, "plugin": 1},
        "by_state": {"on": 2, "needs_you": 1, "off": 1},
    }


def test_catalog_unifies_sources_and_attaches_counts():
    payload = addons.catalog(
        connectors_fn=lambda: {"rows": [_connector("gh", enabled=True), _connector("fs")], "gone": []},
        skills_fn=lambda: [{"name": "lint", "description": "Checks code", "enabled": True, "changed": False}],
        found_skills_fn=lambda: 12,
        plugins_fn=lambda: [{"id": "plug", "name": "Plug", "description": "Ext", "enabled": False}],
        accounts_fn=lambda: ([{"label": "Work", "provider": "google", "reads": ["mail"]}], []),
        shared_fn=lambda: {"connector:gh": ["Claude"]},
    )
    assert payload["ok"] is True
    assert payload["found_skills"] == 12
    assert payload["counts"] == {
        "total": 5,
        "by_kind": {"connector": 2, "skill": 1, "plugin": 1, "account": 1},
        "by_state": {"on": 3, "off": 2},
    }
    by_id = {row["id"]: row for row in payload["items"]}
    assert by_id["connector:gh"]["shared_with"] == ["Claude"]
    assert "tool_addons" not in payload


def test_catalog_isolates_broken_sources_and_handles_include_tools():
    def broken_plugins():
        raise RuntimeError("db down")

    def broken_tools():
        raise OSError("cli failed")

    payload = addons.catalog(
        include_shared=False,
        include_tools=True,
        connectors_fn=lambda: {"rows": [_connector("gh", enabled=True)], "gone": []},
        skills_fn=list,
        found_skills_fn=lambda: 0,
        plugins_fn=broken_plugins,
        accounts_fn=lambda: ([], []),
        tools_fn=broken_tools,
    )
    assert payload["ok"] is True
    assert payload["counts"]["total"] == 1
    assert payload["tool_addons"] == []
    assert [p["source"] for p in payload["problems"]] == ["plugins", "tool_addons"]
