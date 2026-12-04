"""A quota or gateway error before any text streams moves on to the next model."""
from __future__ import annotations

import io
import urllib.error

import pytest

from faraday_ops.workbench import model as model_mod
from faraday_ops.workbench.model import FallbackModel, ModelError, ModelReply, ModelUnavailable


def _http(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://api.example.com", code, "x", {}, io.BytesIO(b"slow down"))


@pytest.mark.parametrize("code", [429, 502, 503, 504])
def test_quota_and_gateway_errors_are_failover_eligible(code):
    error = model_mod._transport_error(_http(code), "the model endpoint")
    assert isinstance(error, ModelUnavailable)
    assert str(code) in str(error)


@pytest.mark.parametrize("code", [400, 401, 403, 404, 422])
def test_other_client_errors_stay_hard_errors(code):
    error = model_mod._transport_error(_http(code), "the model endpoint")
    assert isinstance(error, ModelError) and not isinstance(error, ModelUnavailable)


class _Scripted:
    def __init__(self, error=None, text="ok"):
        self.error, self.text, self.calls, self.model = error, text, 0, "m"

    def chat(self, messages, tools, **kwargs):
        self.calls += 1
        if self.error:
            raise self.error
        return ModelReply(self.text)


def test_a_429_on_the_first_model_falls_to_the_second():
    first = _Scripted(model_mod._transport_error(_http(429), "the model endpoint"))
    second = _Scripted(text="from the second")
    reply = FallbackModel([first, second]).chat([{"role": "user", "content": "hi"}], [])
    assert reply.text == "from the second"
    assert (first.calls, second.calls) == (1, 1)


def test_a_400_does_not_send_the_same_context_elsewhere():
    first = _Scripted(model_mod._transport_error(_http(400), "the model endpoint"))
    second = _Scripted()
    with pytest.raises(ModelError):
        FallbackModel([first, second]).chat([{"role": "user", "content": "hi"}], [])
    assert second.calls == 0


def test_all_models_unavailable_raises_model_unavailable_for_retry():
    first = _Scripted(model_mod._transport_error(_http(429), "the model endpoint"))
    second = _Scripted(model_mod._transport_error(_http(503), "the backup endpoint"))
    with pytest.raises(ModelUnavailable):
        FallbackModel([first, second]).chat([{"role": "user", "content": "hi"}], [])


def test_build_model_applies_effective_spec_to_ollama_fallback_host_check():
    cfg = {
        "models": {"local_ollama_host": "http://192.168.1.50:11434"},
        "workbench": {
            "runtime": {
                "provider": "ollama",
                "model": "primary-model",
                "host": "http://127.0.0.1:11434",
                "fallbacks": [{"provider": "ollama", "model": "remote-model"}],
            }
        },
    }
    model = model_mod.build_model(cfg, "builder")
    assert any("allow_hosted" in note for note in model.skipped_fallbacks)
    assert not hasattr(model, "models")
