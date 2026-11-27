"""Claude-format skills load unchanged; tool hooks follow the same JSON contract."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from faraday_ops import hooks, skills
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from test_workbench_runtime import make_runtime, wait_for

SKILL = """---
name: release-notes
description: Write release notes from the git log in the house style.
---

# Release notes

1. Read `git log`.
2. Group by area.
"""


def _skill_root(tmp_path: Path) -> Path:
    root = tmp_path / "claude-skills"
    (root / "release-notes").mkdir(parents=True)
    (root / "release-notes" / "SKILL.md").write_text(SKILL, encoding="utf-8")
    return root


def test_a_claude_skill_directory_loads_by_its_name(tmp_path: Path) -> None:
    root = _skill_root(tmp_path)
    cfg = {"skills": {"extra_roots": [str(root)]}}
    found = skills.find(cfg, "release-notes")
    assert found is not None
    assert found.name == "release-notes"
    assert found.description.startswith("Write release notes")
    assert found.warnings == []


def test_the_agent_is_told_about_skills_and_can_load_one(tmp_path: Path) -> None:
    root = _skill_root(tmp_path)
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(tool_calls=[{"name": "skill_load", "arguments": {"name": "release-notes"}}]),
            ModelReply(text="ok"),
        ],
        cfg={"skills": {"extra_roots": [str(root)]}},
    )
    started = runtime.start(RunRequest("notes", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    system = fake.calls[0]["messages"][0]["content"]
    assert "release-notes: Write release notes" in system
    tool = [m for m in fake.calls[1]["messages"] if m["role"] == "tool"][-1]
    assert "Group by area." in tool["content"]


def test_claude_hook_event_names_are_accepted() -> None:
    cfg = {"hooks": {"PreToolUse": [{"command": ["true"]}], "PostToolUse": [{"command": ["true"]}]}}
    configured, problems = hooks.read(cfg)
    assert problems == []
    assert set(configured) == {"pre_tool", "post_tool"}


def _script(tmp_path: Path, body: str) -> list[str]:
    path = tmp_path / "hook.py"
    path.write_text(body, encoding="utf-8")
    return [sys.executable, str(path)]


def test_a_pre_tool_hook_can_veto_one_call_and_the_run_goes_on(tmp_path: Path) -> None:
    veto = _script(
        tmp_path,
        "import json, sys\n"
        "event = json.load(sys.stdin)\n"
        "if event['tool_name'] == 'fs_read':\n"
        "    print('reading is off today', file=sys.stderr); sys.exit(2)\n",
    )
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": "a.txt"}}]),
            ModelReply(text="understood"),
        ],
        cfg={"hooks": {"PreToolUse": [{"command": veto}]}},
    )
    (workspace / "a.txt").write_text("secret\n", encoding="utf-8")
    started = runtime.start(RunRequest("read", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    tool = [m for m in fake.calls[1]["messages"] if m["role"] == "tool"][-1]
    assert "reading is off today" in tool["content"]
    assert "secret" not in tool["content"]


def test_a_post_tool_hook_sees_the_call_and_its_result(tmp_path: Path) -> None:
    log = tmp_path / "seen.json"
    record = _script(tmp_path, f"import sys\nopen({str(log)!r}, 'w').write(sys.stdin.read())\n")
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [
            ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": "a.txt"}}]),
            ModelReply(text="done"),
        ],
        cfg={"hooks": {"post_tool": [{"command": record}]}},
    )
    (workspace / "a.txt").write_text("hello\n", encoding="utf-8")
    started = runtime.start(RunRequest("read", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    seen = json.loads(log.read_text())
    assert seen["hook_event_name"] == "PostToolUse"
    assert seen["tool_name"] == "fs_read"
    assert seen["tool_input"] == {"path": "a.txt"}
    assert "hello" in seen["tool_response"]["output"]


def _claude_hooks(tmp_path: Path, matcher: str, exit_code: int) -> dict:
    script = tmp_path / f"hook{exit_code}.py"
    script.write_text(
        "import os, sys\n"
        f"open({str(tmp_path / 'cwd.txt')!r}, 'w').write(os.getcwd())\n"
        f"print('blocked by policy', file=sys.stderr); sys.exit({exit_code})\n",
        encoding="utf-8",
    )
    return {
        "hooks": {
            "PreToolUse": [
                {"matcher": matcher, "hooks": [{"type": "command", "command": f"{sys.executable} {script}"}]}
            ]
        }
    }


def test_a_claude_code_hook_config_loads_with_its_matcher(tmp_path: Path) -> None:
    configured, problems = hooks.read(_claude_hooks(tmp_path, "fs_write|fs_patch", 2))
    assert problems == []
    [hook] = configured["pre_tool"]
    assert hook.matcher == "fs_write|fs_patch"
    assert hook.argv[0] == sys.executable


def test_a_matcher_limits_which_tools_a_hook_sees(tmp_path: Path) -> None:
    cfg = _claude_hooks(tmp_path, "fs_write", 2)
    read = hooks.run(cfg, "pre_tool", {"tool_name": "fs_read"}, cwd=tmp_path)
    write = hooks.run(cfg, "pre_tool", {"tool_name": "fs_write"}, cwd=tmp_path)
    assert read["ran"] == 0 and not read["blocked"]
    assert write["blocked"] and "blocked by policy" in write["message"]


def test_claude_shaped_hooks_block_only_on_exit_2(tmp_path: Path) -> None:
    cfg = _claude_hooks(tmp_path, "", 1)
    result = hooks.run(cfg, "pre_tool", {"tool_name": "fs_write"}, cwd=tmp_path)
    assert result["ran"] == 1 and not result["blocked"]


def test_tool_hooks_do_not_run_from_the_agents_workspace(tmp_path: Path) -> None:
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        [ModelReply(tool_calls=[{"name": "fs_list", "arguments": {}}]), ModelReply(text="ok")],
        cfg=_claude_hooks(tmp_path, "", 0),
    )
    started = runtime.start(RunRequest("list", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    assert Path((tmp_path / "cwd.txt").read_text()).resolve() != workspace.resolve()
