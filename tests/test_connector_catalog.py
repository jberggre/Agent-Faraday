"""What Faraday ships is pinned, says who made it, and only what is true of it."""
from __future__ import annotations

import json

import pytest
import yaml

from faraday_ops import connectors

GOOD = {
    "id": "pkg", "name": "Pkg", "kind": "mcp", "summary": "Does a thing.", "publisher": "Someone",
    "source": "https://github.com/some/pkg", "license": "MIT", "version": "1.0.0", "group": "code",
    "can": ["Read pages you name"], "leaves_computer": ["The pages you name"], "checked_at": "", "checked_version": "",
    "mcp": {"command": "npx", "args": ["-y", "pkg@1.0.0"]},
}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


@pytest.fixture
def catalog(tmp_path, home):
    def write(change=None, *more):
        target = tmp_path / "catalog.yaml"
        target.write_text(yaml.safe_dump({"connectors": [{**GOOD, **(change or {})}, *more]}), encoding="utf-8")
        return target

    return write


def offered(path):
    return [row.id for row in connectors.load(path)]


def test_the_shipped_catalog_has_no_problems():
    assert connectors.problems() == []


def test_the_shipped_catalog_has_the_groups_a_person_looks_for():
    shipped = connectors._read_shipped(connectors.CATALOG)
    assert {"code", "files", "email"} <= {row.group for row in shipped}
    assert {row.group for row in shipped} <= set(connectors.GROUPS)


@pytest.mark.parametrize(
    "dead", ["server-gmail", "server-home-assistant", "server-github", "server-gdrive", "docker-mcp", "@latest"]
)
def test_nothing_dead_or_floating_is_shipped(dead):
    assert dead not in connectors.CATALOG.read_text(encoding="utf-8")


def test_a_good_entry_is_offered_with_its_facts(catalog):
    path = catalog()
    assert connectors.problems(path) == []
    said = connectors.load(path)[0].as_dict()
    for key in ("publisher", "source", "license", "version", "group", "checked_at"):
        assert said[key] == GOOD[key]
    assert said["can"] == GOOD["can"] and said["leaves_computer"] == GOOD["leaves_computer"]


@pytest.mark.parametrize(
    ("change", "word"),
    [
        ({"version": ""}, "version"), ({"version": "latest"}, "version"), ({"version": "^1.0.0"}, "version"),
        ({"license": "FSL-1.1-ALv2"}, "license"), ({"license": ""}, "license"),
        ({"license": "MIT AND FSL-1.1-ALv2"}, "license"), ({"source": "http://x.example"}, "source"),
        ({"publisher": ""}, "publisher"), ({"group": "other"}, "group"), ({"can": []}, "can"),
        ({"can": "everything"}, "can"), ({"leaves_computer": []}, "leaves_computer"),
        ({"checked_at": "yesterday"}, "checked_at"), ({"checked_at": "2026-13-40"}, "checked_at"),
        ({"mcp": {"command": "npx", "args": ["-y", "pkg"]}}, "version"),
        ({"mcp": {"command": "npx", "args": ["-y", "pkg@2.0.0"]}}, "version"),
        ({"mcp": {}}, "mcp"), ({"needs": ["LD_PRELOAD"]}, "needs"),
    ],
)
def test_an_entry_without_its_facts_is_a_problem_and_is_not_offered(catalog, change, word):
    path = catalog(change)
    assert any("pkg" in said and word in said for said in connectors.problems(path))
    assert "pkg" not in offered(path)


@pytest.mark.parametrize("license", ["MIT", "Apache-2.0", "ISC", "BSD-2-Clause", "BSD-3-Clause", "MIT AND Apache-2.0"])
def test_open_licenses_are_fine(catalog, license):
    assert connectors.problems(catalog({"license": license})) == []


def test_one_bad_entry_does_not_hide_the_others(catalog):
    assert offered(catalog({"license": ""}, {**GOOD, "id": "two"})) == ["two"]


def test_two_entries_with_one_id_is_a_problem(catalog):
    assert any("twice" in said for said in connectors.problems(catalog(None, dict(GOOD))))


def test_a_builtin_needs_only_what_a_person_reads(catalog):
    entry = {
        "id": "own", "name": "Own", "kind": "builtin", "summary": "x", "group": "faraday", "can": ["Remember"],
        "leaves_computer": ["nothing"],
    }
    path = catalog(None, entry)
    assert connectors.problems(path) == [] and "own" in offered(path)
    assert connectors.problems(catalog(None, {**entry, "can": []})) != []


def test_an_owners_own_entry_needs_none_of_it(home):
    connectors.add("My notes", command="python3", args=["notes.py"], needs=[], summary="mine")
    mine = connectors.get("my-notes")
    assert mine.owner is True and mine.publisher == "" and mine.group == ""


def test_the_exact_version_is_what_starts(catalog):
    assert connectors.launch(connectors.load(catalog())[0])[0] == ["npx", "-y", "pkg@1.0.0"]


def record_on(connector_id, pin="x"):
    target = connectors.state_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({connector_id: {"pin": pin, "tools": [f"{connector_id}.act()"]}}), encoding="utf-8")


def test_what_was_on_and_is_no_longer_offered_is_off_and_named(home):
    record_on("github")
    assert connectors.gone() == ["github"]
    assert connectors.active() == [] and connectors.prompt_lines() == []


def test_nothing_is_gone_on_a_new_machine(home):
    assert connectors.gone() == []


def test_a_new_pin_is_a_new_decision(home, catalog):
    old = connectors.load(catalog())[0]
    record_on("pkg", connectors._pin(old))
    assert connectors.enabled(old) is True
    new = connectors.load(catalog({"version": "1.0.1", "mcp": {"command": "npx", "args": ["-y", "pkg@1.0.1"]}}))[0]
    assert connectors.enabled(new) is False


def test_a_new_check_date_is_not_a_new_decision(home, catalog):
    record_on("pkg", connectors._pin(connectors.load(catalog())[0]))
    dated = catalog({"checked_at": "2026-12-01", "checked_version": "1.0.0"})
    assert connectors.enabled(connectors.load(dated)[0]) is True


@pytest.mark.parametrize("connector_id", ["netlify", "firebase", "notion", "filesystem", "playwright"])
def test_what_can_change_things_says_so(connector_id):
    said = " ".join(connectors.get(connector_id).can).lower()
    assert any(word in said for word in ("change", "create", "write", "delete", "fill in"))


def test_a_catalog_that_cannot_be_read_is_a_problem(tmp_path):
    broken = tmp_path / "catalog.yaml"
    broken.write_text("connectors: [", encoding="utf-8")
    assert connectors.problems(broken) and connectors.problems(tmp_path / "missing.yaml")


def test_a_broken_owner_file_does_not_call_the_owners_own_add_ons_withdrawn(home):
    record_on("my-notes")
    connectors.owner_catalog_path().write_text("connectors: [", encoding="utf-8")
    assert connectors.gone() == []


@pytest.mark.parametrize("checked_version", ["", "0.9.0"])
def test_a_check_counts_only_for_the_version_that_was_checked(catalog, checked_version):
    path = catalog({"checked_at": "2026-12-01", "checked_version": checked_version})
    assert any("checked" in said for said in connectors.problems(path))


@pytest.mark.parametrize("wider", [{"can": ["Read", "Delete everything"]}, {"leaves_computer": ["All of it"]}])
def test_being_able_to_do_more_is_a_new_decision(home, catalog, wider):
    record_on("pkg", connectors._pin(connectors.load(catalog())[0]))
    assert connectors.enabled(connectors.load(catalog(wider))[0]) is False


def test_an_owners_own_pin_is_what_it_always_was(home):
    connectors.add("My notes", command="python3", args=["notes.py"], needs=[], summary="mine")
    mine = connectors.get("my-notes")
    old = json.dumps([mine.mcp or {}, list(mine.needs)], sort_keys=True)
    assert connectors._pin(mine) == connectors.hashlib.sha256(old.encode()).hexdigest()


def test_what_changed_since_it_was_turned_on_is_named(home):
    record_on("playwright", "an older pin")
    assert connectors.changed() == ["playwright"]
    record_on("playwright", connectors._pin(connectors.get("playwright")))
    assert connectors.changed() == []
