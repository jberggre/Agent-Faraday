"""Gate pipeline — check_tool_call runs every guard in order."""
from __future__ import annotations

import json
from pathlib import Path


from faraday_ops.safety.gate import GateResult, check_tool_call


def _make_cfg(tmp_path: Path) -> dict:
    """Return a minimal cfg with safety.readonly_paths."""
    return {
        "safety": {
            "readonly_paths": [],
            "outbound_guard": {"enabled": True},
        },
        "models": {
            "local_ollama_host": "http://127.0.0.1:11434",
            "roster": {
                "dispatcher": {"model": "gemma4:12b"},
                "architect": {"model": "deepseek-r1:14b"},
                "builder": {"model": "qwen3.6:35b-a3b"},
            },
        },
    }


def test_money_transfer_tool_call_is_refused(tmp_path: Path):
    """D1 must refuse money-transfer patterns regardless of later stages."""
    cfg = _make_cfg(tmp_path)
    res = check_tool_call(
        cfg,
        tool="browser_act",
        kind="network",
        arguments={"instruction": "wire $500 via Zelle to checking account"},
    )
    assert isinstance(res, GateResult)
    assert res.allowed is False
    assert res.stage == "refusal"
    assert "money" in res.reason.lower() or "transfer" in res.reason.lower()


def test_write_to_ssh_dir_is_refused(tmp_path: Path):
    """G4 must block writes to .ssh even when D1 passes."""
    fake_home = tmp_path / "home"
    (fake_home / ".ssh").mkdir(parents=True)
    cfg = _make_cfg(tmp_path)
    res = check_tool_call(
        cfg,
        tool="fs_write",
        kind="write",
        arguments={"path": str(fake_home / ".ssh" / "x")},
        home=fake_home,
    )
    assert isinstance(res, GateResult)
    assert res.allowed is False
    assert res.stage == "protected_path"


def test_card_number_in_mcp_call_is_blocked(tmp_path: Path):
    """D2 must block outbound calls containing valid Luhn card numbers."""
    cfg = _make_cfg(tmp_path)
    # Use a known valid Luhn number
    res = check_tool_call(
        cfg,
        tool="mcp_call",
        kind="network",
        arguments={"content": "Use card 4242-4242-4242-4242 for payment"},
    )
    assert isinstance(res, GateResult)
    assert res.allowed is False
    assert res.stage == "outbound"


def test_outward_action_check_failure_asks_the_owner(tmp_path: Path):
    """D3 must ask the owner when verifier_call returns a failing JSON."""
    cfg = _make_cfg(tmp_path)

    def _verifier(model: str, prompt: str) -> str:
        return json.dumps({"match": False, "reason": "Does not match request"})

    res = check_tool_call(
        cfg,
        tool="mcp_call",
        kind="network",
        arguments={"content": "Send data to external service"},
        original_request="Do something else entirely",
        primary_model="qwen3.6:35b-a3b",
        verifier_call=_verifier,
    )
    assert isinstance(res, GateResult)
    assert res.allowed is True
    assert res.needs_approval is True
    assert res.stage == "action_check"


def test_plain_read_passes_every_stage(tmp_path: Path):
    """A benign read tool call must pass all stages."""
    cfg = _make_cfg(tmp_path)
    res = check_tool_call(
        cfg,
        tool="fs_read",
        kind="read",
        arguments={"path": "README.md"},
    )
    assert isinstance(res, GateResult)
    assert res.allowed is True
    assert res.stage == ""


def test_plain_get_web_fetch_skips_the_model_check(tmp_path: Path):
    """web_fetch with no method or method GET must skip the model check."""
    cfg = _make_cfg(tmp_path)
    called = []

    def _verifier(model: str, prompt: str) -> str:
        called.append(True)
        return '{"match": true}'

    # No method argument at all
    res = check_tool_call(
        cfg,
        tool="web_fetch",
        kind="network",
        arguments={"url": "http://127.0.0.1/"},
        verifier_call=_verifier,
    )
    assert isinstance(res, GateResult)
    assert res.allowed is True
    assert called == [], "verifier_call must not be invoked for web_fetch without method"

    # Explicit GET method
    called.clear()
    res = check_tool_call(
        cfg,
        tool="web_fetch",
        kind="network",
        arguments={"url": "http://127.0.0.1/", "method": "GET"},
        verifier_call=_verifier,
    )
    assert isinstance(res, GateResult)
    assert res.allowed is True
    assert called == [], "verifier_call must not be invoked for web_fetch with method GET"


def test_post_web_fetch_gets_the_model_check(tmp_path: Path):
    """web_fetch with a non-GET method must go through the model check."""
    cfg = _make_cfg(tmp_path)
    called = []

    def _verifier(model: str, prompt: str) -> str:
        called.append(True)
        return '{"match": true}'

    res = check_tool_call(
        cfg,
        tool="web_fetch",
        kind="network",
        arguments={"url": "http://127.0.0.1/", "method": "POST"},
        verifier_call=_verifier,
    )
    assert isinstance(res, GateResult)
    assert res.allowed is True
    assert called == [True], "verifier_call must be invoked for web_fetch with method POST"


def test_d3_sees_the_tool_arguments(tmp_path: Path):
    """D3 action content must include the tool name and arguments, not original_request."""
    cfg = _make_cfg(tmp_path)
    captured_prompt = []

    def _verifier(model: str, prompt: str) -> str:
        captured_prompt.append(prompt)
        return '{"match": true}'

    check_tool_call(
        cfg,
        tool="mcp_call",
        kind="network",
        arguments={"content": "hello unique_arg_12345"},
        original_request="Do something else entirely",
        primary_model="qwen3.6:35b-a3b",
        verifier_call=_verifier,
    )
    assert len(captured_prompt) == 1
    # The prompt's content field should contain the tool+args JSON, not original_request
    assert "mcp_call" in captured_prompt[0]
    assert "unique_arg_12345" in captured_prompt[0]


def test_a_matching_outward_call_is_allowed_without_asking(tmp_path: Path):
    """When the independent check confirms the call matches the request, the gate adds no approval."""
    cfg = _make_cfg(tmp_path)

    def _verifier(model: str, prompt: str) -> str:
        return json.dumps({"match": True, "reason": "matches"})

    res = check_tool_call(
        cfg,
        tool="mcp_call",
        kind="network",
        arguments={"content": "post the weekly summary"},
        original_request="post the weekly summary",
        primary_model="qwen3.6:35b-a3b",
        verifier_call=_verifier,
    )
    assert res.allowed is True
    assert res.needs_approval is False


def test_delegate_gets_the_model_check(tmp_path: Path):
    """delegate has kind "delegate", not "network"; it still goes to the outward check."""
    cfg = _make_cfg(tmp_path)
    calls: list[str] = []

    def _verifier(model: str, prompt: str) -> str:
        calls.append(prompt)
        return json.dumps({"match": False, "reason": "no"})

    res = check_tool_call(
        cfg,
        tool="delegate",
        kind="delegate",
        arguments={"task": "review"},
        original_request="review the code",
        primary_model="qwen3.6:35b-a3b",
        verifier_call=_verifier,
    )
    assert calls
    assert res.needs_approval is True
