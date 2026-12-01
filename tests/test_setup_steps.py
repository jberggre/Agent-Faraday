"""Guided setup steps, catalog validation, and plain failure messages."""
from __future__ import annotations

import json

import pytest
import yaml

from faraday_ops import connectors, setup_steps

GOOD = {
    "id": "pkg",
    "name": "Pkg",
    "kind": "mcp",
    "summary": "Does a thing.",
    "publisher": "Someone",
    "source": "https://github.com/some/pkg",
    "license": "MIT",
    "version": "1.0.0",
    "group": "code",
    "can": ["Read pages you name"],
    "leaves_computer": ["The pages you name"],
    "checked_at": "",
    "checked_version": "",
    "needs": ["API_KEY"],
    "setup": {
        "API_KEY": {
            "kind": "key",
            "title": "Your API key",
            "text": "Create a key in your account settings and paste it here.",
            "link": "https://example.com/keys",
        }
    },
    "mcp": {"command": "npx", "args": ["-y", "pkg@1.0.0"]},
}


def _write_catalog(tmp_path, change=None):
    target = tmp_path / "catalog.yaml"
    entry = {**GOOD, **(change or {})}
    target.write_text(yaml.safe_dump({"connectors": [entry]}), encoding="utf-8")
    return target


def test_shipped_catalog_setup_is_loaded_and_valid():
    assert connectors.problems() == []
    notion = connectors.get("notion")
    filesystem = connectors.get("filesystem")
    assert notion is not None and filesystem is not None
    assert notion.setup["NOTION_TOKEN"]["kind"] == "key"
    assert notion.setup["NOTION_TOKEN"]["link"] == "https://www.notion.so/profile/integrations"
    assert filesystem.setup["CONNECTOR_ROOT"]["kind"] == "folder"
    assert notion.as_dict()["setup"] == notion.setup
    assert filesystem.as_dict()["setup"] == filesystem.setup


def test_connector_setup_default_is_not_shared():
    first = connectors.Connector(id="one", name="One", kind="mcp")
    second = connectors.Connector(id="two", name="Two", kind="mcp")
    first.setup["A"] = {"kind": "key", "title": "A", "text": "B"}
    assert second.setup == {}


def test_read_shipped_only_keeps_string_dicts():
    parsed = connectors._read_setup(
        {
            "GOOD": {"kind": "key", "title": "Key", "text": "Paste it"},
            "BAD_VALUE": {"kind": "key", "title": 123, "text": "Paste it"},
            "NOT_A_DICT": "nope",
        }
    )
    assert list(parsed) == ["GOOD"]


@pytest.mark.parametrize(
    "change",
    [
        {"setup": None},
        {"setup": "bad"},
        {"setup": {}},
        {"needs": [], "setup": {"EXTRA": {"kind": "key", "title": "X", "text": "Y"}}},
        {
            "setup": {
                **GOOD["setup"],
                "EXTRA": {"kind": "key", "title": "X", "text": "Y"},
            }
        },
        {"setup": {"API_KEY": {"kind": "secret", "title": "X", "text": "Y"}}},
        {"setup": {"API_KEY": {"kind": "key", "title": "", "text": "Y"}}},
        {"setup": {"API_KEY": {"kind": "key", "title": "X" * 81, "text": "Y"}}},
        {"setup": {"API_KEY": {"kind": "key", "title": "Bad\nTitle", "text": "Y"}}},
        {"setup": {"API_KEY": {"kind": "key", "title": "X", "text": ""}}},
        {"setup": {"API_KEY": {"kind": "key", "title": "X", "text": "Y" * 301}}},
        {"setup": {"API_KEY": {"kind": "key", "title": "X", "text": "Bad\x07Text"}}},
        {
            "setup": {
                "API_KEY": {
                    "kind": "key",
                    "title": "X",
                    "text": "Y",
                    "link": "http://example.com/keys",
                }
            }
        },
        {"setup": {"API_KEY": {"kind": "key", "title": 7, "text": "Y"}}},
    ],
)
def test_entry_problems_rejects_bad_setup(tmp_path, change):
    path = _write_catalog(tmp_path, change)
    said = connectors.problems(path)
    assert any("pkg" in line and "setup" in line for line in said), said
    assert connectors.load(path) == []


@pytest.mark.parametrize("kind", ["key", "folder", "value"])
@pytest.mark.parametrize("link", ["", "https://example.com/setup"])
def test_entry_problems_accepts_valid_setup(tmp_path, kind, link):
    path = _write_catalog(
        tmp_path,
        {
            "setup": {
                "API_KEY": {
                    "kind": kind,
                    "title": "Short title",
                    "text": "Plain description.",
                    "link": link,
                }
            }
        },
    )
    assert connectors.problems(path) == []
    assert len(connectors.load(path)) == 1


def test_steps_order_fields_and_secret_redaction(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "fhome"))
    notion = connectors.get("notion")
    assert notion is not None
    secret = "-".join(("notion", "marker", "98765"))
    monkeypatch.setenv("NOTION_TOKEN", secret)

    got = setup_steps.steps(notion, environ={})
    assert [row["kind"] for row in got] == ["about", "key", "test"]
    assert all(set(row) == {"kind", "env", "title", "text", "link", "done"} for row in got)
    assert got[0] == {
        "kind": "about",
        "env": "",
        "title": "What it does",
        "text": notion.summary,
        "link": "",
        "done": True,
    }
    assert got[1] == {
        "kind": "key",
        "env": "NOTION_TOKEN",
        "title": "Your Notion key",
        "text": (
            "In Notion, make an internal integration, copy its secret, "
            "and share the pages you want with it."
        ),
        "link": "https://www.notion.so/profile/integrations",
        "done": False,
    }
    assert got[2] == {
        "kind": "test",
        "env": "",
        "title": "Try it",
        "text": "Faraday starts it once and asks what it offers. It is on only if it answers.",
        "link": "",
        "done": False,
    }

    with_blank = setup_steps.steps(notion, environ={"NOTION_TOKEN": "   "})
    assert with_blank[1]["done"] is False

    from_os_env = setup_steps.steps(notion)
    assert from_os_env[1]["done"] is True
    assert secret not in json.dumps(from_os_env)


def test_steps_test_done_reflects_enabled(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "fhome"))
    filesystem = connectors.get("filesystem")
    assert filesystem is not None
    assert setup_steps.steps(filesystem, environ={})[-1]["done"] is False

    state_file = connectors.state_path()
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        json.dumps({"filesystem": {"pin": connectors._pin(filesystem), "tools": []}}),
        encoding="utf-8",
    )
    assert setup_steps.steps(filesystem, environ={})[-1]["done"] is True


def test_steps_fallback_preserves_order_and_infers_folder_or_key():
    custom = connectors.Connector(
        id="custom",
        name="Custom",
        kind="mcp",
        summary="Runs custom work.",
        source="https://github.com/acme/custom",
        needs=("FIRST_ROOT", "SECOND_DIR", "THIRD_FOLDER", "FOURTH_PATH", "API_TOKEN"),
    )
    got = setup_steps.steps(custom, environ={"SECOND_DIR": "/tmp/d", "API_TOKEN": "secret-val"})
    assert [row["env"] for row in got] == [
        "",
        "FIRST_ROOT",
        "SECOND_DIR",
        "THIRD_FOLDER",
        "FOURTH_PATH",
        "API_TOKEN",
        "",
    ]
    assert [row["kind"] for row in got[1:-1]] == ["folder", "folder", "folder", "folder", "key"]
    assert got[1]["title"] == "A folder called FIRST_ROOT"
    assert got[5]["title"] == "A value called API_TOKEN"
    assert got[1]["text"] == "This add-on asks for it. Its publisher says where to get it."
    assert got[1]["link"] == "https://github.com/acme/custom"
    assert got[2]["done"] is True
    assert "secret-val" not in json.dumps(got)
    assert "/tmp/d" not in json.dumps(got)

    owner = connectors.Connector(
        id="mine",
        name="Mine",
        kind="mcp",
        summary="Mine",
        source="http://not-https.example",
        needs=("MY_KEY",),
        owner=True,
    )
    assert setup_steps.steps(owner, environ={})[1]["link"] == ""


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("spawn npx ENOENT", "A program it needs (Node.js or uv) is not on this computer."),
        ("sh: npx: command not found", "A program it needs (Node.js or uv) is not on this computer."),
        ("not found: npx", "A program it needs (Node.js or uv) is not on this computer."),
        ("HTTP 401", "The key was not accepted. Check that you copied all of it."),
        ("403 Forbidden", "The key was not accepted. Check that you copied all of it."),
        ("Unauthorized", "The key was not accepted. Check that you copied all of it."),
        ("request forbidden", "The key was not accepted. Check that you copied all of it."),
        ("Invalid Token provided", "The key was not accepted. Check that you copied all of it."),
        ("authentication error", "The key was not accepted. Check that you copied all of it."),
        ("npm error 404 Not Found", "That version could not be found where it is published."),
        ("npm ERR! code E404", "That version could not be found where it is published."),
        ("package is not in this registry", "That version could not be found where it is published."),
        ("getaddrinfo ENOTFOUND api.example.com", "The internet or the service could not be reached."),
        ("EAI_AGAIN lookup failed", "The internet or the service could not be reached."),
        ("network is unreachable", "The internet or the service could not be reached."),
        ("Connection refused by host", "The internet or the service could not be reached."),
        ("connect ECONNREFUSED 127.0.0.1:9", "The internet or the service could not be reached."),
        ("TimeoutError", "It did not answer in time. The first start can be slow; try once more."),
        ("request timed out after 240s", "It did not answer in time. The first start can be slow; try once more."),
        ("server did not answer", "It did not answer in time. The first start can be slow; try once more."),
        ("open EACCES", "It was not allowed to open something it needs."),
        ("Permission denied", "It was not allowed to open something it needs."),
        ("folder does not exist", "The folder you chose is not there."),
        ("not a directory", "The folder you chose is not there."),
        ("ENOTDIR", "The folder you chose is not there."),
        ("it still needs NOTION_TOKEN", "Something is still missing above."),
        ("port 14032 failed", "It did not start. The reason is under Details."),
        ("status 404 without package info", "It did not start. The reason is under Details."),
        ("unknown failure", "It did not start. The reason is under Details."),
    ],
)
def test_words_maps_reasons_in_order(reason, expected):
    assert setup_steps.words(reason) == expected


def test_words_prefers_earlier_pattern_when_multiple_match():
    assert (
        setup_steps.words("spawn npx ENOENT, path does not exist")
        == "A program it needs (Node.js or uv) is not on this computer."
    )


@pytest.mark.parametrize(("reason", "word"), [
    ("[Errno 2] No such file or directory: 'npx'", "Node.js"), ("spawn uvx ENOENT", "Node.js"), ("sh: 1: npx: not found", "Node.js"),
    ("Error accessing directory /home/x/gone: Error: ENOENT: no such file or directory, stat '/home/x/gone'", "folder you chose"),
    ("uvx exited with status 1: 401 Unauthorized", "key was not accepted"), ("npm error code E404", "could not be found"),
    ("request took 14013 ms", "under Details"),
])
def test_the_folder_and_the_program_are_not_mistaken_for_each_other(reason, word):
    assert word in setup_steps.words(reason)


# --- found by review ------------------------------------------------------------------------

@pytest.mark.parametrize(("reason", "word"), [
    ("ENOENT: no such file or directory, stat '/home/x/node'", "folder you chose"), ("spawn /usr/local/bin/npx ENOENT", "Node.js"),
    ("No such file or directory: '/opt/node/bin/npx'", "Node.js"), ("ENOENT: no such file or directory, stat '/home/x/npm projects/uv'", "folder"),
])
def test_a_path_that_holds_a_programs_name_is_still_a_path(reason, word):
    assert word in setup_steps.words(reason)


def test_a_key_or_folder_is_not_blamed_where_none_is_asked_for():
    assert "key" not in setup_steps.words("403 Forbidden", key=False)
    assert "folder" not in setup_steps.words("ENOENT: no such file or directory, stat '/x'", folder=False)
