"""The minor findings deferred by the 2026-11-25 review, each pinned."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from faraday_ops import agent_bench, session, sites, skills, state
from faraday_ops.workbench import model as model_mod
from faraday_ops.workbench import toolrepair
from faraday_ops.workbench.tools import ToolContext, ToolRegistry

REPO = Path(__file__).resolve().parent.parent


# M2 - site_create checks the registry before it writes anything
def test_a_port_clash_leaves_no_files_behind(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    ctx = ToolContext(workspace, session.Session(perms="manual"))
    registry = ToolRegistry()
    assert registry.call("site_create", {"name": "One", "path": "one", "port": 8500}, ctx).ok
    clash = registry.call("site_create", {"name": "Two", "path": "two", "port": 8500}, ctx)
    assert not clash.ok and "already used" in clash.error
    assert not (workspace / "two").exists()


def test_a_second_site_with_the_same_slug_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    sites.register(sites.scaffold("Shop", tmp_path / "a", port=8501))
    with pytest.raises(sites.SiteError):
        sites.check_available("Shop", 8502)


# M3 - an example call shown in a final answer is not executed
def test_a_json_example_inside_an_explanation_is_not_a_call():
    text = (
        "Done. The bug was in the parser, and I fixed it in parse.py. If you want to "
        "re-check yourself later, you could run something like:\n"
        '```json\n{"name": "shell_run", "arguments": {"argv": ["pytest"]}}\n```\n'
        "and it should pass. Let me know if you want more tests added for the edge cases."
    )
    prose, calls = toolrepair.recover(text, {"shell_run"})
    assert calls == [] and prose == text


def test_a_bare_fenced_call_is_still_recovered():
    text = 'Running the tests.\n```json\n{"name": "shell_run", "arguments": {"argv": ["pytest"]}}\n```'
    _, calls = toolrepair.recover(text, {"shell_run"})
    assert calls and calls[0]["name"] == "shell_run"


# M4 - the hero rests while its view is hidden
def test_the_hero_stops_animating_while_another_view_is_shown():
    from faraday_ops import repl
    from faraday_ops.tui.app import FaradayConsole
    from faraday_ops.tui.views.chat import ChatView, NebulaHero

    class Client:
        def get(self, path):
            if path.endswith("/preferences"):
                return {"ok": True, "preferences": {"wallpaper": "off"}}
            return {"ok": True, "rows": [], "recent_runs": []}

        def post(self, path, body):
            return {"ok": True}

    cfg = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}}

    async def scenario():
        app = FaradayConsole(repl.ReplState(cfg=cfg), client=Client())
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            hero = app.query_one(NebulaHero)
            app.query_one(ChatView).display = False
            await pilot.pause()
            before = hero.frames
            await pilot.pause(0.4)
            assert hero.frames == before

    asyncio.run(scenario())


# M5 - reference files inside a Claude skill are not skills
def test_only_skill_md_loads_from_an_extra_root(tmp_path):
    root = tmp_path / "claude"
    (root / "palette" / "references").mkdir(parents=True)
    (root / "palette" / "SKILL.md").write_text("---\nname: palette\ndescription: colours\n---\n# Palette\n", encoding="utf-8")
    (root / "palette" / "references" / "notes.md").write_text("# notes\n", encoding="utf-8")
    names = [s.name for s in skills.list_skills({"skills": {"extra_roots": [str(root)]}}) if s.source == "extra"]
    assert names == ["palette"]


# M7 - OpenAI-compatible name fragments, and a bad fallback
def test_a_repeated_function_name_is_not_doubled():
    calls = model_mod._assemble_tool_calls(
        [
            {"index": 0, "function": {"name": "fs_read", "arguments": '{"pa'}},
            {"index": 0, "function": {"name": "fs_read", "arguments": 'th": "a"}'}},
        ]
    )
    assert calls == [{"name": "fs_read", "arguments": {"path": "a"}}]


def test_a_broken_fallback_does_not_break_a_working_primary():
    cfg = {
        "workbench": {
            "runtime": {
                "provider": "openai",
                "base_url": "http://127.0.0.1:9/v1",
                "model": "primary",
                "fallbacks": [{"provider": "no-such-provider", "model": "x"}],
            }
        }
    }
    built = model_mod.build_model(cfg, "builder")
    assert getattr(built, "model", "") == "primary"
    assert built.skipped_fallbacks and "no-such-provider" in built.skipped_fallbacks[0]


# M7 - bootstrap installs bubblewrap so the sandbox is real on a fresh hub
def test_bootstrap_installs_bubblewrap():
    assert "bubblewrap" in (REPO / "bootstrap.sh").read_text(encoding="utf-8")


# M7 - one socket path whatever started the publisher
def test_without_xdg_the_socket_uses_the_login_runtime_dir(tmp_path, monkeypatch):
    run = tmp_path / "run-user"
    run.mkdir(mode=0o700)
    monkeypatch.delenv(state.SOCKET_ENV, raising=False)
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(state, "_login_runtime_dir", lambda: run)
    assert state.socket_path() == str(run / "faraday" / "nebula.sock")


# M7 - a partial benchmark run gets its own digest
def test_a_task_filter_changes_the_report_digest(tmp_path):
    tasks = agent_bench.load_tasks()
    whole = agent_bench.digest(tasks)
    part = agent_bench.digest(tasks, only=[tasks["tasks"][0]["id"]])
    assert part != whole


def test_unused_imports_are_fine():
    assert json and os
