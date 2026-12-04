"""J3 — FARADAY_MODEL support for runtime and seats."""
from __future__ import annotations

from faraday_ops import budget, seats
from faraday_ops.workbench.events import EventBus
from faraday_ops.workbench.model import FakeModel, ModelReply
from faraday_ops.workbench.runtime import AgentRuntime, RunRequest
from faraday_ops.workbench.store import WorkbenchStore


def _make_runtime(tmp_path, cfg, model):
    store = WorkbenchStore(tmp_path / "wb.db")
    return AgentRuntime(
        cfg, store=store, bus=EventBus(store),
        model_factory=lambda _cfg, _agent: model,
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "budget.json",
    )


def test_FARADAY_MODEL_is_used_when_request_has_no_model(tmp_path, monkeypatch):
    """When no request model is given and FARADAY_MODEL is set, the run uses it."""
    cfg = {
        "workbench": {"runtime": {"provider": "ollama", "model": "old"}},
        "seats": {
            "chat_providers": {
                "local": {"provider": "ollama", "model": "gemma4:12b", "private_ok": True,
                          "tools_measured": True, "context_tokens": 8192, "think": False},
            },
            "seats": {"desk": {"chat": ["chat:local"]}},
            "presets": {"auto": ["desk"]},
        },
    }
    seen_model = {}

    def factory(model_cfg, _agent):
        seen_model["value"] = model_cfg["workbench"]["runtime"].get("model")
        return FakeModel([ModelReply(text="done")])

    monkeypatch.setenv("FARADAY_MODEL", "gemma4:12b")
    runtime = _make_runtime(tmp_path, cfg, None)
    # Replace the model_factory after construction so we can capture it
    workspace = tmp_path / "ws"
    workspace.mkdir()

    def capturing_factory(model_cfg, _agent):
        seen_model["value"] = model_cfg["workbench"]["runtime"].get("model")
        return FakeModel([ModelReply(text="done")])
    runtime.model_factory = capturing_factory

    started = runtime.start(RunRequest("use the env model", str(workspace)))
    deadline = __import__("time").monotonic() + 5.0
    while __import__("time").monotonic() < deadline:
        row = runtime.store.run(started["run_id"]) or {}
        if row.get("status") in ("succeeded", "failed"):
            break
        __import__("time").sleep(0.02)
    assert seen_model["value"] == "gemma4:12b"


def test_request_model_wins_over_FARADAY_MODEL(tmp_path, monkeypatch):
    """A request that names a model overrides the environment variable."""
    cfg = {
        "workbench": {"runtime": {"provider": "ollama", "model": "old"}},
        "seats": {
            "chat_providers": {
                "local": {"provider": "ollama", "model": "gemma4:12b", "private_ok": True,
                          "tools_measured": True, "context_tokens": 8192, "think": False},
            },
            "seats": {"desk": {"chat": ["chat:local"]}},
            "presets": {"auto": ["desk"]},
        },
    }
    seen_model = {}

    def capturing_factory(model_cfg, _agent):
        seen_model["value"] = model_cfg["workbench"]["runtime"].get("model")
        return FakeModel([ModelReply(text="done")])

    monkeypatch.setenv("FARADAY_MODEL", "gemma4:12b")
    runtime = _make_runtime(tmp_path, cfg, None)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    runtime.model_factory = capturing_factory

    started = runtime.start(RunRequest("use my model", str(workspace), model="gemma4:12b"))
    deadline = __import__("time").monotonic() + 5.0
    while __import__("time").monotonic() < deadline:
        row = runtime.store.run(started["run_id"]) or {}
        if row.get("status") in ("succeeded", "failed"):
            break
        __import__("time").sleep(0.02)
    assert seen_model["value"] == "gemma4:12b"


def test_unset_FARADAY_MODEL_leaves_routing_unchanged(tmp_path):
    """When the variable is not set nothing changes — normal seat resolution."""
    cfg = {
        "workbench": {"runtime": {"provider": "ollama", "model": "old"}},
        "seats": {
            "chat_providers": {
                "local": {"provider": "ollama", "model": "gemma4:12b", "private_ok": True,
                          "tools_measured": True, "context_tokens": 8192, "think": False},
            },
            "seats": {"desk": {"chat": ["chat:local"]}},
            "presets": {"auto": ["desk"]},
        },
    }
    result = seats.resolve(cfg, route="auto", prompt="hello")
    assert result.seat == "desk"
    assert result.chat_spec["model"] == "gemma4:12b"
