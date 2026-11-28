"""A hosted OpenAI-compatible provider spends through the same ledger as the Anthropic one."""
from __future__ import annotations

import json

import pytest

from faraday_ops.workbench import model as model_mod
from faraday_ops.workbench.model import ModelError, _one
from faraday_ops.workbench.spend import SpendLedger


class _Stream:
    def __init__(self, lines):
        self.lines = lines

    def __enter__(self):
        return iter(self.lines)

    def __exit__(self, *exc):
        return False


def _sse(usage=True):
    packets = [{"choices": [{"delta": {"content": "hello"}}]}]
    if usage:
        packets.append({"choices": [], "usage": {"prompt_tokens": 1_000_000, "completion_tokens": 0}})
    return [f"data: {json.dumps(p)}\n".encode() for p in packets] + [b"data: [DONE]\n"]


def _cfg(tmp_path, **spend):
    return {"data_dir": str(tmp_path / "d"), "workbench": {"runtime": {}}, "spend": spend}


def _hosted(cfg, tmp_path):
    spec = {"provider": "openai", "base_url": "https://openrouter.ai/api/v1", "model": "x/y"}
    model = _one(cfg, "builder", spec)
    model.ledger = SpendLedger(cfg, tmp_path / "spend.db")
    return model


def test_a_hosted_openai_call_is_refused_until_a_cap_and_price_are_set(tmp_path, monkeypatch):
    monkeypatch.setattr(model_mod.urllib.request, "urlopen", lambda *a, **k: pytest.fail("called the network"))
    with pytest.raises(ModelError, match="hosted models are off"):
        _hosted(_cfg(tmp_path), tmp_path).chat([{"role": "user", "content": "hi"}], [])


def test_a_local_openai_compatible_server_is_not_charged(tmp_path, monkeypatch):
    monkeypatch.setattr(model_mod.urllib.request, "urlopen", lambda *a, **k: _Stream(_sse()))
    local = _one(
        _cfg(tmp_path),
        "builder",
        {"provider": "openai", "base_url": "http://127.0.0.1:8080/v1", "model": "m"},
    )
    assert local.ledger is None
    assert local.chat([{"role": "user", "content": "hi"}], []).text == "hello"


def test_usage_is_recorded_and_the_cap_then_stops_the_next_call(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, monthly_cap_usd=2, prices={"x/y": {"input": 3, "output": 15}})
    model = _hosted(cfg, tmp_path)
    monkeypatch.setattr(model_mod.urllib.request, "urlopen", lambda *a, **k: _Stream(_sse()))
    model.chat([{"role": "user", "content": "hi"}], [])
    assert model.ledger.month_total() == pytest.approx(3.0)
    with pytest.raises(ModelError, match="monthly cap reached"):
        model.chat([{"role": "user", "content": "again"}], [])


def test_a_reply_with_no_usage_is_still_charged_by_estimate(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, monthly_cap_usd=50, prices={"x/y": {"input": 3, "output": 15}})
    model = _hosted(cfg, tmp_path)
    monkeypatch.setattr(model_mod.urllib.request, "urlopen", lambda *a, **k: _Stream(_sse(usage=False)))
    model.chat([{"role": "user", "content": "a" * 3000}], [])
    assert model.ledger.month_total() > 0
