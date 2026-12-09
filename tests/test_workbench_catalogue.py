from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops.workbench import catalogue
from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest

from test_workbench_runtime import make_runtime, wait_for


def _cfg() -> dict:
    return {
        "workbench": {"runtime": {"provider": "ollama", "model": "qwen3:8b"}},
        "seats": {
            "chat_providers": {
                "claude": {
                    "provider": "anthropic",
                    "model": "claude-sonnet",
                    "api_key_env": "FARADAY_TEST_CLAUDE_KEY",
                }
            },
            "seats": {"builder": {"chat": ["chat:claude"]}},
        },
    }


def test_the_catalogue_groups_models_and_says_why_one_cannot_answer(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(catalogue, "local_tags", lambda cfg, timeout=1.5: ["qwen3:8b", "gemma4"])
    monkeypatch.setattr(catalogue, "resolve_api_key", lambda cfg, name: "")
    got = catalogue.catalogue(_cfg())
    by_id = {item["id"]: item for item in got["providers"]}
    assert by_id["ollama"]["available"] is True
    assert {model["model"] for model in by_id["ollama"]["models"]} == {"qwen3:8b", "gemma4"}
    assert by_id["anthropic"]["available"] is False
    assert "No API key" in by_id["anthropic"]["reason"]
    assert by_id["anthropic"]["models"][0]["seat"] == "builder"


def test_pinning_a_model_keeps_its_providers_settings(monkeypatch) -> None:
    monkeypatch.setattr(catalogue, "local_tags", lambda cfg, timeout=1.5: [])
    spec = catalogue.pin(_cfg(), "anthropic:claude-sonnet")
    assert spec is not None
    assert spec["provider"] == "anthropic"
    assert spec["model"] == "claude-sonnet"
    assert spec["api_key_env"] == "FARADAY_TEST_CLAUDE_KEY"
    assert "fallbacks" not in spec
    assert catalogue.pin(_cfg(), "nobody:model") is None
    assert catalogue.pin(_cfg(), "ollama") is None


def test_a_switched_off_provider_cannot_answer_a_run(tmp_path: Path) -> None:
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path, [ModelReply(text="never")], cfg=_cfg()
    )
    with pytest.raises(WorkbenchError) as error:
        runtime.start(
            RunRequest(
                "hello", str(workspace), route="auto", providers=("anthropic",)
            )
        )
    assert error.value.status == 400
    assert "switched off" in str(error.value)


def test_a_pinned_model_is_what_the_run_reports(tmp_path: Path) -> None:
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path, [ModelReply(text="done")], cfg=_cfg()
    )
    started = runtime.start(
        RunRequest("hello", str(workspace), model="ollama:gemma4")
    )
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    started_event = next(
        event for event in payload["events"] if event["kind"] == "run.started"
    )
    assert started_event["data"]["seat"] == "pinned"
    assert "pinned to ollama:gemma4" in started_event["data"]["reason"]


def test_a_private_run_refuses_a_hosted_pin(tmp_path: Path) -> None:
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path, [ModelReply(text="never")], cfg=_cfg()
    )
    with pytest.raises(WorkbenchError) as error:
        runtime.start(
            RunRequest(
                "hello", str(workspace), route="private", model="anthropic:claude-sonnet"
            )
        )
    assert error.value.status == 400
    assert error.value.code == "private_hosted_refused"


def test_local_tags_can_use_a_shared_lookup() -> None:
    cfg = {"models": {"local_ollama_host": "http://127.0.0.1:1"}}

    def installed(host):
        return {"b:1", "a:2"}

    result = catalogue.local_tags(cfg, installed=installed)
    assert result == ["a:2", "b:1"]

    def raises_os(host):
        raise OSError("nope")

    result2 = catalogue.local_tags(cfg, installed=raises_os)
    assert result2 == []


def test_local_tags_filters_embedding_only_models(monkeypatch) -> None:
    import io
    import json

    payload = {
        "models": [
            {"name": "qwen3:8b", "details": {"family": "qwen3"}, "capabilities": ["completion"]},
            {"name": "nomic-embed-text:latest", "details": {"family": "nomic-bert"}},
            {"name": "custom-embed:latest", "details": {"family": "llama"}, "capabilities": ["embedding"]},
            {"name": "dual-model:latest", "details": {"family": "llama"}, "capabilities": ["completion", "embedding"]},
            {"name": "mxbai-embed-large:latest", "details": {"family": "bert"}},
            {"name": "bge-m3:latest"},
        ]
    }

    class FakeResponse(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    monkeypatch.setattr(
        catalogue.urllib.request,
        "urlopen",
        lambda _url, timeout=1.0: FakeResponse(json.dumps(payload).encode("utf-8")),
    )
    cfg = {"models": {"local_ollama_host": "http://127.0.0.1:11434"}}
    assert catalogue.local_tags(cfg) == ["qwen3:8b", "dual-model:latest"]


def test_llama_cpp_seat_is_listed_as_local_and_pinnable(monkeypatch) -> None:
    monkeypatch.setattr(catalogue, "local_tags", lambda cfg, timeout=1.5: [])
    cfg = {
        "models": {"local_llama_host": "http://127.0.0.1:8080/v1"},
        "seats": {
            "chat_providers": {
                "local-builder": {"provider": "llama_cpp", "model": "qwen4:35b-a3b"},
            },
            "seats": {"builder": {"chat": ["chat:local-builder"]}},
        },
    }
    got = catalogue.catalogue(cfg, probe=False)
    by_id = {item["id"]: item for item in got["providers"]}
    llama = by_id["llama_cpp"]
    assert llama["hosted"] is False
    assert llama["available"] is True
    assert len(llama["models"]) == 1
    row = llama["models"][0]
    assert row["model"] == "qwen4:35b-a3b"
    assert row["hosted"] is False
    assert row["available"] is True

    spec = catalogue.pin(cfg, "llama_cpp:qwen4:35b-a3b")
    assert spec is not None
    assert spec["provider"] == "llama_cpp"
    assert spec["base_url"] == "http://127.0.0.1:8080/v1"
