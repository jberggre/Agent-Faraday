"""Rules that name their files: which files, whose rules, and only where the owner trusts the folder."""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from faraday_ops import paths
from faraday_ops.workbench import driver, rules, trust
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from test_workbench_runtime import make_runtime


@pytest.mark.parametrize(("glob", "path", "hit"), [
    ("*.ts", "a.ts", True), ("*.ts", "src/deep/a.ts", True), ("*.ts", "a.tsx", False),
    ("src/**/*.ts", "src/a.ts", True), ("src/**/*.ts", "src/x/y/a.ts", True), ("src/**/*.ts", "lib/a.ts", False),
    ("web/", "web/x/y.css", True), ("web/**", "web/x", True), ("web/*", "web/x/y", False),
    ("**", "anything/at.all", True), ("a?.py", "ab.py", True), ("a.b", "axb", False), ("Makefile", "sub/Makefile", True),
])
def test_which_files_a_pattern_names(glob, path, hit):
    assert rules.Rule("r", (glob,), "x").covers(path) is hit


@pytest.mark.parametrize(("place", "head", "globs"), [
    (".faraday/rules/a.md", "paths: src/**", ("src/**",)),
    (".faraday/rules/a.md", "paths:\n  - 'a/*.py'\n  - b.py", ("a/*.py", "b.py")),
    (".claude/rules/a.md", 'paths: ["x/*.ts", "y.ts"]', ("x/*.ts", "y.ts")),
    (".claude/rules/a.md", "title: x", ("**",)),
    (".cursor/rules/a.mdc", "description: x\nglobs: *.ts,*.tsx\nalwaysApply: false", ("*.ts", "*.tsx")),
    (".cursor/rules/a.mdc", "alwaysApply: true", ("**",)),
    (".github/instructions/a.instructions.md", 'applyTo: "**/*.{js,jsx}"', ("**/*.js", "**/*.jsx")),
])
def test_each_tools_own_way_of_writing_it(tmp_path, place, head, globs):
    path = tmp_path / place
    path.parent.mkdir(parents=True)
    path.write_text(f"---\n{head}\n---\nUse tabs.\n")
    assert [(r.name, r.globs, r.text) for r in rules.load(tmp_path)] == [(place, globs, "Use tabs.")]


@pytest.mark.parametrize(("place", "text"), [
    (".cursor/rules/a.mdc", "---\ndescription: ask me\n---\nText"),
    (".cursor/rules/a.mdc", "no header"),
    (".github/instructions/a.instructions.md", "---\n---\nText"),
    (".faraday/rules/a.md", "---\npaths: x\n---\n\n"),
    (".faraday/rules/a.txt", "---\npaths: x\n---\nText"),
    (".faraday/rules/a.md", "---\npaths: " + "*/" * 60 + "\n---\nText"),
])
def test_what_names_no_file_or_says_nothing_is_not_a_rule(tmp_path, place, text):
    path = tmp_path / place
    path.parent.mkdir(parents=True)
    path.write_text(text)
    assert rules.load(tmp_path) == []


def test_links_and_large_files_are_not_read(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "r.md").write_text("secret")
    project = tmp_path / "p"
    (project / ".faraday" / "rules").mkdir(parents=True)
    (project / ".faraday" / "rules" / "l.md").symlink_to(outside / "r.md")
    (project / ".faraday" / "rules" / "big.md").write_text("x" * (rules.MAX_FILE + 1))
    (project / ".claude").mkdir()
    (project / ".claude" / "rules").symlink_to(outside)
    (project / ".cursor").symlink_to(outside)
    assert rules.load(project) == []


def test_a_hostile_pattern_is_quick():
    rule = rules.parse("r", "---\npaths: '**/**/**/**/a'\n---\nx", ("paths",), True)
    began = time.monotonic()
    rule.covers("/".join(["d"] * 60) + "/b")
    assert time.monotonic() - began < 2


def test_each_rule_is_given_once_and_all_of_them_are_bounded():
    given = rules.Given([rules.Rule(f"r{i}", ("*.py",), "x" * 5000) for i in range(10)])
    first = given.note("a.py")
    assert first.count("Follow it") == 4 and given.note("a.py") == "" and given.note("a.ts") == ""


def read(path):
    return ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": path}}])


@pytest.mark.parametrize("trusted", [True, False])
def test_a_run_gets_the_rule_with_the_file_only_where_the_folder_is_trusted(tmp_path, monkeypatch, trusted):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    runtime, fake, workspace, _s, _b = make_runtime(tmp_path, [read("a.py"), read("./b.ts"), read("b.ts"), ModelReply(text="done")])
    for name in ("a.py", "b.ts"):
        (workspace / name).write_text(f"{name}\n")
    place = workspace / ".cursor" / "rules"
    place.mkdir(parents=True)
    (place / "ts.mdc").write_text("---\nglobs: *.ts\n---\nUSE-TABS\n")
    if trusted:
        trust.trust(workspace)
    started = runtime.start(RunRequest("look", str(workspace)))
    driver.drive(runtime, started["run_id"], timeout_s=20)
    said = [str(m["content"]) for m in fake.calls[-1]["messages"] if m.get("role") == "tool"]
    assert ["USE-TABS" in text for text in said] == [False, trusted, False]
    shown = [e["data"]["result"]["output"] for e in runtime.inspect(started["run_id"])["events"] if e["kind"] == "run.tool"]
    assert not any("USE-TABS" in text for text in shown)  # the record is of the file


def test_the_owner_sees_the_rules_before_trusting_the_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    place = tmp_path / "p" / ".faraday" / "rules"
    place.mkdir(parents=True)
    (place / "a.md").write_text("Use tabs.")
    before = trust.describe(tmp_path / "p")
    assert {"name": ".faraday/rules/a.md", "text": "Use tabs."} in before["files"]
    (place / "a.md").write_text("Use spaces.")
    assert trust.describe(tmp_path / "p")["digest"] != before["digest"]
    assert isinstance(tmp_path, Path)


# --- found by review ------------------------------------------------------------------------

@pytest.mark.parametrize("glob", ["*?*?*?*?*?*?*?*!", "**/*a*a*a*a*a*!", "**/**/**/**/**/x"])
@pytest.mark.parametrize("path", ["a" * 200, "/".join(["a" * 20] * 40)])
def test_no_pattern_takes_long(glob, path):
    began = time.monotonic()
    assert rules.Rule("r", (glob,), "x").covers(path) is False
    assert time.monotonic() - began < 0.5


@pytest.mark.parametrize("tool", [".faraday", ".claude", ".cursor", ".github"])
def test_a_linked_parent_folder_is_not_entered(tmp_path, monkeypatch, tool):
    outside, project = tmp_path / "outside", tmp_path / "p"
    for part in ("rules", "instructions"):
        (outside / part).mkdir(parents=True)
    project.mkdir()
    (project / tool).symlink_to(outside)
    monkeypatch.setattr(Path, "rglob", lambda *_a: pytest.fail("looked inside a link"))
    assert rules.load(project) == []
