from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from faraday_ops import budget, session
from faraday_ops.workbench import delegate, driver
from faraday_ops.workbench.model import FakeModel, ModelReply
from faraday_ops.workbench.runtime import AgentRuntime, RunRequest
from faraday_ops.workbench.store import WorkbenchStore
from faraday_ops.workbench.tools import ToolContext, ToolError, ToolRegistry


def _cfg(
    *,
    auto_approve: str = "read_only",
    enabled: bool = True,
    max_per_run: int = 6,
) -> dict[str, Any]:
    providers = [
        {
            "name": name,
            "mode": mode,
            "command": ["assistant", "{prompt}"],
            "read_only": read_only,
            "family": name,
            "capabilities": ["code"],
        }
        for name, mode, read_only in (
            ("reader", "batch", True),
            ("builder", "batch", False),
            ("interactive", "interactive", True),
        )
    ]
    return {
        "offload": {"enabled": True, "chain": [p["name"] for p in providers], "providers": providers},
        "workbench": {
            "delegate": {
                "enabled": enabled,
                "max_per_run": max_per_run,
                "auto_approve": auto_approve,
            }
        },
    }


def _plan_in_config_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        delegate.router_mod,
        "plan",
        lambda cfg, *, need=(): {
            "order": list(cfg["offload"]["chain"]),
            "skipped": [],
        },
    )


def _context(tmp_path: Path, cfg: dict[str, Any] | None = None) -> ToolContext:
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    return ToolContext(
        workspace,
        session.Session(perms="manual"),
        cfg=cfg or _cfg(),
    )


def test_read_only_need_selects_only_read_only_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg()
    _plan_in_config_order(monkeypatch)
    assert delegate.choose(cfg, [], None) == ["reader"]


def test_write_need_selects_only_write_capable_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg()
    _plan_in_config_order(monkeypatch)
    assert delegate.choose(cfg, ["write"], None) == ["builder"]


def test_explicit_ineligible_provider_is_refused_with_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _plan_in_config_order(monkeypatch)
    with pytest.raises(ToolError, match="builder.*read-only"):
        delegate.choose(_cfg(), [], "builder")


def test_interactive_providers_are_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    _plan_in_config_order(monkeypatch)
    assert "interactive" not in delegate.choose(_cfg(), ["write"], None)


def test_failed_provider_falls_back_and_records_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plan_in_config_order(monkeypatch)
    cfg = _cfg()
    cfg["offload"]["chain"] = ["broken", "reader"]
    cfg["offload"]["providers"].insert(
        0,
        {
            "name": "broken",
            "mode": "batch",
            "command": ["assistant", "{prompt}"],
            "read_only": True,
            "family": "broken",
        },
    )
    reports = iter(
        [
            {"ok": False, "reason": "quota exhausted", "stdout": ""},
            {"ok": True, "reason": "", "stdout": "answer"},
        ]
    )
    calls: list[tuple[str, str, str]] = []

    def run(_cfg: dict[str, Any], name: str, prompt: str, *, cwd: str, **_kw: Any) -> dict[str, Any]:
        calls.append((name, prompt, cwd))
        return next(reports)

    monkeypatch.setattr(delegate.offload_mod, "run", run)
    # A fallback only gets the prompt when the owner already allowed it in this project.
    cfg["data_dir"] = str(tmp_path / "data")
    ctx = _context(tmp_path, cfg)
    from faraday_ops.workbench import consent

    consent.grant(cfg, str(ctx.workspace.resolve()), "reader")
    result = ToolRegistry().call("delegate", {"prompt": "plain task"}, ctx)
    assert result.ok and result.output == "[answered by reader]\nanswer"  # the model must be able to say who answered
    assert result.data["provider"] == "reader"
    assert result.data["attempts"] == [
        {"provider": "broken", "ok": False, "reason": "quota exhausted"},
        {"provider": "reader", "ok": True, "reason": ""},
    ]
    assert calls == [
        ("broken", "plain task", str(ctx.workspace)),
        ("reader", "plain task", str(ctx.workspace)),
    ]


def test_all_provider_failures_are_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _plan_in_config_order(monkeypatch)
    monkeypatch.setattr(
        delegate.offload_mod,
        "run",
        lambda _cfg, name, _prompt, *, cwd, **_kw: {
            "ok": False,
            "reason": f"{name} unavailable",
            "stdout": "",
        },
    )
    result = ToolRegistry().call("delegate", {"prompt": "task"}, _context(tmp_path))
    assert result.ok is False
    assert "reader: reader unavailable" in result.error
    assert "interactive: interactive unavailable" not in result.error


def test_preview_shows_prompt_target_and_write_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plan_in_config_order(monkeypatch)
    registry = ToolRegistry()
    ctx = _context(tmp_path)
    read_preview = registry.preview("delegate", {"prompt": "research this"}, ctx)
    assert read_preview.action == "delegate"
    assert read_preview.target == "ask:reader"
    assert "research this" in read_preview.diff
    assert "answers only; cannot change files" in read_preview.diff
    assert read_preview.command == ("reader",)
    assert "the prompt leaves this machine" in read_preview.reason

    write_preview = registry.preview(
        "delegate", {"prompt": "implement it", "need": ["write"]}, ctx
    )
    assert write_preview.target == "build:builder"
    assert f"WRITE-CAPABLE: may edit files in {ctx.workspace}" in write_preview.diff


def test_per_run_delegation_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _plan_in_config_order(monkeypatch)
    monkeypatch.setattr(
        delegate.offload_mod,
        "run",
        lambda *_args, **_kwargs: {"ok": True, "stdout": "answer", "reason": ""},
    )
    ctx = _context(tmp_path, _cfg(max_per_run=1))
    registry = ToolRegistry()
    assert registry.call("delegate", {"prompt": "first"}, ctx).ok
    second = registry.call("delegate", {"prompt": "second"}, ctx)
    assert not second.ok and "per-run limit of 1" in second.error


def test_disabled_delegate_is_absent_from_tool_definitions() -> None:
    definitions = ToolRegistry().tool_definitions(_cfg(enabled=False))
    assert "delegate" not in {item["function"]["name"] for item in definitions}


def test_prompt_longer_than_8000_characters_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plan_in_config_order(monkeypatch)
    result = ToolRegistry().call("delegate", {"prompt": "x" * 8001}, _context(tmp_path))
    assert not result.ok and "8000" in result.error


def test_ordinary_prompt_reaches_offload_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plan_in_config_order(monkeypatch)
    prompt = "python 3.12 in src/app/main.py"
    seen: list[str] = []
    monkeypatch.setattr(
        delegate.offload_mod,
        "run",
        lambda _cfg, _name, actual, *, cwd, **_kw: seen.append(actual)
        or {"ok": True, "stdout": "done", "reason": ""},
    )
    result = ToolRegistry().call("delegate", {"prompt": prompt}, _context(tmp_path))
    assert result.ok and seen == [prompt]


def test_skill_guidance_requires_owner_mark_provider_match_and_non_private_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from faraday_ops import market

    home = tmp_path / "home"
    faraday_home = tmp_path / "faraday"
    source = home / ".claude" / "skills" / "briefing"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text(
        "---\nname: briefing\ndescription: Prepare a careful briefing.\n---\n\n"
        "When asked for a briefing, cite the source text.\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FARADAY_HOME", str(faraday_home))
    assert market.install(source)["ok"] is True
    assert market.enable("briefing")["ok"] is True
    assert market.set_send_along("briefing", True)["ok"] is True

    cfg = _cfg()
    guidance = delegate.skill_guidance(
        cfg,
        "Prepare a briefing for the owner.",
        provider="reader",
        allowed_providers=["reader"],
    )
    assert "BEGIN OWNER SKILL DATA: briefing" in guidance
    assert "cite the source text" in guidance
    assert "END OWNER SKILL DATA: briefing" in guidance
    assert delegate.skill_guidance(
        cfg,
        "Prepare a briefing.",
        provider="builder",
        allowed_providers=["reader"],
    ) == ""
    assert delegate.skill_guidance(
        cfg,
        "Unrelated work.",
        provider="reader",
        allowed_providers=["reader"],
    ) == ""
    assert delegate.skill_guidance(
        cfg,
        "Prepare a briefing.",
        provider="reader",
        allowed_providers=["reader"],
        private=True,
    ) == ""
    ctx = _context(tmp_path, cfg)
    preview = ToolRegistry().preview("delegate", {"prompt": "Prepare a briefing."}, ctx)
    assert "BEGIN OWNER SKILL DATA: briefing" in preview.diff
    outgoing: list[str] = []
    # This fake follows the contract: "Never raises for a failed provider; returns a report."
    monkeypatch.setattr(
        delegate.offload_mod,
        "run",
        lambda _cfg, _name, prompt, *, cwd, **_kw: outgoing.append(prompt)
        or {"ok": True, "stdout": "done", "reason": ""},
    )
    result = ToolRegistry().call("delegate", {"prompt": "Prepare a briefing."}, ctx)
    assert result.ok
    assert "BEGIN OWNER SKILL DATA: briefing" in outgoing[0]
    assert "END OWNER SKILL DATA: briefing" in outgoing[0]


def test_skill_guidance_caps_text_and_never_includes_scripts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from faraday_ops import market

    home = tmp_path / "home"
    faraday_home = tmp_path / "faraday"
    cfg = _cfg()
    for index in range(4):
        source = home / ".claude" / "skills" / f"briefing-{index}"
        source.mkdir(parents=True)
        (source / "SKILL.md").write_text(
            f"---\nname: briefing-{index}\ndescription: A briefing method.\n---\n\n"
            + "briefing " + ("x" * 6000),
            encoding="utf-8",
        )
        (source / "helper.py").write_text("never include this script\n", encoding="utf-8")
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("FARADAY_HOME", str(faraday_home))
        assert market.install(source)["ok"] is True
        assert market.enable(f"briefing-{index}")["ok"] is True
        assert market.set_send_along(f"briefing-{index}", True)["ok"] is True

    guidance = delegate.skill_guidance(
        cfg,
        "Prepare a briefing.",
        provider="reader",
        allowed_providers=["reader"],
    )
    assert len(guidance) <= 12_000
    assert guidance.count("<BEGIN OWNER SKILL DATA:") <= 3
    assert guidance.count("<BEGIN OWNER SKILL DATA:") == guidance.count("<END OWNER SKILL DATA:")
    assert "never include this script" not in guidance


class _ApprovalRuntime:
    def __init__(self, cfg: dict[str, Any], target: str) -> None:
        self.cfg = cfg
        self.approved: list[tuple[str, Any]] = []
        self.approvals = [
            {
                "id": "approval-1",
                "kind": "delegate",
                "target": target,
                "tool": "delegate",
                "status": "pending",
                "network": False,
            }
        ]
        self.statuses = ["running", "succeeded"]

    def inspect(self, _run_id: str) -> dict[str, Any]:
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        return {"run": {"status": status}, "events": [], "approvals": self.approvals}

    def events(self, _run_id: str, _after: int = 0) -> dict[str, Any]:
        return {"events": []}

    def approve(self, _run_id: str, approval_id: str, decision: Any) -> None:
        self.approved.append((approval_id, decision))

    def cancel(self, _run_id: str) -> None:
        raise AssertionError("unexpected timeout")


@pytest.mark.parametrize(
    ("auto_approve", "target", "decision", "refused"),
    [
        ("read_only", "ask:reader", True, []),
        ("read_only", "build:builder", "skip", ["delegate: write delegation requires owner approval"]),
        ("all", "ask:reader", True, []),
        ("all", "build:builder", True, []),
    ],
)
def test_sandboxed_driver_delegate_approval(
    auto_approve: str,
    target: str,
    decision: Any,
    refused: list[str],
) -> None:
    runtime = _ApprovalRuntime(_cfg(auto_approve=auto_approve), target)
    rejected: list[str] = []
    driver.drive(runtime, "run-1", timeout_s=1, approve="sandboxed", refused=rejected)
    assert runtime.approved == [("approval-1", decision)]
    assert rejected == refused


def test_runtime_returns_delegated_text_to_fake_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "faraday-home"))
    _plan_in_config_order(monkeypatch)
    monkeypatch.setattr(
        delegate.offload_mod,
        "run",
        lambda _cfg, _name, _prompt, *, cwd, **_kw: {
            "ok": True,
            "stdout": "delegated evidence",
            "reason": "",
        },
    )
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    cfg = _cfg()
    model = FakeModel(
        [
            ModelReply(
                tool_calls=[
                    {"name": "delegate", "arguments": {"prompt": "review this"}}
                ]
            ),
            ModelReply(text="I checked the delegated evidence."),
        ]
    )
    runtime = AgentRuntime(
        cfg,
        store=WorkbenchStore(tmp_path / "workbench.db"),
        model_factory=lambda _cfg, _agent: model,
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "budget.json",
    )
    started = runtime.start(RunRequest("delegate this", str(workspace)))
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        pending = runtime.inspect(started["run_id"])
        if pending["run"]["status"] == "awaiting_approval":
            approval = pending["approvals"][0]
            assert approval["kind"] == "delegate"
            runtime.approve(started["run_id"], approval["id"], True)
            break
        time.sleep(0.01)
    else:
        pytest.fail(f"run did not request delegate approval: {runtime.inspect(started['run_id'])}")

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        final = runtime.inspect(started["run_id"])
        if final["run"]["status"] in {"succeeded", "failed", "cancelled"}:
            break
        time.sleep(0.01)
    assert final["run"]["status"] == "succeeded"
    assert model.calls[-1]["messages"][-1]["content"] == "[answered by reader]\ndelegated evidence"


def test_a_build_delegation_is_also_checked_against_write_rules() -> None:
    """A deny rule for writes must stop a write-capable delegation, not only a network one."""
    from faraday_ops import session as session_mod
    from faraday_ops.workbench import delegate

    denying = session_mod.Session(mode="build", perms="yolo", deny=["write:opencode"])
    assert delegate.policy(denying, "build:opencode").allowed is False
    assert delegate.policy(denying, "build:copilot").allowed is True
    assert delegate.policy(denying, "ask:opencode").allowed is True  # answering is not writing


def test_the_preview_names_every_provider_the_prompt_may_go_to(tmp_path: Path) -> None:
    from faraday_ops import config as config_mod

    cfg = config_mod.load()
    preview = ToolRegistry().preview("delegate", {"prompt": "a question"}, _context(tmp_path, cfg))
    names = delegate.choose(cfg, [], None)[:3]
    assert len(names) >= 2 and all(name in preview.reason for name in names)


def test_everything_sent_along_fits_in_what_the_owner_is_shown() -> None:
    import inspect

    from faraday_ops.workbench import runtime

    shown = 16_000
    assert f"preview.diff[:{shown:_}]" in inspect.getsource(runtime.AgentRuntime._request_approval_now)
    assert 8000 + delegate.MAX_SKILL_TEXT + 500 < shown
