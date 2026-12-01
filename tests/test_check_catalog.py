"""The catalog checker says what is wrong, and starts nothing it was not told to."""
from __future__ import annotations

import re

import pytest
import yaml

from faraday_ops import connectors
from tests.test_connector_catalog import GOOD, catalog, home  # noqa: F401
from tools import check_catalog as tool

META = {"version": "1.0.0", "license": "MIT", "repository": {"url": "git+https://github.com/some/pkg.git"}}


def entry(path):
    return connectors.load(path)[0]


def stub(**change):
    return lambda _url: {**META, **change}


def test_a_good_entry_has_nothing_wrong(catalog):  # noqa: F811
    assert tool.check(entry(catalog()), fetch=stub()) == []


@pytest.mark.parametrize(
    "repository", ["git+ssh://git" + "@github.com/some/pkg.git", "https://github.com/Some/Pkg", {"url": "github:some/pkg"}]
)
def test_the_same_repository_written_another_way_is_the_same(catalog, repository):  # noqa: F811
    assert tool.check(entry(catalog()), fetch=stub(repository=repository)) == []


@pytest.mark.parametrize(
    ("change", "word"),
    [
        ({"deprecated": "No longer maintained"}, "deprecated"), ({"license": "FSL-1.1-ALv2"}, "license"),
        ({"repository": {"url": "https://github.com/else/where"}}, "source"), ({"repository": None}, "source"),
        ({"version": "9.9.9"}, "version"),
    ],
)
def test_what_is_wrong_is_named(catalog, change, word):  # noqa: F811
    said = tool.check(entry(catalog()), fetch=stub(**change))
    assert len(said) == 1 and word in said[0]


def test_a_license_kept_in_a_file_is_the_catalogs_word(catalog):  # noqa: F811
    assert tool.check(entry(catalog()), fetch=stub(license="SEE LICENSE IN LICENSE")) == []


def test_missing(catalog):  # noqa: F811
    assert tool.check(entry(catalog()), fetch=lambda _u: None) == ["does not exist on npm"]


def test_unreachable_is_not_missing(catalog):  # noqa: F811
    def down(_url):
        raise OSError("no network")

    assert tool.check(entry(catalog()), fetch=down) == ["could not be reached"]


def test_the_exact_version_is_asked_for(catalog):  # noqa: F811
    asked = []
    scoped = catalog({"mcp": {"command": "npx", "args": ["-y", "@some/pkg@1.0.0", "mcp"]}})
    tool.check(entry(scoped), fetch=lambda url: asked.append(url) or META)
    assert asked == ["https://registry.npmjs.org/@some%2fpkg/1.0.0"]


class Manager:
    def __init__(self, answers):
        self.answers, self.started = answers, []

    def __call__(self, row):
        self.started.append(row.id)
        answer = self.answers[row.id]
        if isinstance(answer, Exception):
            raise answer
        return answer


def two(catalog):  # noqa: F811
    other = {**GOOD, "id": "two", "mcp": {"command": "npx", "args": ["-y", "two@1.0.0"]}}
    return catalog(None, other)


def dates(path):
    return {row["id"]: row["checked_at"] for row in yaml.safe_load(path.read_text())["connectors"]}


def run(path, *argv, answers=None, fetch=None):
    starter = Manager(answers or {"pkg": ["look"], "two": ["see"]})
    code = tool.main([*argv, "--catalog", str(path)], fetch=fetch or stub(), start=starter, today="2026-12-01")
    return code, starter.started


def test_nothing_starts_unless_named(catalog):  # noqa: F811
    assert run(two(catalog)) == (0, [])
    assert run(two(catalog), "--start", "two") == (0, ["two"])


def test_only_what_started_and_had_no_problem_is_dated(catalog):  # noqa: F811
    path = two(catalog)
    before = path.read_text()
    assert run(path, "--start", "pkg")[0] == 0 and path.read_text() == before
    assert run(path, "--start", "pkg", "--write") == (0, ["pkg"])
    assert dates(path) == {"pkg": "2026-12-01", "two": ""}


@pytest.mark.parametrize("answer", [RuntimeError("no"), []])
def test_what_did_not_start_or_offers_nothing_is_not_dated(catalog, answer):  # noqa: F811
    path = two(catalog)
    assert run(path, "--start", "pkg", "--write", answers={"pkg": answer})[0] == 1
    assert dates(path) == {"pkg": "", "two": ""}


def test_an_entry_with_a_problem_is_not_started(catalog):  # noqa: F811
    path = two(catalog)
    assert run(path, "--start", "pkg", "--write", fetch=stub(deprecated="x")) == (1, [])
    assert dates(path) == {"pkg": "", "two": ""}


def test_an_old_date_is_taken_back_when_it_no_longer_starts(catalog):  # noqa: F811
    path = catalog({"checked_at": "2026-01-01", "checked_version": "1.0.0"})
    assert run(path, "--start", "pkg", "--write", answers={"pkg": RuntimeError("no")})[0] == 1
    assert dates(path) == {"pkg": ""}


def test_comments_in_the_file_survive(catalog):  # noqa: F811
    path = two(catalog)
    path.write_text("# keep me\n" + path.read_text())
    run(path, "--start", "pkg", "--write")
    assert path.read_text().startswith("# keep me\n")


def test_an_unknown_id_is_said(catalog):  # noqa: F811
    assert run(two(catalog), "--start", "nope") == (1, [])


def test_the_right_entry_is_dated_in_the_shipped_layout(tmp_path, home):  # noqa: F811
    path = tmp_path / "catalog.yaml"
    shipped = re.sub(r"(checked_(?:at|version):).*", r'\1 ""', connectors.CATALOG.read_text(encoding="utf-8"))
    path.write_text(shipped, encoding="utf-8")
    before = dates(path)
    answers = {"context7": ["look"]}
    fetched = {row.id: row for row in connectors.load(path) if row.kind == "mcp"}

    def same(url):
        row = next(r for r in fetched.values() if any(url.split("/")[-2].replace("%2f", "/") + "@" in a for a in r.mcp["args"]))
        return {"version": row.version, "license": row.license, "repository": row.source}

    assert run(path, "--start", "context7", "--write", answers=answers, fetch=same) == (0, ["context7"])
    after = dates(path)
    assert {key for key in after if after[key] != before[key]} == {"context7"} and after["context7"] == "2026-12-01"
    assert len(path.read_text().splitlines()) == len(connectors.CATALOG.read_text().splitlines())


def test_an_entry_without_its_date_line_is_said_and_nothing_is_written(catalog):  # noqa: F811
    path = catalog()
    path.write_text("".join(line for line in path.read_text().splitlines(True) if "checked_at" not in line))
    before = path.read_text()
    assert run(path, "--start", "pkg", "--write")[0] == 1 and path.read_text() == before


def test_the_owners_own_entries_are_not_checked_or_started(catalog):  # noqa: F811
    connectors.add("My notes", command="python3", args=["notes.py"], needs=[], summary="mine")
    assert run(catalog(), "--start", "my-notes") == (1, [])


def test_starting_for_a_check_touches_nothing_of_the_owners(catalog, home, monkeypatch):  # noqa: F811
    seen = {}
    monkeypatch.setenv("SOME_TOKEN", "marker")
    monkeypatch.setattr(tool.connectors, "install", lambda cid: seen.update(env=dict(tool.os.environ), id=cid) or {"ok": True})
    monkeypatch.setattr(tool.connectors, "enable", lambda cid, _manager: {"tools": ["a.look()"]})
    assert tool.real_start(entry(catalog())) == ["a.look()"]
    assert seen["env"]["FARADAY_HOME"] != str(home) and seen["env"]["HOME"] in seen["env"]["FARADAY_HOME"]
    assert "SOME_TOKEN" not in seen["env"] and set(seen["env"]) <= {"PATH", "HOME", "FARADAY_HOME", "LANG"}
    assert tool.os.environ["SOME_TOKEN"] == "marker" and tool.os.environ["FARADAY_HOME"] == str(home)
    assert not (home / "connectors-enabled.json").exists()


def test_the_owners_settings_come_back_even_when_it_fails(catalog, home, monkeypatch):  # noqa: F811
    def broken(_cid):
        raise RuntimeError("no")

    monkeypatch.setattr(tool.connectors, "install", broken)
    with pytest.raises(RuntimeError):
        tool.real_start(entry(catalog()))
    assert tool.os.environ["FARADAY_HOME"] == str(home)


def test_every_entry_gets_a_line(catalog, capsys):  # noqa: F811
    run(two(catalog), "--start", "two")
    said = capsys.readouterr().out.splitlines()
    assert any(line.startswith("pkg: ok") for line in said) and any(line.startswith("two: ok, started") for line in said)


def test_a_huge_answer_is_not_read(monkeypatch):
    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def read(self, limit):
            assert limit <= 2_000_001
            return b"x" * limit

    monkeypatch.setattr(tool.urllib.request, "urlopen", lambda *_a, **_k: Reply())
    with pytest.raises(OSError):
        tool.real_fetch("https://registry.npmjs.org/x/1.0.0")


def versions(path):
    return {row["id"]: row["checked_version"] for row in yaml.safe_load(path.read_text())["connectors"]}


def test_the_version_that_started_is_written_with_the_date(catalog):  # noqa: F811
    path = two(catalog)
    run(path, "--start", "pkg", "--write")
    assert versions(path) == {"pkg": "1.0.0", "two": ""} and connectors.problems(path) == []


def test_one_the_registry_has_withdrawn_loses_its_date(catalog):  # noqa: F811
    path = catalog({"checked_at": "2026-01-01", "checked_version": "1.0.0"})
    assert run(path, "--start", "pkg", "--write", fetch=stub(deprecated="x")) == (1, [])
    assert (dates(path), versions(path)) == ({"pkg": ""}, {"pkg": ""})
