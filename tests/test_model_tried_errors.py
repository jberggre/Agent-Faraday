"""A failed run names every model it tried or skipped, and a run that fell back names the one that answered.

Measured 2026-12-04: with the day's GPU minutes spent, the local seat model was refused, the run fell
over to a hosted model with a bad key, and only "refused the key" reached the owner.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from faraday_ops import budget
from faraday_ops.workbench.events import EventBus
from faraday_ops.workbench.model import (
    FakeModel,
    FallbackModel,
    ModelError,
    ModelReply,
    ModelUnavailable,
)
from faraday_ops.workbench.runtime import AgentRuntime, RunRequest
from faraday_ops.workbench.store import WorkbenchStore

KEY_ERROR = "the model endpoint refused the key (HTTP 401): API key not valid. Please pass a valid API key."


def _cfg(tmp_path: Path) -> dict[str, Any]:
    return {
        "data_dir": str(tmp_path / "data"),
        "daemon": {"gpu_minutes_per_day": 360},
        "workbench": {"runtime": {"provider": "ollama", "model": "gemma4:12b", "allow_hosted": True}},
        "seats": {
            "chat_providers": {
                "local-dispatcher": {
                    "provider": "ollama", "model": "gemma4:12b", "private_ok": True, "tools_measured": True,
                },
                "google-flash-lite": {
                    "provider": "openai",
                    "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
                    "model": "gemini-3.5-flash-lite",
                    "api_key_env": "GEMINI_API_KEY",
                    "free_tier": True,
                    "allow_hosted": True,
                    "private_ok": False,
                    "tools_measured": True,
                },
            },
            "seats": {
                "dispatcher": {"chat": ["chat:local-dispatcher", "chat:google-flash-lite"], "delegate": []},
            },
            "presets": {"auto": ["dispatcher"], "private": ["dispatcher"]},
        },
    }


class _Named:
    """A model with a name that either answers or raises."""

    def __init__(self, model: str, outcome: Any) -> None:
        self.model = model
        self.outcome = outcome

    def chat(self, messages, tools, *, on_delta=None, should_cancel=None) -> ModelReply:
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def _runtime(tmp_path: Path, monkeypatch, model_for) -> AgentRuntime:
    monkeypatch.setenv("GEMINI_API_KEY", "test-not-a-real-key")
    cfg = _cfg(tmp_path)
    budget_path = tmp_path / "budget.json"
    budget.save_state(
        cfg, {"day": budget.local_day(cfg), "minutes": 448.0, "extra_minutes": 0.0}, path=budget_path
    )
    store = WorkbenchStore(tmp_path / "wb.db")
    return AgentRuntime(
        cfg,
        store=store,
        bus=EventBus(store),
        model_factory=lambda run_cfg, _agent: model_for(run_cfg["workbench"]["runtime"]),
        gpu_sampler=lambda: budget.GpuSample(util_pct=20.0, temp_c=45.0, measured=True),
        budget_path=budget_path,
    )


def _finished(runtime: AgentRuntime, run_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        payload = runtime.inspect(run_id)
        if payload["run"]["status"] in {"succeeded", "failed", "cancelled"}:
            return payload
        time.sleep(0.02)
    raise AssertionError(f"run {run_id} did not finish: {runtime.inspect(run_id)}")


def test_gpu_cap_then_bad_key_names_both_reasons(tmp_path: Path, monkeypatch) -> None:
    runtime = _runtime(
        tmp_path, monkeypatch, lambda spec: _Named(str(spec.get("model")), ModelError(KEY_ERROR))
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    started = runtime.start(RunRequest("plan the week", str(ws), route="auto"))
    payload = _finished(runtime, started["run_id"])
    assert payload["run"]["status"] == "failed"
    failed = next(e for e in payload["events"] if e["kind"] == "run.failed")["data"]
    for shown in (failed["reason"], failed["text"]):
        assert "local gemma4:12b: GPU minutes for today are used up (448 of 360" in shown
        assert "faraday gpu extend" in shown
        assert "gemini-3.5-flash-lite: the model endpoint refused the key (HTTP 401)" in shown
        assert "test-not-a-real-key" not in shown


def test_a_long_service_message_does_not_hide_a_model(tmp_path: Path, monkeypatch) -> None:
    detail = "x" * 200
    runtime = _runtime(
        tmp_path,
        monkeypatch,
        lambda spec: FallbackModel([
            _Named(str(spec.get("model")), ModelUnavailable(f"the model endpoint has reached its limit for now (HTTP 429): {detail}")),
            _Named("second-hosted", ModelError(f"the model endpoint refused the key (HTTP 401): {detail}")),
        ]),
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    started = runtime.start(RunRequest("plan the week", str(ws), route="auto"))
    failed = next(
        e for e in _finished(runtime, started["run_id"])["events"] if e["kind"] == "run.failed"
    )["data"]
    assert "local gemma4:12b: GPU minutes" in failed["text"]
    assert "gemini-3.5-flash-lite: the model endpoint has reached its limit" in failed["text"]
    assert "second-hosted: the model endpoint refused the key" in failed["text"]


def test_fallback_that_answers_after_local_refusal_is_named(tmp_path: Path, monkeypatch) -> None:
    runtime = _runtime(
        tmp_path, monkeypatch, lambda spec: _Named(str(spec.get("model")), ModelReply(text="done"))
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    started = runtime.start(RunRequest("plan the week", str(ws), route="auto"))
    payload = _finished(runtime, started["run_id"])
    assert payload["run"]["status"] == "succeeded"
    done = next(e for e in payload["events"] if e["kind"] == "run.done")["data"]
    assert done["model"] == "gemini-3.5-flash-lite"
    assert any("local gemma4:12b: GPU minutes for today are used up" in note for note in done["passed_over"])


def test_fallback_model_keeps_earlier_reasons_when_a_later_model_refuses() -> None:
    chain = FallbackModel([
        _Named("gemma4:12b", ModelUnavailable("the local model is unreachable: connection refused")),
        _Named("gemini-3.5-flash-lite", ModelError(KEY_ERROR)),
    ])
    try:
        chain.chat([], [])
    except ModelUnavailable:
        raise AssertionError("a refused key is about the request; it must stay a plain ModelError") from None
    except ModelError as exc:
        text = str(exc)
        assert "gemma4:12b: the local model is unreachable" in text
        assert "gemini-3.5-flash-lite: the model endpoint refused the key" in text
        assert exc.attempts == [
            "gemma4:12b: the local model is unreachable: connection refused",
            f"gemini-3.5-flash-lite: {KEY_ERROR}",
        ]
    else:
        raise AssertionError("expected the chain to fail")


def test_fallback_model_records_which_model_answered() -> None:
    chain = FallbackModel([
        _Named("gemma4:12b", ModelUnavailable("unreachable")),
        _Named("gemini-3.5-flash-lite", ModelReply(text="hi")),
    ])
    assert chain.chat([], []).text == "hi"
    assert chain.answered_by == "gemini-3.5-flash-lite"
    single = FakeModel([ModelReply(text="x")])
    assert single.chat([], []).text == "x"
