"""Fixes from Antigravity's review of the seats backend (2026-11-28)."""
from __future__ import annotations

import threading
import time

import pytest

from faraday_ops import budget, seats, session
from faraday_ops.workbench import model as model_mod
from faraday_ops.workbench.events import EventBus
from faraday_ops.workbench.model import FakeModel, ModelReply
from faraday_ops.workbench.runtime import AgentRuntime, RunRequest
from faraday_ops.workbench.store import WorkbenchStore
from faraday_ops.workbench.tools import ToolContext, ToolRegistry


def _seats_cfg(tmp_path, **chat):
    local = {"provider": "ollama", "model": "gemma4:12b", "tools_measured": True, **chat}
    return {
        "data_dir": str(tmp_path / "d"),
        "workbench": {"runtime": {"provider": "ollama", "model": "old"}},
        "seats": {
            "private_keywords": ["top secret", "confidential", "straße"],
            "chat_providers": {"local": local},
            "seats": {"desk": {"chat": ["chat:local"]}},
            "presets": {"auto": ["desk"], "private": ["desk"]},
        },
    }


# 1. a remote local_ollama_host is a remote machine
def test_an_ollama_spec_with_no_host_inherits_models_local_ollama_host():
    cfg = {"models": {"local_ollama_host": "https://ollama.example.com"}}
    spec = model_mod.effective_spec(cfg, {"provider": "ollama", "model": "m"})
    assert model_mod._is_hosted(spec)
    assert not model_mod._is_hosted(model_mod.effective_spec({}, {"provider": "ollama"}))


def test_a_private_run_skips_a_chat_provider_on_a_remote_ollama_host(tmp_path):
    cfg = _seats_cfg(tmp_path)
    cfg["models"] = {"local_ollama_host": "https://ollama.example.com"}
    cfg["workbench"]["runtime"]["allow_hosted"] = True
    result = seats.resolve(cfg, route="private", prompt="x")
    assert any("private" in item or "hosted" in item for item in result.skipped)


# 2. shell tools in a private run need a sandbox
@pytest.mark.parametrize("name,args", [
    ("shell_run", {"argv": ["curl", "https://x.example"]}),
    ("proc_start", {"argv": ["curl", "https://x.example"]}),
    ("test_run", {"argv": ["pytest"]}),
])
def test_private_shell_tools_are_refused_when_there_is_no_sandbox(tmp_path, name, args):
    ctx = ToolContext(tmp_path, session.Session(perms="manual"), cfg={}, private=True, sandbox="off")
    result = ToolRegistry().call(name, args, ctx)
    assert not result.ok and "private" in (result.error or "")


# 3. private_ok false counts on a loopback endpoint too
def test_private_ok_false_is_honoured_even_on_a_loopback_url(tmp_path):
    cfg = _seats_cfg(tmp_path, private_ok=False)
    result = seats.resolve(cfg, route="private", prompt="x")
    assert any("private_ok" in item for item in result.skipped)


# 5. keywords match through case, spacing, ligatures and zero-width characters
@pytest.mark.parametrize("prompt", [
    "TOP SECRET plan", "top\nsecret plan", "top  secret", "conﬁdential", "top​secret", "STRASSE", "Strasse",
])
def test_private_keywords_survive_formatting_tricks(tmp_path, prompt):
    assert seats.resolve(_seats_cfg(tmp_path), route="auto", prompt=prompt).private is True


def test_an_ordinary_prompt_is_not_private(tmp_path):
    assert seats.resolve(_seats_cfg(tmp_path), route="auto", prompt="fix the button").private is False


# 4/6/7/8 runtime
def _runtime(tmp_path, cfg, model=None):
    store = WorkbenchStore(tmp_path / "wb.db")
    return AgentRuntime(
        cfg, store=store, bus=EventBus(store),
        model_factory=lambda _c, _a: model or FakeModel([ModelReply(text="done")]),
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "budget.json",
    )


def _wait(runtime, run_id):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if (runtime.store.run(run_id) or {}).get("status") in ("succeeded", "failed", "cancelled"):
            return
        time.sleep(0.01)
    pytest.fail("did not finish")


def _started(runtime, run_id):
    return next(e["data"] for e in runtime.events(run_id)["events"] if e["kind"] == "run.started")


def test_an_earlier_run_whose_prompt_was_sensitive_locks_the_session_even_without_a_private_flag(tmp_path):
    cfg = _seats_cfg(tmp_path)
    runtime = _runtime(tmp_path, cfg)
    ws = tmp_path / "ws"
    ws.mkdir()
    first = runtime.start(RunRequest("this is confidential", str(ws)))
    _wait(runtime, first["run_id"])
    with runtime.store.transaction() as connection:  # a legacy row with no private marker
        connection.execute("UPDATE runs SET budget = '{}' WHERE id = ?", (first["run_id"],))
    second = runtime.start(RunRequest("summarize", str(ws), session_id=first["session_id"], route="fast"))
    _wait(runtime, second["run_id"])
    assert _started(runtime, second["run_id"])["private"] is True


def test_two_starts_racing_on_one_session_cannot_split_private_and_hosted(tmp_path, monkeypatch):
    cfg = _seats_cfg(tmp_path)
    runtime = _runtime(tmp_path, cfg)
    ws1, ws2 = tmp_path / "w1", tmp_path / "w2"
    ws1.mkdir()
    ws2.mkdir()
    seed = runtime.start(RunRequest("seed", str(ws1)))
    _wait(runtime, seed["run_id"])
    sid = seed["session_id"]
    real = seats.resolve
    gate = threading.Event()
    seen: list[bool] = []

    def slow(*args, **kwargs):
        if kwargs.get("route") == "private":
            gate.wait(1.0)  # the private start is held between reading the session and recording it
        result = real(*args, **kwargs)
        seen.append(result.private)
        return result

    monkeypatch.setattr(seats, "resolve", slow)
    results = {}
    refused: list[str] = []

    def go(name, ws, route):
        try:
            results[name] = runtime.start(RunRequest(name, str(ws), session_id=sid, route=route))
        except Exception as exc:  # noqa: BLE001 - a second local run is refused by the GPU lease, which is fine
            refused.append(str(exc))

    a = threading.Thread(target=go, args=("private-one", ws1, "private"))
    a.start()
    time.sleep(0.1)
    b = threading.Thread(target=go, args=("fast-one", ws2, "fast"))
    b.start()
    time.sleep(0.2)
    gate.set()
    a.join(5)
    b.join(5)
    for run in results.values():
        _wait(runtime, run["run_id"])
    assert results  # at least the first start ran
    assert all(_started(runtime, run["run_id"])["private"] for run in results.values())


def test_a_bad_route_is_logged_as_the_clamped_one(tmp_path):
    runtime = _runtime(tmp_path, _seats_cfg(tmp_path))
    ws = tmp_path / "ws"
    ws.mkdir()
    run = runtime.start(RunRequest("hi", str(ws), route="bad\nlog"))
    _wait(runtime, run["run_id"])
    assert _started(runtime, run["run_id"])["route"] == "auto"
    assert "bad" not in str(runtime.store.run(run["run_id"]).get("budget"))


def test_a_hosted_runtime_model_with_no_seats_config_still_takes_the_gpu_preflight(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_TEST_KEY", "k")
    cfg = {
        "data_dir": str(tmp_path / "d"),
        "workbench": {"runtime": {"provider": "openai", "base_url": "https://api.example.com/v1",
                                  "model": "m", "api_key_env": "FARADAY_TEST_KEY", "allow_hosted": True}},
        "spend": {"monthly_cap_usd": 5, "prices": {"m": {"input": 1, "output": 1}}},
    }
    runtime = _runtime(tmp_path, cfg)
    ws = tmp_path / "ws"
    ws.mkdir()
    called = []
    real = runtime._preflight_budget
    monkeypatch.setattr(runtime, "_preflight_budget", lambda: called.append(1) or real())
    run = runtime.start(RunRequest("hi", str(ws)))
    _wait(runtime, run["run_id"])
    assert called == [1]
