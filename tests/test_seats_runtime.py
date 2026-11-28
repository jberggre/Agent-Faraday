"""Route selection in the run loop and the run.started badge fields."""
from __future__ import annotations

import time

import pytest

from faraday_ops import budget, sprint
from faraday_ops.workbench import runtime as runtime_mod
from faraday_ops.workbench.events import EventBus
from faraday_ops.workbench.model import FakeModel, ModelReply
from faraday_ops.workbench.runtime import AgentRuntime, RunRequest
from faraday_ops.workbench.store import WorkbenchStore


def _cfg(tmp_path, *, hosted=False):
    provider = {
        "provider": "openai", "base_url": "https://api.example.com/v1", "model": "cloud-1",
        "api_key_env": "FARADAY_TEST_KEY", "private_ok": False, "tools_measured": True,
    } if hosted else {
        "provider": "ollama", "model": "gemma4:12b", "private_ok": True,
        "tools_measured": True, "context_tokens": 32768, "think": False,
    }
    return {
        "data_dir": str(tmp_path / "data"),
        "workbench": {"runtime": {"provider": "ollama", "model": "old", "allow_hosted": True}},
        "spend": {"monthly_cap_usd": 10, "prices": {"cloud-1": {"input": 1, "output": 1}}},
        "seats": {
            "chat_providers": {"seat-model": provider},
            "seats": {"desk": {"chat": ["chat:seat-model"], "delegate": []}},
            "presets": {"auto": ["desk"], "deep": ["desk"], "fast": ["desk"],
                        "private": ["desk"]},
        },
    }


def _runtime(tmp_path, cfg, model, *, factory=None):
    store = WorkbenchStore(tmp_path / "wb.db")
    return AgentRuntime(
        cfg,
        store=store,
        bus=EventBus(store),
        model_factory=factory or (lambda _cfg, _agent: model),
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "budget.json",
    )


def _wait(runtime, run_id, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        row = runtime.store.run(run_id) or {}
        if row.get("status") in ("succeeded", "failed", "cancelled"):
            return row
        time.sleep(0.01)
    pytest.fail("run did not finish")


def test_run_request_reads_route_without_touching_mode():
    request = RunRequest.from_body({"prompt": "go", "workspace": "/w", "route": "deep",
                                    "mode": "plan"})
    assert request.route == "deep" and request.mode == "plan"
    assert RunRequest.from_body({"prompt": "go", "workspace": "/w", "route": "other"}).route == "auto"
    assert RunRequest.from_body({"prompt": "go", "workspace": "/w"}).route == "auto"


def test_run_started_reports_the_resolved_seat_and_provenance(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_TEST_KEY", "test-key")
    cfg = _cfg(tmp_path)
    runtime = _runtime(tmp_path, cfg, FakeModel([ModelReply(text="done")]))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    started = runtime.start(RunRequest("what is this", str(workspace), route="deep"))
    _wait(runtime, started["run_id"])
    events = runtime.events(started["run_id"])["events"]
    payload = next(item["data"] for item in events if item["kind"] == "run.started")
    assert payload["route"] == "deep"
    assert payload["seat"] == "desk"
    assert payload["provider"] == "ollama"
    assert payload["model"] == "gemma4:12b"
    assert payload["reason"].startswith("deep:")
    assert payload["private"] is False
    assert runtime.store.run(started["run_id"])["budget"]["route"] == "deep"


def test_the_resolved_model_numbers_reach_the_factory_and_the_context(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_TEST_KEY", "test-key")
    seen = {}

    def factory(cfg, agent):
        seen["section"] = dict(cfg["workbench"]["runtime"])
        seen["agent"] = agent
        return FakeModel([ModelReply(text="done")])

    runtime = _runtime(tmp_path, _cfg(tmp_path), None, factory=factory)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    started = runtime.start(RunRequest("x" * 200, str(workspace)))
    _wait(runtime, started["run_id"])
    assert seen["section"]["model"] == "gemma4:12b"
    assert seen["section"]["think"] is False
    assert seen["agent"] == "builder"
    event = next(item["data"] for item in runtime.events(started["run_id"])["events"]
                 if item["kind"] == "run.context")
    assert event["window_tokens"] == int(32768 * 0.6)


def test_a_hosted_only_seat_takes_no_gpu_lease_and_skips_the_preflight(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_TEST_KEY", "test-key")
    calls = []
    monkeypatch.setattr(sprint, "acquire", lambda *a, **k: calls.append("lease") or {})
    cfg = _cfg(tmp_path, hosted=True)
    seen = {}

    def factory(model_cfg, _agent):
        seen["model"] = model_cfg["workbench"]["runtime"]["model"]
        return FakeModel([ModelReply(text="done")])

    store = WorkbenchStore(tmp_path / "wb.db")
    runtime = AgentRuntime(
        cfg,
        store=store,
        bus=EventBus(store),
        model_factory=factory,
        gpu_sampler=lambda: pytest.fail("GPU preflight ran for a hosted seat"),
        budget_path=tmp_path / "budget.json",
    )
    workspace = tmp_path / "ws"
    workspace.mkdir()
    started = runtime.start(RunRequest("remote please", str(workspace)))
    _wait(runtime, started["run_id"])
    assert calls == []
    assert seen["model"] == "cloud-1"
    assert runtime._gpu_token is None
    started_event = next(item["data"] for item in runtime.events(started["run_id"])["events"]
                         if item["kind"] == "run.started")
    assert started_event["provider"] == "openai"
    assert started_event["model"] == "cloud-1"
    assert started_event["budget"]["gated"] is False


def test_runtime_module_uses_the_seats_resolver(tmp_path, monkeypatch):
    seen = {}
    real = runtime_mod.seats.resolve

    def resolve(cfg, **kwargs):
        seen.update(kwargs)
        return real(cfg, **kwargs)

    monkeypatch.setattr(runtime_mod.seats, "resolve", resolve)
    runtime = _runtime(tmp_path, _cfg(tmp_path), FakeModel([ModelReply(text="done")]))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    started = runtime.start(RunRequest("x" * 200, str(workspace), route="fast"))
    _wait(runtime, started["run_id"])
    assert seen["route"] == "fast" and seen["mode"] == "build"
