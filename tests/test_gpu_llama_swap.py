"""Hermetic tests for cross-engine Ollama <-> llama-swap VRAM handoff and health checks."""
from __future__ import annotations

from typing import Any

from faraday_ops import doctor, gpu


def test_prepare_provider_vram_is_noop_when_unconfigured() -> None:
    assert gpu.llama_swap_root({}) == ""
    assert gpu.prepare_provider_vram({}, "llama_cpp") == []
    assert gpu.prepare_provider_vram({}, "ollama") == []


def test_prepare_provider_vram_swaps_between_ollama_and_llama_swap() -> None:
    cfg = {
        "models": {
            "local_ollama_host": "http://127.0.0.1:11434",
            "local_llama_host": "http://127.0.0.1:8080/v1",
        }
    }
    state = {"ollama": ["gemma4:12b"], "llama": []}
    posts: list[tuple[str, dict[str, Any]]] = []

    def fake_get(url: str, timeout: float) -> dict[str, Any]:
        if url.endswith("/api/ps"):
            return {"models": [{"name": m} for m in state["ollama"]]}
        if url.endswith("/running"):
            return {"running": [{"model": m, "state": "ready"} for m in state["llama"]]}
        raise AssertionError(f"unexpected GET {url}")

    def fake_post(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        posts.append((url, payload))
        if url.endswith("/api/generate") and payload.get("keep_alive") == 0:
            state["ollama"] = [m for m in state["ollama"] if m != payload.get("model")]
        elif url.endswith("/api/models/unload"):
            state["llama"] = []
        return {}

    unloaded = gpu.prepare_provider_vram(cfg, "llama_cpp", getter=fake_get, poster=fake_post)
    assert unloaded == ["gemma4:12b"]
    assert state["ollama"] == []

    state["llama"] = ["qwen4:35b-a3b"]
    unloaded_llama = gpu.prepare_provider_vram(cfg, "ollama", getter=fake_get, poster=fake_post)
    assert unloaded_llama == ["qwen4:35b-a3b"]
    assert state["llama"] == []
    assert any(url == "http://127.0.0.1:8080/api/models/unload" for url, _ in posts)


def test_doctor_check_llama_cpp(monkeypatch: Any) -> None:
    ok, detail = doctor.check_llama_cpp({})
    assert ok is True
    assert "not configured" in detail

    class _Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(doctor.urllib.request, "urlopen", lambda *a, **k: _Resp())
    ok2, detail2 = doctor.check_llama_cpp({"models": {"local_llama_host": "http://127.0.0.1:8080/v1"}})
    assert ok2 is True
    assert "http://127.0.0.1:8080" in detail2

    class _BadStatus:
        status = 503

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(doctor.urllib.request, "urlopen", lambda *a, **k: _BadStatus())
    ok3, detail3 = doctor.check_llama_cpp({"models": {"local_llama_host": "http://127.0.0.1:8080/v1"}})
    assert ok3 is False
    assert "HTTP 503" in detail3


def test_gpu_acquire_evicts_and_records_llama_swap_models(tmp_path: Any) -> None:
    cfg = {
        "daemon": {"lease_file": str(tmp_path / "gpu.lease")},
        "gpu": {"guard_mb": 12800, "settle_s": 0.0},
        "models": {"local_ollama_host": "http://127.0.0.1:11434", "local_llama_host": "http://127.0.0.1:8080/v1"},
    }
    state = {"llama": ["qwen4:35b-a3b"]}
    readings = iter(["16376, 14500, 1876, 45", "16376, 510, 15866, 40"])

    class _Smi:
        def __init__(self, out: str) -> None:
            self.returncode = 0
            self.stdout = out
            self.stderr = ""

    def fake_get(url: str, timeout: float) -> dict[str, Any]:
        if url.endswith("/api/ps"):
            return {"models": []}
        if url.endswith("/running"):
            return {"running": [{"model": m} for m in state["llama"]]}
        return {}

    def fake_post(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        if url.endswith("/api/models/unload"):
            state["llama"] = []
        return {}

    session = gpu.acquire(
        cfg,
        "test-owner",
        need_mb=4096,
        smi_runner=lambda _argv: _Smi(next(readings)),
        getter=fake_get,
        poster=fake_post,
        settle_s=0.0,
    )
    assert session.unloaded == ("qwen4:35b-a3b",)
    assert session.resident_before == ()
    rel = session.release()
    assert rel["ok"] is True
    assert rel["restored"] == []

