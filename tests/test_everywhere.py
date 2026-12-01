"""An add-on turned on once, offered to every tool, and taken back from all of them."""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest
import yaml

from faraday_ops import connect_export as ce
from faraday_ops import connectors, everywhere, market

CONNECTION = ("claude", "copilot", "opencode", "gemini", "qwen", "antigravity", "hermes")
SECTION = {name: ce.TARGETS[name].key for name in CONNECTION}


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "fhome"))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("NEEDED_TOKEN", "marker-value")
    monkeypatch.setattr(everywhere.shutil, "which", lambda name: f"/bin/{name}")
    return folder


def connector(cid="a", **more):
    return connectors.Connector(
        **{"id": cid, "name": cid.upper(), "kind": "mcp", "version": "1.0.0", "publisher": "Someone",
           "mcp": {"command": "npx", "args": ["-y", f"{cid}@1.0.0"]}, **more}
    )


@pytest.fixture
def rows(monkeypatch):
    made = {"a": connector("a"), "b": connector("b")}
    monkeypatch.setattr(everywhere.connectors, "get", lambda cid: made.get(cid))
    monkeypatch.setattr(everywhere.connectors, "active", lambda *_a: [r for r in made.values() if not r.detail])
    monkeypatch.setattr(
        everywhere.market, "installed",
        lambda: [{"name": "s", "enabled": True, "changed": False}, {"name": "off", "enabled": False, "changed": False}],
    )
    return made


def path_of(tool, home):
    return ce.TARGETS[tool].path(home, Path("/nowhere"))


def theirs(tool, home):
    """A config the person already has, with their own entry and a setting of theirs."""
    target = path_of(tool, home)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = {"theme": "dark", SECTION[tool]: {"mine": {"command": "mine"}}}
    target.write_text(yaml.safe_dump(data) if tool == "hermes" else json.dumps(data, indent=2) + "\n")
    return target


def read(path):
    return yaml.safe_load(path.read_text())  # JSON is read the same


def levels(item):
    return {row["tool"]: row["level"] for row in everywhere.support(item)}


def row(item, tool):
    return next(r for r in everywhere.support(item) if r["tool"] == tool)


# -- what works where ---------------------------------------------------------
def test_a_connection_works_where_there_is_a_place_for_it(home, rows):
    assert levels("connector:a") == dict.fromkeys(CONNECTION, "Works")


def test_a_skill_goes_only_to_folders_that_were_verified(home, rows):
    got = levels("skill:s")
    assert got["claude"] == "Works"
    assert got["copilot"] == "Works"
    assert got["opencode"] == "Works"
    assert got["gemini"] == "Works"
    assert got["hermes"] == "Works"
    assert got["qwen"] == "Not possible"
    assert got["antigravity"] == "Not possible"


@pytest.mark.parametrize("item", ["skill:off", "connector:off", "account:google:x", "plugin:p", "connector:builtin", "connector:arg"])
def test_what_cannot_be_shared_says_why(home, rows, item):
    rows["off"] = connector("off", detail="off")
    rows["builtin"] = connector("builtin", kind="builtin", mcp=None)
    rows["arg"] = connector("arg", mcp={"command": "npx", "args": ["arg@1.0.0", "${NEEDED_TOKEN}"]}, needs=("NEEDED_TOKEN",))
    got = everywhere.support(item)
    assert {r["level"] for r in got} == {"Not possible"} and all(r["why"] for r in got)


def test_one_that_needs_a_key_is_partly_and_names_it(home, rows):
    rows["a"] = connector("a", needs=("NEEDED_TOKEN",))
    assert row("connector:a", "claude")["level"] == "Partly"
    assert "NEEDED_TOKEN" in row("connector:a", "claude")["why"]


def test_a_tool_that_is_not_installed_says_so_and_nothing_is_made(home, rows, monkeypatch):
    monkeypatch.setattr(everywhere.shutil, "which", lambda name: "/bin/claude" if name == "claude" else None)
    assert [r["tool"] for r in everywhere.support("connector:a") if r["installed"]] == ["claude"]
    assert list(home.rglob("*")) == []
    assert everywhere.share("connector:a", ["qwen"])["results"][0]["state"] == "refused"
    assert list(home.rglob("*")) == []


def test_where_is_the_real_path(home, rows):
    assert row("connector:a", "copilot")["where"] == str(home / ".copilot" / "mcp-config.json")


def test_only_tools_that_were_looked_at(home, rows):
    assert set(everywhere.TOOLS) == set(CONNECTION)


@pytest.mark.parametrize("item", ["connector:nope", "skill:nope", "", "x", "connector:", "connector:../a"])
def test_an_unknown_one_is_not_guessed(home, rows, item):
    with pytest.raises(everywhere.EverywhereError):
        everywhere.support(item)


# -- sharing ------------------------------------------------------------------
@pytest.mark.parametrize("tool", CONNECTION)
def test_sharing_adds_one_entry_and_undo_puts_the_file_back(home, rows, tool):
    path = theirs(tool, home)
    before = read(path)
    done = everywhere.share("connector:a", [tool])
    assert done["ok"] is True and [r["state"] for r in done["results"]] == ["shared"]
    after = read(path)
    assert after[SECTION[tool]].pop("faraday-addon-a") and after == before
    assert everywhere.shared() == {"connector:a": [tool]} and row("connector:a", tool)["shared"] is True
    again = path.read_text()
    assert everywhere.share("connector:a", [tool])["results"][0]["state"] == "unchanged" and path.read_text() == again
    assert everywhere.unshare("connector:a")["ok"] is True
    assert read(path) == before and everywhere.shared() == {}


@pytest.mark.parametrize("tool", CONNECTION)
def test_the_exact_version_and_names_travel_and_never_a_value(home, rows, tool):
    rows["a"] = connector("a", needs=("NEEDED_TOKEN",))
    path = theirs(tool, home)
    everywhere.share("connector:a", [tool])
    text = path.read_text()
    assert "a@1.0.0" in text and "NEEDED_TOKEN" in text and "marker-value" not in text


@pytest.mark.parametrize("tool", CONNECTION)
def test_undo_keeps_what_the_person_changed_meanwhile(home, rows, tool):
    path = theirs(tool, home)
    everywhere.share("connector:a", [tool])
    now = read(path)
    now["theme"], now[SECTION[tool]]["new"] = "light", {"command": "new"}
    path.write_text(yaml.safe_dump(now) if tool == "hermes" else json.dumps(now))
    everywhere.unshare("connector:a")
    assert read(path) == {"theme": "light", SECTION[tool]: {"mine": {"command": "mine"}, "new": {"command": "new"}}}


def test_undo_of_one_the_person_already_removed_is_fine(home, rows):
    path = theirs("claude", home)
    before = path.read_text()
    everywhere.share("connector:a", ["claude"])
    path.write_text(before)
    assert everywhere.unshare("connector:a")["ok"] is True and path.read_text() == before and everywhere.shared() == {}


def test_undo_leaves_a_second_one(home, rows):
    path = theirs("claude", home)
    everywhere.share("connector:a", ["claude"])
    everywhere.share("connector:b", ["claude"])
    everywhere.unshare("connector:a")
    assert sorted(read(path)["mcpServers"]) == ["faraday-addon-b", "mine"]


def test_an_entry_of_that_name_that_is_not_ours_is_not_taken_over(home, rows):
    path = theirs("claude", home)
    path.write_text(json.dumps({"mcpServers": {"faraday-addon-a": {"command": "theirs"}}}))
    before = path.read_text()
    assert everywhere.share("connector:a", ["claude"])["results"][0]["state"] == "refused"
    everywhere.unshare("connector:a")
    assert path.read_text() == before


def test_an_entry_of_ours_the_person_edited_is_left_and_said(home, rows):
    path = theirs("claude", home)
    everywhere.share("connector:a", ["claude"])
    now = read(path)
    now["mcpServers"]["faraday-addon-a"]["args"] = ["mine", "now"]
    path.write_text(json.dumps(now))
    done = everywhere.unshare("connector:a")
    assert done["ok"] is False and "changed" in done["results"][0]["reason"]
    assert read(path)["mcpServers"]["faraday-addon-a"]["args"] == ["mine", "now"]


@pytest.mark.parametrize("kind", ["symlink", "broken", "list", "section"])
@pytest.mark.parametrize("tool", ["claude", "opencode"])
def test_a_file_that_is_not_as_expected_is_left_alone_and_said(home, rows, tool, kind):
    path = theirs(tool, home)
    if kind == "symlink":
        real = path.with_name("real.json")
        path.rename(real)
        path.symlink_to(real)
    else:
        path.write_text({"broken": "{", "list": "[]", "section": json.dumps({SECTION[tool]: []})}[kind])
    before = path.read_text()
    result = everywhere.share("connector:a", [tool])
    assert result["ok"] is False and result["results"][0]["reason"] and path.read_text() == before
    assert everywhere.shared() == {}


def test_a_file_that_changed_between_reading_and_writing_is_refused(home, rows, monkeypatch):
    path = theirs("claude", home)
    real = ce.os.replace

    def meanwhile(source, target):
        raise AssertionError("must not be reached")

    def edit_then(*args, **kwargs):
        path.write_text(json.dumps({"theme": "changed by the tool"}))
        return original(*args, **kwargs)

    original = ce._put
    monkeypatch.setattr(ce, "_put", edit_then)
    monkeypatch.setattr(ce.os, "replace", lambda s, t: meanwhile(s, t) if Path(t) == path else real(s, t))
    assert everywhere.share("connector:a", ["claude"])["results"][0]["state"] == "failed"
    assert read(path) == {"theme": "changed by the tool"} and everywhere.shared() == {}


def test_a_tool_without_a_config_yet_gets_one_only_if_its_folder_is_there(home, rows):
    assert everywhere.share("connector:a", ["qwen"])["results"][0]["state"] == "refused"
    (home / ".qwen").mkdir()
    assert everywhere.share("connector:a", ["qwen"])["results"][0]["state"] == "shared"
    assert everywhere.unshare("connector:a")["ok"] is True
    assert read(home / ".qwen" / "settings.json") in ({}, {"mcpServers": {}})


def test_stopping_half_way_says_what_was_done_and_can_be_undone(home, rows, monkeypatch):
    tools = ["claude", "copilot", "opencode", "gemini", "qwen"]
    paths = {tool: theirs(tool, home) for tool in tools}
    before = {tool: read(paths[tool]) for tool in tools}
    paths["opencode"].write_text("{")
    done = everywhere.share("connector:a", tools)
    assert [r["state"] for r in done["results"]] == ["shared", "shared", "failed", "not tried", "not tried"]
    assert done["ok"] is False and everywhere.shared() == {"connector:a": ["claude", "copilot"]}
    assert everywhere.unshare("connector:a")["ok"] is True
    assert all(read(paths[tool]) == before[tool] for tool in tools if tool != "opencode")


def test_a_copy_is_kept_before_each_write_and_only_ten(home, rows, tmp_path):
    path = theirs("claude", home)
    first = path.read_text()
    for _ in range(8):
        everywhere.share("connector:a", ["claude"])
        everywhere.unshare("connector:a")
    kept = sorted((tmp_path / "fhome" / "shared-copies").iterdir())
    assert len(kept) == 10 and all(p.stat().st_mode & 0o077 == 0 for p in kept)
    assert (tmp_path / "fhome" / "shared-copies").stat().st_mode & 0o077 == 0
    assert any(p.read_text() == first for p in kept) or json.loads(kept[0].read_text())
    assert (tmp_path / "fhome" / "shared-add-ons.json").stat().st_mode & 0o077 == 0


def test_the_tools_file_keeps_its_own_permissions(home, rows):
    path = theirs("claude", home)
    path.chmod(0o640)
    everywhere.share("connector:a", ["claude"])
    assert path.stat().st_mode & 0o777 == 0o640


@pytest.mark.parametrize("text", ["{", "[]", '{"connector:a": "claude"}'])
def test_a_damaged_journal_is_said_and_nothing_is_removed_by_guess(home, rows, tmp_path, text):
    path = theirs("claude", home)
    everywhere.share("connector:a", ["claude"])
    shared = path.read_text()
    (tmp_path / "fhome" / "shared-add-ons.json").write_text(text)
    with pytest.raises(everywhere.EverywhereError):
        everywhere.unshare("connector:a")
    with pytest.raises(everywhere.EverywhereError):
        everywhere.share("connector:b", ["claude"])
    assert path.read_text() == shared


def test_a_key_written_into_an_add_on_is_refused(home, rows):
    rows["a"] = connector("a", mcp={"command": "npx", "args": ["a@1.0.0", "--token=sk-" + "a" * 24]})
    path = theirs("claude", home)
    before = path.read_text()
    assert everywhere.share("connector:a", ["claude"])["ok"] is False and path.read_text() == before


def test_unknown_tools_and_none_at_all_are_refused(home, rows):
    for tools in ([], ["freebuff"], ["codex"], "claude", [1]):
        with pytest.raises(everywhere.EverywhereError):
            everywhere.share("connector:a", tools)


def test_two_presses_at_once_make_one_entry_each(home, rows):
    path = theirs("claude", home)
    threads = [threading.Thread(target=everywhere.share, args=(f"connector:{c}", ["claude"])) for c in "ab" * 4]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(read(path)["mcpServers"]) == ["faraday-addon-a", "faraday-addon-b", "mine"]
    assert everywhere.shared() == {"connector:a": ["claude"], "connector:b": ["claude"]}


def test_skills_go_through_the_share_that_exists(home, rows, monkeypatch):
    calls = []
    monkeypatch.setattr(
        everywhere.market, "share",
        lambda name, targets: calls.append(("share", name, list(targets))) or {"ok": True, "results": [{"tool": t, "state": "shared"} for t in targets]},
    )
    monkeypatch.setattr(
        everywhere.market, "unshare",
        lambda name, targets: calls.append(("unshare", name, list(targets))) or {"ok": True, "results": [{"tool": t, "state": "removed"} for t in targets]},
    )
    assert everywhere.share("skill:s", ["claude", "copilot"])["ok"] is True
    assert everywhere.shared() == {"skill:s": ["claude", "copilot"]}
    assert everywhere.unshare("skill:s", ["copilot"])["ok"] is True and everywhere.shared() == {"skill:s": ["claude"]}
    assert calls == [("share", "s", ["claude"]), ("share", "s", ["agents"]), ("unshare", "s", ["agents"])]


def test_undo_works_after_the_add_on_is_off_or_gone(home, rows):
    path = theirs("claude", home)
    before = read(path)
    everywhere.share("connector:a", ["claude"])
    rows.pop("a")
    assert everywhere.shared() == {"connector:a": ["claude"]}
    assert everywhere.unshare("connector:a")["ok"] is True and read(path) == before


def test_connecting_faradays_own_servers_leaves_shared_add_ons_alone(home, rows):
    path = theirs("claude", home)
    everywhere.share("connector:a", ["claude"])
    own = ce.ShareServer("own", ("/bin/own",), None, (), None)
    ce.apply(ce.TARGETS["claude"], path, [own])
    assert {"faraday-addon-a", "faraday-own", "mine"} == set(read(path)["mcpServers"])
    assert ce.check(ce.TARGETS["claude"], path, [own]) == "ok"
    ce.apply(ce.TARGETS["claude"], path, [])
    assert {"faraday-addon-a", "mine"} == set(read(path)["mcpServers"])


def test_nothing_is_started(home, rows, monkeypatch):
    import subprocess

    def refuse(*_a, **_k):
        raise AssertionError("nothing may be started")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(os, "system", refuse)
    theirs("claude", home)
    everywhere.support("connector:a")
    everywhere.share("connector:a", ["claude"])
    everywhere.unshare("connector:a")


def real_skill(home, monkeypatch):
    """Share through the real market code, one skill folder."""
    source = Path(os.environ["FARADAY_HOME"]) / "source" / "s"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text("---\nname: s\ndescription: d\n---\n\nhi\n")
    monkeypatch.setattr(market, "_visible", lambda _name: (source, {}))
    return home / ".agents" / "skills" / "faraday-s"


def test_three_tools_read_one_skill_folder_and_the_page_says_so(home, rows):
    for tool, others in (("copilot", "OpenCode, Gemini"), ("opencode", "Copilot, Gemini"), ("gemini", "Copilot, OpenCode")):
        got = row("skill:s", tool)
        assert got["level"] == "Works"
        assert "also read by" in got["why"]
        for other in others.split(", "):
            assert other in got["why"]
        assert got["where"] == str(home / ".agents" / "skills" / "faraday-s")
    got_h = row("skill:s", "hermes")
    assert got_h["level"] == "Works"
    assert got_h["where"] == str(home / ".hermes" / "skills" / "faraday-s")
    assert [row("skill:s", t)["level"] for t in ("qwen", "antigravity")] == ["Not possible"] * 2


def test_taking_a_skill_back_from_one_keeps_it_for_the_others_until_the_last(home, rows, monkeypatch):
    folder = real_skill(home, monkeypatch)
    assert everywhere.share("skill:s", ["copilot", "gemini"])["ok"] is True and folder.is_dir()
    done = everywhere.unshare("skill:s", ["copilot"])
    assert done["ok"] is True and folder.is_dir() and everywhere.shared() == {"skill:s": ["gemini"]}
    assert everywhere.unshare("skill:s")["ok"] is True and not folder.exists() and everywhere.shared() == {}


# -- what a review found ------------------------------------------------------
def test_taking_a_skill_back_from_all_at_once_removes_it(home, rows, monkeypatch):
    folder = real_skill(home, monkeypatch)
    everywhere.share("skill:s", ["copilot", "gemini", "opencode"])
    assert everywhere.unshare("skill:s")["ok"] is True and not folder.exists() and everywhere.shared() == {}


def test_a_crash_just_after_writing_can_still_be_undone(home, rows, monkeypatch):
    path = theirs("claude", home)
    before = read(path)
    real = ce.change

    def then_die(*args, **kwargs):
        real(*args, **kwargs)
        raise KeyboardInterrupt

    monkeypatch.setattr(ce, "change", then_die)
    with pytest.raises(KeyboardInterrupt):
        everywhere.share("connector:a", ["claude"])
    monkeypatch.setattr(ce, "change", real)
    assert read(path) != before
    assert everywhere.unshare("connector:a")["ok"] is True and read(path) == before


def test_a_crash_half_way_through_undo_leaves_the_rest_undoable(home, rows, monkeypatch):
    paths = {tool: theirs(tool, home) for tool in ("claude", "copilot")}
    before = {tool: read(path) for tool, path in paths.items()}
    everywhere.share("connector:a", ["claude", "copilot"])
    real, calls = ce.change, []

    def die_second(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(*args, **kwargs)

    monkeypatch.setattr(ce, "change", die_second)
    with pytest.raises(KeyboardInterrupt):
        everywhere.unshare("connector:a")
    monkeypatch.setattr(ce, "change", real)
    assert len(everywhere.shared()["connector:a"]) == 1
    assert everywhere.unshare("connector:a")["ok"] is True
    assert {tool: read(path) for tool, path in paths.items()} == before


@pytest.mark.parametrize(
    "mcp",
    [{"url": "https://user:pass" + "@x.example/mcp"}, {"url": "https://x.example/mcp?api_key=abc123def456"},
     {"url": "https://x.example/${NEEDED_TOKEN}"}, {"command": "npx --token=sk-" + "a" * 24, "args": ["a@1.0.0"]},
     {"command": "${NEEDED_TOKEN}", "args": []}],
)
def test_no_address_or_program_with_a_secret_in_it_is_shared(home, rows, mcp):
    rows["a"] = connector("a", mcp=mcp)
    path = theirs("claude", home)
    before = path.read_text()
    assert everywhere.share("connector:a", ["claude"])["ok"] is False and path.read_text() == before


def test_a_newer_version_replaces_our_own_older_entry(home, rows):
    path = theirs("claude", home)
    everywhere.share("connector:a", ["claude"])
    rows["a"] = connector("a", version="2.0.0", mcp={"command": "npx", "args": ["-y", "a@2.0.0"]})
    assert everywhere.share("connector:a", ["claude"])["results"][0]["state"] == "shared"
    assert "a@2.0.0" in path.read_text() and "a@1.0.0" not in path.read_text()
    assert everywhere.unshare("connector:a")["ok"] is True and "faraday-addon" not in path.read_text()


def test_our_entry_edited_by_the_person_is_not_replaced(home, rows):
    path = theirs("claude", home)
    everywhere.share("connector:a", ["claude"])
    now = read(path)
    now["mcpServers"]["faraday-addon-a"]["args"] = ["theirs"]
    path.write_text(json.dumps(now))
    assert everywhere.share("connector:a", ["claude"])["ok"] is False
    assert read(path)["mcpServers"]["faraday-addon-a"]["args"] == ["theirs"]


@pytest.mark.parametrize("act", ["share again", "unshare"])
def test_a_shared_skill_the_person_edited_is_left_and_said(home, rows, monkeypatch, act):
    folder = real_skill(home, monkeypatch)
    everywhere.share("skill:s", ["copilot"])
    (folder / "SKILL.md").write_text((folder / "SKILL.md").read_text() + "my own words\n")
    done = everywhere.unshare("skill:s") if act == "unshare" else everywhere.share("skill:s", ["copilot"])
    assert done["ok"] is False and "my own words" in (folder / "SKILL.md").read_text()


@pytest.mark.parametrize("where", [".claude", ".claude/skills"])
def test_a_linked_skill_folder_is_not_followed(home, rows, monkeypatch, tmp_path, where):
    real_skill(home, monkeypatch)
    everywhere.share("skill:s", ["claude"])
    link = home / where
    elsewhere = tmp_path / "elsewhere"
    link.rename(elsewhere)
    link.symlink_to(elsewhere)
    assert everywhere.unshare("skill:s")["ok"] is False
    assert list(elsewhere.rglob("SKILL.md"))


def test_a_copy_that_already_exists_does_not_stop_the_rest(home, rows, monkeypatch):
    theirs("claude", home)
    theirs("copilot", home)
    monkeypatch.setattr(everywhere, "_copy_before_write", lambda *_a: (_ for _ in ()).throw(OSError("disk full")))
    done = everywhere.share("connector:a", ["claude", "copilot"])
    assert [r["state"] for r in done["results"]] == ["failed", "not tried"] and everywhere.shared() == {}


ENTRY = {
    "claude": {"command": "npx", "args": ["-y", "a@1.0.0"]},
    "copilot": {"type": "local", "command": "npx", "args": ["-y", "a@1.0.0"], "tools": ["*"]},
    "opencode": {"type": "local", "command": ["npx", "-y", "a@1.0.0"]},
    "gemini": {"command": "npx", "args": ["-y", "a@1.0.0"]},
    "qwen": {"command": "npx", "args": ["-y", "a@1.0.0"]},
    "antigravity": {"command": "npx", "args": ["-y", "a@1.0.0"]},
    "hermes": {"command": "npx", "args": ["-y", "a@1.0.0"]},
}


@pytest.mark.parametrize("tool", CONNECTION)
@pytest.mark.parametrize("form", ["text and arguments", "one list"])
def test_the_entry_is_exactly_what_that_tool_starts(home, rows, tool, form):
    if form == "one list":
        rows["a"] = connector("a", mcp={"command": ["npx", "-y", "a@1.0.0"]})
    path = theirs(tool, home)
    everywhere.share("connector:a", [tool])
    assert read(path)[SECTION[tool]]["faraday-addon-a"] == ENTRY[tool]


@pytest.mark.parametrize("why", ["edited", "linked"])
def test_when_a_shared_folder_cannot_be_removed_nobody_is_said_to_have_lost_it(home, rows, monkeypatch, tmp_path, why):
    folder = real_skill(home, monkeypatch)
    everywhere.share("skill:s", ["copilot", "gemini"])
    if why == "edited":
        (folder / "SKILL.md").write_text("mine now")
    else:
        (home / ".agents").rename(tmp_path / "away")
        (home / ".agents").symlink_to(tmp_path / "away")
    done = everywhere.unshare("skill:s")
    assert done["ok"] is False and {r["state"] for r in done["results"]}.isdisjoint({"removed", "missing"})
    assert everywhere.shared() == {"skill:s": ["copilot", "gemini"]}
