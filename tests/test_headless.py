"""`faraday run`: the workbench loop driven to completion without the console."""
from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from faraday_ops import budget, headless
from faraday_ops.workbench import driver
from faraday_ops.workbench import sandbox as sandbox_mod
from faraday_ops.workbench.model import FakeModel, ModelReply


def _cfg(root: Path) -> dict:
    return {"workbench": {"workspaces": {"roots": [str(root)]}}}


def _fix_model() -> FakeModel:
    return FakeModel(
        [
            ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": "a.py"}}]),
            ModelReply(tool_calls=[{"name": "fs_patch", "arguments": {"path": "a.py", "old": "1", "new": "2"}}]),
            ModelReply(text="done"),
        ]
    )


def _run(tmp_path: Path, model, *, prompt="fix it", approve="sandboxed", fmt="text", workspace=None, timeout_s=30.0):
    ws = tmp_path / "ws"
    if not ws.exists():
        ws.mkdir()
        (ws / "a.py").write_text("x = 1\n")
    out = io.StringIO()
    code = headless.run_headless(
        _cfg(tmp_path),
        prompt,
        str(workspace or ws),
        approve=approve,
        fmt=fmt,
        timeout_s=timeout_s,
        out=out,
        model_factory=lambda _c, _a: model,
        store_path=tmp_path / "wb.db",
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "budget.json",
    )
    return code, out.getvalue(), ws


needs_sandbox = pytest.mark.skipif(not sandbox_mod.available(), reason="no usable bubblewrap")


@needs_sandbox
def test_json_reports_status_steps_run_id_and_exits_0(tmp_path: Path) -> None:
    code, out, ws = _run(tmp_path, _fix_model(), fmt="json")
    report = json.loads(out)
    assert code == 0 and report["ok"] is True
    assert report["status"] == "succeeded" and report["steps"] == 3
    assert report["run_id"].startswith("run-")
    assert (ws / "a.py").read_text() == "x = 2\n"


@needs_sandbox
def test_jsonl_is_one_event_per_line_ending_in_run_done(tmp_path: Path) -> None:
    code, out, _ = _run(tmp_path, _fix_model(), fmt="jsonl")
    kinds = [json.loads(line)["kind"] for line in out.splitlines()]
    assert code == 0 and kinds[-1] == "run.done" and "run.tool" in kinds


@needs_sandbox
def test_text_prints_the_final_answer(tmp_path: Path) -> None:
    code, out, _ = _run(tmp_path, _fix_model())
    assert code == 0 and "done" in out


@needs_sandbox
def test_a_failed_run_after_work_exits_1(tmp_path: Path) -> None:
    model = FakeModel([ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": "a.py"}}])])
    code, out, _ = _run(tmp_path, model, fmt="json")
    assert code == 1 and json.loads(out)["status"] == "failed"


def test_empty_prompt_exits_2(tmp_path: Path) -> None:
    code, out, _ = _run(tmp_path, _fix_model(), prompt="  ", fmt="json")
    assert code == 2 and json.loads(out)["status"] == "refused"


def test_workspace_outside_the_roots_exits_2_with_the_reason(tmp_path: Path) -> None:
    other = tmp_path.parent / "elsewhere"
    other.mkdir(exist_ok=True)
    code, out, _ = _run(tmp_path, _fix_model(), fmt="json", workspace=other)
    assert code == 2 and "workspace" in json.loads(out)["reason"].lower()


def test_sandboxed_approval_without_a_sandbox_exits_2(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(sandbox_mod, "available", lambda: False)
    code, out, _ = _run(tmp_path, _fix_model(), fmt="json")
    assert code == 2 and "bubblewrap" in json.loads(out)["reason"]


def test_approve_none_waits_then_cancels_at_the_timeout_and_exits_3(tmp_path: Path) -> None:
    code, out, ws = _run(tmp_path, _fix_model(), approve="none", fmt="json", timeout_s=0.5)
    assert code == 3 and json.loads(out)["status"] == "cancelled"
    assert (ws / "a.py").read_text() == "x = 1\n"


def test_driver_rejects_an_unknown_approval_mode() -> None:
    with pytest.raises(ValueError):
        driver.drive(object(), "run-x", timeout_s=1, approve="all")


def test_cli_run_passes_parsed_arguments_to_the_runner(monkeypatch) -> None:
    from faraday_ops import cli

    seen = {}
    monkeypatch.setattr(headless, "run_headless", lambda cfg, prompt, ws, **kw: seen.update(prompt=prompt, ws=ws, **kw) or 0)
    code = cli.main(["run", "do it", "--workspace", "/w", "--format", "json", "--approve", "none", "--timeout", "5"])
    assert code == 0
    assert seen["prompt"] == "do it" and seen["ws"] == "/w"
    assert seen["fmt"] == "json" and seen["approve"] == "none" and seen["timeout_s"] == 5.0


@needs_sandbox
def test_a_relative_workspace_means_the_callers_directory(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.py").write_text("x = 1\n")
    monkeypatch.chdir(ws)
    code, out, _ = _run(tmp_path, _fix_model(), fmt="json", workspace=".")
    assert code == 0 and (ws / "a.py").read_text() == "x = 2\n"


@needs_sandbox
def test_a_network_call_is_declined_and_the_run_continues_to_an_answer(tmp_path: Path) -> None:
    model = FakeModel(
        [
            ModelReply(tool_calls=[{"name": "shell_run", "arguments": {"argv": ["pip", "install", "x"], "network": True}}]),
            ModelReply(text="could not install; here is the manual step"),
        ]
    )
    code, out, _ = _run(tmp_path, model, fmt="json")
    report = json.loads(out)
    assert code == 0 and report["status"] == "succeeded"
    assert report["refused"] == ["network: shell_run"]
    assert "manual step" in report["text"]
    told = model.calls[1]["messages"][-1]
    assert told["role"] == "tool" and "declined" in told["content"]


@needs_sandbox
def test_a_readonly_run_reads_and_answers_but_a_write_is_declined(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.py").write_text("x = 1\n")
    model = FakeModel(
        [
            ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": "a.py"}}]),
            ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": "a.py", "content": "x = 2\n"}}]),
            ModelReply(text="I read it; changing it needs a normal run."),
        ]
    )
    out = io.StringIO()
    code = headless.run_headless(
        _cfg(tmp_path), "review a.py", str(ws), mode="plan", approve="readonly", fmt="json", out=out,
        model_factory=lambda _c, _a: model, store_path=tmp_path / "wb.db",
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "budget.json",
    )
    report = json.loads(out.getvalue())
    assert code == 0 and "normal run" in report["text"]
    assert (ws / "a.py").read_text() == "x = 1\n"
    assert report["status"] == "succeeded"


@needs_sandbox
def test_a_model_that_keeps_writing_in_a_readonly_run_is_stopped_not_looped(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.py").write_text("x = 1\n")
    write = {"name": "fs_write", "arguments": {"path": "a.py", "content": "x = 2\n"}}
    model = FakeModel(
        [ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": "a.py"}}])]
        + [ModelReply(tool_calls=[write]) for _ in range(5)]
    )
    out = io.StringIO()
    code = headless.run_headless(
        _cfg(tmp_path), "review a.py", str(ws), mode="plan", approve="readonly", fmt="json", out=out,
        model_factory=lambda _c, _a: model, store_path=tmp_path / "wb.db",
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "budget.json",
    )
    assert code == 1 and "policy_refused" in json.loads(out.getvalue())["text"]
    assert (ws / "a.py").read_text() == "x = 1\n"


# ---- --max-steps tests ----


def test_cli_run_max_steps_parsed_as_int(monkeypatch) -> None:
    from faraday_ops import cli, headless

    seen: dict = {}
    monkeypatch.setattr(headless, "run_headless", lambda cfg, prompt, ws, **kw: seen.update(kw) or 0)
    code = cli.main(["run", "x", "--max-steps", "120"])
    assert code == 0
    assert seen.get("max_steps") == 120


def test_cli_run_max_steps_defaults_to_none(monkeypatch) -> None:
    from faraday_ops import cli, headless

    seen: dict = {}
    monkeypatch.setattr(headless, "run_headless", lambda cfg, prompt, ws, **kw: seen.update(kw) or 0)
    code = cli.main(["run", "x"])
    assert code == 0
    assert seen.get("max_steps") is None


def test_cli_run_max_steps_zero_exits_2(tmp_path) -> None:
    from faraday_ops import cli

    with pytest.raises(SystemExit) as exc:
        cli.main(["run", "x", "--max-steps", "0"])
    assert exc.value.code == 2


def test_cli_run_max_steps_too_large_exits_2(tmp_path) -> None:
    from faraday_ops import cli

    with pytest.raises(SystemExit) as exc:
        cli.main(["run", "x", "--max-steps", "1000"])
    assert exc.value.code == 2


def test_headless_run_passes_max_steps_to_runtime(tmp_path, monkeypatch) -> None:
    from faraday_ops import headless

    runtime_kwargs: dict = {}

    def fake_init(self, *a, **kw):
        runtime_kwargs.update(kw)

    monkeypatch.setattr(headless, "AgentRuntime", type("FakeRuntime", (), {"__init__": fake_init, "start": lambda s, r: {"run_id": "r1"}, "cancel": lambda s, r: None, "inspect": lambda s, r: {"run": {"status": "succeeded"}}, "events": lambda s, r, seq: {"events": []}}))

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.py").write_text("x = 1\n")

    import io as _io
    out = _io.StringIO()
    code = headless.run_headless(
        _cfg(tmp_path), "x", str(ws), max_steps=7, out=out,
    )
    assert code == 0
    assert runtime_kwargs.get("max_steps") == 7


def test_run_help_mentions_max_steps(tmp_path) -> None:
    from faraday_ops import cli as _cli
    import io
    import sys
    captured = io.StringIO()
    old = sys.stdout
    sys.stdout = captured
    try:
        _cli.build_parser().parse_args(["run", "--help"])
    except SystemExit as e:
        assert e.code == 0
    finally:
        sys.stdout = old
    help_text = captured.getvalue()
    assert "max-steps" in help_text


def _commit_model() -> FakeModel:
    return FakeModel(
        [
            ModelReply(tool_calls=[{"name": "git_commit", "arguments": {"paths": ["a.py"], "message": "Fix a"}}]),
            ModelReply(text="done"),
        ]
    )


def _repo(tmp_path: Path) -> Path:
    import subprocess

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.py").write_text("x = 1\n")
    for argv in (["init", "-q"], ["config", "user.name", "t"], ["config", "user.email", "t@example.invalid"]):
        subprocess.run(["git", *argv], cwd=ws, check=True)
    return ws


def _commits(ws: Path) -> int:
    import subprocess

    done = subprocess.run(["git", "rev-list", "--count", "--all"], cwd=ws, capture_output=True, text=True, check=True)
    return int(done.stdout.strip() or 0)


@needs_sandbox
@pytest.mark.parametrize("prompt", ["my tests fail, make them pass", "fix it, but do not commit", "fix it without committing", "never commit this"])
def test_an_unattended_run_does_not_commit_unless_it_was_asked_to(tmp_path: Path, prompt: str) -> None:
    ws = _repo(tmp_path)
    model = _commit_model()
    code, out, _ = _run(tmp_path, model, prompt=prompt, fmt="json")
    report = json.loads(out)
    assert code == 0 and _commits(ws) == 0
    assert report["refused"] == ["git_commit: the task did not ask for a commit"]
    assert model.calls[1]["messages"][-1]["role"] == "tool"


@needs_sandbox
@pytest.mark.parametrize("prompt", ["fix it and commit it", "Commit the three files one by one", "fix it, check it in", "do not push, just commit a.py"])
def test_an_unattended_run_commits_when_asked(tmp_path: Path, prompt: str) -> None:
    ws = _repo(tmp_path)
    code, _out, _ = _run(tmp_path, _commit_model(), prompt=prompt, fmt="json")
    assert code == 0 and _commits(ws) == 1


@needs_sandbox
def test_what_the_report_adds_is_printed_after_a_streamed_answer(tmp_path: Path) -> None:
    class Streaming:
        model = "fake"

        def __init__(self) -> None:
            self.calls = 0

        def chat(self, *args, on_delta=None, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": "i.html", "content": "<p>$7.25</p>"}}])
            if on_delta:
                on_delta("Ready.")
            return ModelReply(text="Ready.")

    code, out, _ws = _run(tmp_path, Streaming())
    assert code == 0 and out.count("Ready.") == 1 and "`$7.25`" in out
