"""What each AI tool here already has, from its own list and its own settings."""
from __future__ import annotations

import json
import os
import sys
import time

import pytest

from faraday_ops import tool_addons as t

# Recorded 2026-12-01 in an empty home with one add-on made for the purpose.
COPILOT = 'Built-in plugins:\n  • browser-use (v0.2.1) [disabled]\n\nInstalled plugins:\n  • dummy-ext (v1.2.3)\n'
COPILOT_NONE = "No plugins installed.\n\nUse 'copilot plugin install <source>' to install a plugin.\nBuilt-in plugins:\n  • browser-use (v0.2.1) [disabled]\n"
AGY = '[\n  {\n    "name": "dummy-ext",\n    "enabled": true,\n    "version": "1.2.3",\n    "source": "antigravity"\n  }\n]\n'
GEMINI = ("✓ dummy-ext (1.2.3)\n ID: ff40\n name: 784e\n Path: /x/dummy-ext\n Source: /x/dummy-ext (Type: link)\n"
          " Enabled (User): true\n Enabled (Workspace): true\n Agent skills:\n  hello: say hello\n")
QWEN = ("✓ dummy-ext (1.2.3)\n Description: A test\n Path: /x/dummy-ext\n Origin: QwenCode\n Enabled (User): true\n"
        " Enabled (Workspace): true\n Skills:\n  hello\n")
ONE = [{"name": "dummy-ext", "on": True, "version": "1.2.3"}]


@pytest.mark.parametrize(("tool", "text", "items"), [
    ("copilot", COPILOT, ONE), ("copilot", COPILOT_NONE, []), ("antigravity", AGY, ONE), ("antigravity", "[]\n", []),
    ("gemini", GEMINI, ONE), ("gemini", "No extensions installed.\n", []), ("qwen", QWEN, ONE), ("qwen", "No extensions installed.\n", []),
    ("gemini", GEMINI.replace("(User): true", "(User): false"), [{**ONE[0], "on": False}]),
    ("copilot", COPILOT.replace("(v1.2.3)", "(v1.2.3) [disabled]"), [{**ONE[0], "on": False}]),
    ("gemini", "\x1b[32m✓\x1b[0m \x1b[1mdummy-ext\x1b[0m (1.2.3)\n", ONE),
])
def test_each_recorded_list(monkeypatch, tool, text, items):
    monkeypatch.setattr(t.shutil, "which", lambda n: f"/bin/{n}")
    assert t._plugins(tool, lambda _argv: (0, text)) == {"ok": True, "items": items, "reason": ""}


@pytest.mark.parametrize("tool", list(t.LISTS))
@pytest.mark.parametrize(("answer", "why"), [
    ((0, "Please sign in to continue"), "form"), ((0, ""), "form"), ((1, "x"), "status 1"), ((None, ""), "in time"),
    ((0, '{"a": 1}'), "form"), ((0, "\x00\xff" * 100), "form"),
])
def test_what_cannot_be_read_says_why(monkeypatch, tool, answer, why):
    monkeypatch.setattr(t.shutil, "which", lambda n: f"/bin/{n}")
    found = t._plugins(tool, lambda _argv: answer)
    assert found["ok"] is False and found["items"] == [] and why in found["reason"]


def test_a_missing_program_or_one_that_will_not_start(monkeypatch):
    monkeypatch.setattr(t.shutil, "which", lambda _n: None)
    assert t._plugins("gemini", lambda _a: pytest.fail("ran"))["reason"] == "not installed"
    monkeypatch.setattr(t.shutil, "which", lambda n: n)

    def refuse(_argv):
        raise PermissionError("no")

    assert "could not be started" in t._plugins("gemini", refuse)["reason"]


def test_exactly_these_commands_and_never_one_that_starts_connections():
    assert {tool: argv for tool, (argv, _p) in t.LISTS.items()} == {
        "copilot": ("copilot", "plugin", "list"), "antigravity": ("agy", "plugin", "list", "--json"),
        "gemini": ("gemini", "extensions", "list"), "qwen": ("qwen", "extensions", "list"),
        "claude": ("claude", "plugin", "list", "--json")}
    assert not any("mcp" in argv or "freebuff" in argv[0] for argv, _p in t.LISTS.values())


def test_names_are_cleaned_and_bounded(monkeypatch):
    monkeypatch.setattr(t.shutil, "which", lambda n: n)
    rows = [{"name": f"a\x1b[31m‮{i}" + "x" * 500} for i in range(1000)] + [3, {"name": 4}]
    items = t._plugins("antigravity", lambda _a: (0, json.dumps(rows)))["items"]
    assert len(items) == t.MAX_ITEMS and all(len(i["name"]) <= 80 and "\x1b" not in i["name"] and "‮" not in i["name"] for i in items)


def test_a_hang_is_stopped_with_its_children(tmp_path):
    mark = tmp_path / "pid"
    code = f"import subprocess,sys,time;p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);open({str(mark)!r},'w').write(str(p.pid));time.sleep(60)"
    began = time.monotonic()
    assert t.run((sys.executable, "-c", code), timeout_s=1.5)[0] is None
    assert time.monotonic() - began < 8
    child = int(mark.read_text())
    for _ in range(50):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            return
        if open(f"/proc/{child}/stat").read().split(")")[1].split()[0] == "Z":
            return
        time.sleep(0.05)
    pytest.fail("a child was left")


def test_the_program_gets_no_keys_no_input_no_screen_and_no_project(monkeypatch):
    for name in ("GEMINI_API_KEY", "GITHUB_TOKEN", "FARADAY_HOME", "MY_PASSWORD", "DISPLAY"):
        monkeypatch.setenv(name, "marker")
    code, text = t.run((sys.executable, "-c", "import os,sys;print(dict(os.environ), repr(sys.stdin.read()), os.getcwd(), os.listdir('.'))"))
    assert code == 0 and "marker" not in text and "''" in text and "faraday-list-" in text and text.rstrip().endswith("[]")


def test_output_is_bounded():
    _code, text = t.run((sys.executable, "-c", "print('x' * 5_000_000)"))
    assert len(text) == t.MAX_OUTPUT


def test_connections_come_from_the_settings_and_nothing_is_started(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(t.shutil, "which", lambda n: n if n in ("claude", "hermes", "opencode") else None)
    (tmp_path / ".claude.json").write_text(json.dumps({"mcpServers": {"mine": {"command": "x"}, "faraday-a": {"command": "y"}}}))
    (tmp_path / ".hermes").mkdir()
    (tmp_path / ".hermes" / "config.yaml").write_text("mcp_servers:\n  off:\n    url: x\n    enabled: false\n")
    found = {row["tool"]: row for row in t.installed(lambda _argv: (0, "[]"))}
    assert set(found) == {"claude", "hermes", "opencode"}
    assert [(i["name"], i["on"], i["ours"]) for i in found["claude"]["connections"]["items"]] == [("mine", True, False), ("faraday-a", True, True)]
    assert found["hermes"]["connections"]["items"][0]["on"] is False
    assert found["opencode"]["plugins"]["items"] == []


@pytest.mark.parametrize("text", ["{", "[" * 100_000, "[]", '{"mcpServers": 3}'])
def test_settings_that_cannot_be_read_are_said_and_the_rest_still_shown(tmp_path, monkeypatch, text):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(t.shutil, "which", lambda n: n if n == "claude" else None)
    (tmp_path / ".claude.json").write_text(text)
    found = t.installed(lambda _argv: (0, '[{"name": "p"}]'))[0]
    assert found["connections"]["ok"] is False and found["plugins"]["items"][0]["name"] == "p"
