"""The runner talks to whichever backend a seat names, and says which one it used.

The shipped roster is Ollama; a machine that runs llama-server sets provider: llama_cpp on a
seat. These fixtures pin both, so the test does not depend on which config a machine has.
"""
from __future__ import annotations

from typing import Any

import pytest

from faraday_ops import config as config_mod
from faraday_ops import runner


@pytest.fixture()
def cfg() -> dict[str, Any]:
    return config_mod.load()


def with_seat(cfg: dict[str, Any], seat: str, **overrides: Any) -> dict[str, Any]:
    """cfg with one roster seat pinned, everything else as loaded."""
    roster = {**(cfg.get("models", {}).get("roster") or {})}
    roster[seat] = {**roster.get(seat, {}), **overrides}
    return {**cfg, "models": {**cfg.get("models", {}), "roster": roster}}


def capture(answer: str = "a decision"):
    calls: list[dict] = []

    def client(url, payload, timeout_s):
        calls.append({"url": url, "payload": payload, "timeout_s": timeout_s})
        return {"message": {"content": answer}}

    client.calls = calls
    return client


def test_the_brief_is_the_system_prompt_and_the_request_is_the_user_turn(cfg):
    client = capture()
    result = runner.run_agent(
        cfg, "architect", "design_review", "Should the HUD own the socket?", client=client
    )

    assert result["ok"] is True
    assert result["model"] == "deepseek-r1:14b"
    system, user = client.calls[0]["payload"]["messages"]
    assert system["role"] == "system"
    assert "Lead Architect" in system["content"]
    assert "design_review" in system["content"]
    assert user == {"role": "user", "content": "Should the HUD own the socket?"}


def test_the_architect_runs_at_its_own_measured_context(cfg):
    # The seat's own context wins over whatever the caller's session runs at, and the
    # backend it names decides the wire format.
    llamacpp = with_seat(cfg, "architect", provider="llama_cpp", context_tokens=32768, max_tokens=2048)
    client = capture()
    runner.run_agent(llamacpp, "architect", "design_review", "plan", client=client)
    call = client.calls[0]
    assert call["url"].endswith("/v1/chat/completions")
    assert call["payload"]["max_tokens"] == 2048

    ollama_cfg = with_seat(cfg, "architect", provider="ollama", context_tokens=16384)
    ollama_client = capture()
    runner.run_agent(ollama_cfg, "architect", "design_review", "plan", client=ollama_client)
    assert ollama_client.calls[0]["payload"]["options"]["num_ctx"] == 16384


def test_llama_cpp_provider_parses_openai_response_and_think(cfg):
    calls: list[dict] = []

    def openai_client(url, payload, timeout_s):
        calls.append({"url": url, "payload": payload, "timeout_s": timeout_s})
        return {
            "choices": [{"message": {"content": "```python\nx = 1\n```"}}],
            "usage": {"prompt_tokens": 42, "completion_tokens": 9},
        }

    result = runner.run_agent(
        with_seat(cfg, "builder", provider="llama_cpp"),
        "builder",
        "verified_artifact",
        "write x=1",
        client=openai_client,
        verify=lambda code, lang, model=None, task_id=None: {"verified": True, "artifact_sha256": "deadbeef"},
    )
    assert result["ok"] is True
    assert result["tokens"] == {"prompt": 42, "completion": 9}
    assert calls[0]["url"].endswith("/v1/chat/completions")
    assert calls[0]["payload"]["chat_template_kwargs"] == {"enable_thinking": False}
    assert calls[0]["payload"]["reasoning_effort"] == "none"


def test_architect_brief_includes_grounded_hardware_and_roster(cfg):
    client = capture()
    grounded = {
        **cfg,
        "system": {
            **cfg.get("system", {}),
            "hardware": {"gpu": "NVIDIA GeForce RTX 4070 Ti SUPER", "vram_gb": 16, "ram_gb": 31},
        },
    }
    runner.run_agent(grounded, "architect", "design_review", "review", client=client)
    system_prompt = client.calls[0]["payload"]["messages"][0]["content"]
    assert "Grounded Host & Roster Context" in system_prompt
    assert "RTX 4070 Ti SUPER" in system_prompt
    assert " (ollama" in system_prompt  # the shipped roster's backend, named in the brief


def test_an_unknown_task_is_refused_without_calling_a_model(cfg):
    client = capture()
    result = runner.run_agent(cfg, "architect", "deploy_everything", "do it", client=client)
    assert result["ok"] is False
    assert result["reason"] == "unknown_task"
    assert client.calls == []


def test_an_unknown_agent_is_refused(cfg):
    client = capture()
    result = runner.run_agent(cfg, "comptroller", "design_review", "plan", client=client)
    assert result["ok"] is False
    assert result["reason"] == "unknown_agent"
    assert client.calls == []


def test_a_sentinel_has_no_model_to_run(cfg):
    client = capture()
    result = runner.run_agent(cfg, "cluster_sentinel", "thermal_watch", "check", client=client)
    assert result["ok"] is False
    assert "deterministic" in result["reason"]
    assert client.calls == []


def test_an_empty_request_never_reaches_the_model(cfg):
    client = capture()
    result = runner.run_agent(cfg, "architect", "design_review", "   ", client=client)
    assert result["ok"] is False
    assert client.calls == []


def test_an_unreachable_model_is_reported_not_raised(cfg):
    def dead(url, payload, timeout_s):
        raise OSError("connection refused")

    result = runner.run_agent(cfg, "architect", "design_review", "plan", client=dead)
    assert result["ok"] is False
    assert "unreachable" in result["reason"]
    assert result["verified"] is None


def test_an_empty_answer_is_not_a_success(cfg):
    result = runner.run_agent(
        cfg, "architect", "design_review", "plan", client=capture(answer="   ")
    )
    assert result["ok"] is False
    assert result["text"] == ""


def test_an_ungated_answer_is_unverified(cfg):
    result = runner.run_agent(cfg, "architect", "design_review", "plan", client=capture())
    assert result["requires_verification"] is True
    assert result["verified"] is None
    assert result["gated"] is False


# --- the gate is the code path, not a paragraph in a skill -------------------

def gate_result(passed: bool, reason: str = "") -> runner.Verify:
    def check(code, language, model=None, task_id=None):
        check.calls.append(
            {"code": code, "language": language, "model": model, "task_id": task_id}
        )
        return {
            "verified": passed,
            "reason": reason,
            "diagnostics": "[ruff] FAIL: E999 SyntaxError",
            "artifact_sha256": "abc123",
        }

    check.calls = []
    return check


def test_a_task_that_owns_the_gate_has_its_artifact_checked(cfg):
    check = gate_result(True)
    answer = "Here it is.\n\n```python\nprint('hi')\n```\n"
    result = runner.run_agent(
        cfg, "builder", "verified_artifact", "write it", client=capture(answer), verify=check
    )

    assert result["ok"] is True
    assert result["gated"] is True
    assert result["verified"] is True
    assert result["requires_verification"] is False
    assert check.calls == [
        {
            "code": "print('hi')\n",
            "language": "python",
            "model": result["model"],
            "task_id": "verified_artifact",
        }
    ]


def test_a_rejected_artifact_is_not_delivered(cfg):
    result = runner.run_agent(
        cfg,
        "builder",
        "verified_artifact",
        "write it",
        client=capture("```python\nbroken(\n```\n"),
        verify=gate_result(False, reason="checks_failed"),
    )

    assert result["ok"] is False
    assert result["verified"] is False
    assert "rejected" in result["reason"]
    assert result["artifacts"][0]["diagnostics"]


def test_an_answer_with_no_artifact_cannot_pass_the_gate(cfg):
    check = gate_result(True)
    result = runner.run_agent(
        cfg,
        "builder",
        "verified_artifact",
        "write it",
        client=capture("I would write a script that prints hi."),
        verify=check,
    )

    assert result["ok"] is False
    assert result["verified"] is False
    assert "no fenced artifact" in result["reason"]
    assert check.calls == []


def test_a_conversational_task_needs_no_artifact(cfg):
    check = gate_result(True)
    result = runner.run_agent(
        cfg,
        "dispatcher",
        "route_request",
        "how is the shop?",
        client=capture("Two orders are open, both already on the printer."),
        verify=check,
    )

    assert result["ok"] is True
    assert result["verified"] is True
    assert result["artifact_required"] is False
    assert result["artifacts"] == []
    assert "does not require" in result["reason"]
    assert check.calls == []


def test_a_conversational_task_still_gates_what_it_does_return(cfg):
    check = gate_result(False, reason="checks_failed")
    result = runner.run_agent(
        cfg,
        "dispatcher",
        "route_request",
        "settle this",
        client=capture("```python\nbroken(\n```\n"),
        verify=check,
    )

    assert result["ok"] is False
    assert result["verified"] is False
    assert check.calls


def test_an_untagged_fence_is_not_guessed(cfg):
    check = gate_result(True)
    runner.run_agent(
        cfg,
        "builder",
        "verified_artifact",
        "write it",
        client=capture("```\nrm -rf /\n```\n"),
        verify=check,
    )
    assert check.calls[0]["language"] == ""


def test_a_fence_tag_is_translated_to_a_gate_language(cfg):
    check = gate_result(True)
    runner.run_agent(
        cfg,
        "builder",
        "verified_artifact",
        "model it",
        client=capture("```py\nprint('hi')\n```\n"),
        verify=check,
    )
    assert check.calls[0]["language"] == "python"


def sequence(*verdicts: bool):
    given = list(verdicts)

    def check(code, language, model=None, task_id=None):
        check.calls.append(code)
        return {
            "verified": given.pop(0) if given else False,
            "reason": "" if given else "checks_failed",
            "diagnostics": "[ruff] FAIL: E999",
            "artifact_sha256": "abc",
        }

    check.calls = []
    return check


def test_a_rejected_artifact_gets_another_turn(cfg):
    answers = ["```python\nbroken(\n```\n", "```python\nprint('ok')\n```\n"]
    messages: list[list[dict]] = []

    def client(url, payload, timeout_s):
        messages.append(list(payload["messages"]))
        return {"message": {"content": answers[len(messages) - 1]}}

    result = runner.run_agent(
        cfg, "builder", "verified_artifact", "write it", client=client, verify=sequence(False, True)
    )

    assert result["ok"] is True
    assert result["verified"] is True
    assert [entry["verified"] for entry in result["attempts"]] == [False, True]
    assert len(messages) == 2
    feedback = messages[1][-1]
    assert feedback["role"] == "user"
    assert "verifier_gate rejected" in feedback["content"]
    assert "E999" in feedback["content"]


def test_retries_stop_at_the_roster_limit(cfg):
    client = capture("```python\nbroken(\n```\n")
    result = runner.run_agent(
        cfg, "builder", "verified_artifact", "write it", client=client, verify=sequence(False, False, False)
    )

    assert result["ok"] is False
    assert result["verified"] is False
    assert len(client.calls) == 3          # builder max_attempts
    assert len(result["attempts"]) == 3


def test_an_ungated_task_is_never_retried(cfg):
    client = capture()
    result = runner.run_agent(cfg, "architect", "design_review", "plan", client=client)
    assert len(client.calls) == 1
    assert result["attempts"] == []


