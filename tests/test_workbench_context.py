"""What the workbench agent knows before its first step, and keeps as it works."""

from __future__ import annotations

from pathlib import Path

from faraday_ops.workbench import context
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from test_workbench_runtime import make_runtime, wait_for


def test_project_instructions_are_loaded_in_order(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("Use tabs.\n", encoding="utf-8")
    (tmp_path / "CLAUDE.md").write_text("Run make test.\n", encoding="utf-8")
    loaded = context.load_instructions(tmp_path)
    assert [name for name, _ in loaded] == ["AGENTS.md", "CLAUDE.md"]
    assert loaded[0][1].strip() == "Use tabs."


def test_a_huge_instruction_file_is_bounded(tmp_path: Path) -> None:
    (tmp_path / "FARADAY.md").write_text("x" * 100_000, encoding="utf-8")
    [(name, text)] = context.load_instructions(tmp_path)
    assert name == "FARADAY.md"
    assert len(text) <= context.MAX_INSTRUCTION_CHARS + 200
    assert "truncated" in text


def test_the_repo_map_names_python_symbols(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "core.py").write_text("class Engine:\n    def start(self):\n        pass\n\ndef helper():\n    pass\n", encoding="utf-8")
    (tmp_path / "web.js").write_text("export function render() {}\nclass View {}\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "x.py").write_text("def hidden(): pass\n", encoding="utf-8")
    text = context.repo_map(tmp_path, max_chars=4000)
    assert "pkg/core.py" in text
    assert "class Engine" in text and "def start" in text and "def helper" in text
    assert "web.js" in text and "render" in text and "View" in text
    assert "hidden" not in text


def test_the_repo_map_respects_its_budget(tmp_path: Path) -> None:
    for n in range(200):
        (tmp_path / f"m{n}.py").write_text(f"def f{n}():\n    pass\n", encoding="utf-8")
    assert len(context.repo_map(tmp_path, max_chars=1000)) <= 1000


def _pairs_are_consistent(messages):
    open_ids: set[str] = set()
    for message in messages:
        if message.get("role") == "assistant":
            open_ids = {c["id"] for c in message.get("tool_calls") or []}
        elif message.get("role") == "tool":
            if message.get("tool_call_id") not in open_ids:
                return False
    return True


def test_fit_keeps_the_goal_and_never_orphans_a_tool_reply():
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "the goal"},
    ]
    for n in range(30):
        messages.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"c{n}", "type": "function", "function": {"name": "fs_read", "arguments": "{}"}}]})
        messages.append({"role": "tool", "tool_call_id": f"c{n}", "name": "fs_read", "content": "y" * 2000})
    fitted = context.fit(messages, budget=2000)
    assert fitted[0]["content"] == "sys"
    assert fitted[1]["content"] == "the goal"
    assert sum(len(str(m.get("content") or "")) for m in fitted) // 4 <= 2000
    assert _pairs_are_consistent(fitted)


def test_the_run_sends_instructions_and_announces_them(tmp_path: Path) -> None:
    runtime, fake, workspace, _store, _bus = make_runtime(tmp_path, [ModelReply(text="ok")])
    (workspace / "AGENTS.md").write_text("Never touch secrets.\n", encoding="utf-8")
    started = runtime.start(RunRequest("hi", str(workspace)))
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    system = fake.calls[0]["messages"][0]["content"]
    assert "Never touch secrets." in system
    event = next(e for e in payload["events"] if e["kind"] == "run.context")
    assert event["data"]["instructions"] == ["AGENTS.md"]


def test_a_long_run_stays_inside_the_context_window(tmp_path: Path) -> None:
    # A different file each time: the same read repeated would be a loop, and the
    # loop guard rightly stops that, which is not what this test is about.
    replies = [
        ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": f"big{i}.txt"}}])
        for i in range(12)
    ] + [ModelReply(text="done")]
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path,
        replies,
        cfg={"models": {"roster": {"builder": {"context_tokens": 3000}}}},
    )
    for i in range(12):
        (workspace / f"big{i}.txt").write_text(chr(ord("a") + i) * 6000, encoding="utf-8")
    started = runtime.start(RunRequest("read it a lot", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    last = fake.calls[-1]["messages"]
    assert sum(len(str(m.get("content") or "")) for m in last) // 4 <= 3000
    assert "read it a lot" in last[1]["content"]
    assert _pairs_are_consistent(last)


def _rounds(n, size=2000, start=0):
    out = []
    for i in range(start, start + n):
        out.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"c{i}", "type": "function", "function": {"name": "fs_read", "arguments": "{}"}}]})
        out.append({"role": "tool", "tool_call_id": f"c{i}", "name": "fs_read", "content": "y" * size})
    return out


def test_fit_keeps_the_current_goal_after_resumed_history():
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "old question " + "q" * 400},
        {"role": "assistant", "content": "old answer " + "a" * 400},
        {"role": "user", "content": "THE CURRENT GOAL"},
        *_rounds(8, 400),
    ]
    fitted = context.fit(messages, budget=600, keep_head=4)
    assert any(m.get("content") == "THE CURRENT GOAL" for m in fitted)
    assert fitted[0]["content"] == "sys"
    assert _pairs_are_consistent(fitted)


def test_tool_call_arguments_count_toward_the_window():
    from faraday_ops import compact

    big = {"role": "assistant", "content": "", "tool_calls": [{"id": "w", "type": "function", "function": {"name": "fs_write", "arguments": '{"content": "' + "x" * 400_000 + '"}'}}]}
    assert compact.message_tokens(big) > 90_000
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "goal"},
        big,
        {"role": "tool", "tool_call_id": "w", "name": "fs_write", "content": "wrote"},
        *_rounds(2, 100, start=10),
    ]
    fitted = context.fit(messages, budget=2000)
    assert compact.total_tokens(fitted) <= 2000
    assert _pairs_are_consistent(fitted)


def test_fit_survives_a_head_larger_than_the_window():
    messages = [{"role": "system", "content": "s" * 40_000}, {"role": "user", "content": "goal"}]
    fitted = context.fit(messages, budget=1000)
    assert fitted[-1]["content"] == "goal"


def test_fit_never_drops_the_latest_tool_round():
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "goal"},
        *_rounds(3, 200),
        *_rounds(1, 40_000, start=99),
    ]
    fitted = context.fit(messages, budget=2000)
    assert fitted[-1].get("tool_call_id") == "c99"
    assert fitted[-2]["tool_calls"][0]["id"] == "c99"
    assert _pairs_are_consistent(fitted)


def test_instructions_are_sized_from_the_window(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("x" * 50_000, encoding="utf-8")
    [(_, text)] = context.load_instructions(tmp_path, max_chars=2000)
    assert len(text) <= 2200


def test_a_resumed_long_run_still_sends_the_current_goal(tmp_path: Path) -> None:
    from faraday_ops import session

    replies = [ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": f"big{i}.txt"}}]) for i in range(8)]
    replies.append(ModelReply(text="done"))
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path, replies, cfg={"models": {"roster": {"builder": {"context_tokens": 900}}}}
    )
    for i in range(8):
        (workspace / f"big{i}.txt").write_text(chr(ord("a") + i) * 3000, encoding="utf-8")
    session_id = session.new_session_id()
    session.save_session(
        {
            "id": session_id,
            "cwd": str(workspace),
            "created_at": "2026-11-25T00:00:00+00:00",
            "transcript": [
                {"role": "user", "content": "an old question " + "q" * 600},
                {"role": "assistant", "content": "an old answer " + "a" * 600},
            ],
        }
    )
    started = runtime.start(RunRequest("THE CURRENT GOAL", str(workspace), session_id=session_id))
    wait_for(runtime, started["run_id"], {"succeeded"})
    last = fake.calls[-1]["messages"]
    assert any("THE CURRENT GOAL" in str(m.get("content") or "") for m in last)
    assert _pairs_are_consistent(last)


def test_head_count_follows_the_goal_not_a_size_computed_at_the_start() -> None:
    """The runtime refits its own previous output each step; once resumed history
    is dropped a head size computed up front points at a tool message and the next
    fit deletes the goal (guarded end to end by the resumed-long-run test above)."""
    goal = {"role": "user", "content": "goal"}
    with_history = [{"role": "system", "content": "s"}, {"role": "user", "content": "old"}, goal, {"role": "tool", "content": "t"}]
    assert context.head_count(with_history, goal) == 3
    assert context.head_count([with_history[0], goal, with_history[3]], goal) == 2
    assert context.head_count([with_history[0]], goal) == 1  # goal absent: just the system prompt
