"""A live GPU lease held by another process must stop prepare_provider_vram evicting."""
from __future__ import annotations

import os

from faraday_ops import gpu, sprint


def _cfg(tmp_path) -> dict:
    return {
        "daemon": {"lease_file": str(tmp_path / "gpu.lease")},
        "models": {
            "local_ollama_host": "http://127.0.0.1:11434",
            "local_llama_host": "http://127.0.0.1:8080/v1",
        },
    }


def _fakes(state: dict, posts: list):
    def fake_get(url: str, timeout: float) -> dict:
        if url.endswith("/api/ps"):
            return {"models": [{"name": m} for m in state["ollama"]]}
        if url.endswith("/running"):
            return {"running": [{"model": m, "state": "ready"} for m in state["llama"]]}
        raise AssertionError(f"unexpected GET {url}")

    def fake_post(url: str, payload: dict, timeout: float) -> dict:
        posts.append((url, payload))
        if url.endswith("/api/generate") and payload.get("keep_alive") == 0:
            state["ollama"] = [m for m in state["ollama"] if m != payload.get("model")]
        elif url.endswith("/api/models/unload"):
            state["llama"] = []
        return {}

    return fake_get, fake_post


def test_an_ollama_call_does_not_evict_llama_swap_while_another_process_holds_the_lease(tmp_path) -> None:
    cfg = _cfg(tmp_path)
    taken = sprint.acquire(sprint.lease_path(cfg), "interactive", ttl_s=600, pid=os.getpid() + 100000)
    assert taken["ok"]

    state = {"ollama": [], "llama": ["qwen4:35b-a3b"]}
    posts: list = []
    fake_get, fake_post = _fakes(state, posts)

    result = gpu.prepare_provider_vram(cfg, "ollama", getter=fake_get, poster=fake_post)

    assert result == []
    assert not any(url.endswith("/api/models/unload") for url, _ in posts)


def test_a_llama_cpp_call_does_not_evict_ollama_while_another_process_holds_the_lease(tmp_path) -> None:
    cfg = _cfg(tmp_path)
    taken = sprint.acquire(sprint.lease_path(cfg), "interactive", ttl_s=600, pid=os.getpid() + 100000)
    assert taken["ok"]

    state = {"ollama": ["gemma4:12b"], "llama": []}
    posts: list = []
    fake_get, fake_post = _fakes(state, posts)

    result = gpu.prepare_provider_vram(cfg, "llama_cpp", getter=fake_get, poster=fake_post)

    assert result == []
    assert not any(url.endswith("/api/generate") and payload.get("keep_alive") == 0 for url, payload in posts)


def test_the_lease_holders_own_process_still_evicts(tmp_path) -> None:
    cfg = _cfg(tmp_path)
    taken = sprint.acquire(sprint.lease_path(cfg), "interactive", ttl_s=600, pid=os.getpid())
    assert taken["ok"]

    state = {"ollama": [], "llama": ["qwen4:35b-a3b"]}
    posts: list = []
    fake_get, fake_post = _fakes(state, posts)

    result = gpu.prepare_provider_vram(cfg, "ollama", getter=fake_get, poster=fake_post)

    assert result == ["qwen4:35b-a3b"]
    assert any(url.endswith("/api/models/unload") for url, _ in posts)


def test_an_expired_lease_does_not_block_eviction(tmp_path) -> None:
    cfg = _cfg(tmp_path)
    from datetime import UTC, datetime, timedelta

    expired = {
        "owner": "interactive",
        "pid": os.getpid() + 100000,
        "expires": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
    }
    sprint.write_lease(sprint.lease_path(cfg), expired)

    state = {"ollama": [], "llama": ["qwen4:35b-a3b"]}
    posts: list = []
    fake_get, fake_post = _fakes(state, posts)

    result = gpu.prepare_provider_vram(cfg, "ollama", getter=fake_get, poster=fake_post)

    assert result == ["qwen4:35b-a3b"]
    assert any(url.endswith("/api/models/unload") for url, _ in posts)


def test_no_lease_evicts_as_before(tmp_path) -> None:
    cfg = _cfg(tmp_path)

    state = {"ollama": [], "llama": ["qwen4:35b-a3b"]}
    posts: list = []
    fake_get, fake_post = _fakes(state, posts)

    result = gpu.prepare_provider_vram(cfg, "ollama", getter=fake_get, poster=fake_post)

    assert result == ["qwen4:35b-a3b"]
    assert any(url.endswith("/api/models/unload") for url, _ in posts)