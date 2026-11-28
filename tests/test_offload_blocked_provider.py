"""A provider whose terms forbid being driven by another program is never launched."""

from __future__ import annotations

from faraday_ops import offload


def _cfg(tmp_path, blocked=None):
    spec = {
        "name": "tty-only",
        "mode": "batch",
        "command": ["assistant", "{prompt}"],
        "family": "tty-only",
        "capabilities": ["code", "text"],
    }
    if blocked:
        spec["blocked_reason"] = blocked
    return {
        "data_dir": str(tmp_path / "d"),
        "offload": {"enabled": True, "chain": ["tty-only"], "providers": [spec], "cwd_roots": [str(tmp_path)]},
    }


def test_a_blocked_provider_reports_its_reason_and_never_spawns(tmp_path, monkeypatch):
    spawned: list = []
    monkeypatch.setattr(offload.subprocess, "Popen", lambda *a, **k: spawned.append(a))
    monkeypatch.setattr(offload.subprocess, "run", lambda *a, **k: spawned.append(a))
    cfg = _cfg(tmp_path, blocked="its terms allow only a person at a terminal")

    result = offload._run_one(cfg, "tty-only", "hello", cwd=str(tmp_path), log_dir=tmp_path / "logs")

    assert result["ok"] is False
    assert result["ran"] is False
    assert "terms" in result["reason"]
    assert spawned == []
    assert offload.providers(cfg)["tty-only"].blocked_reason.startswith("its terms")


def test_an_ordinary_provider_has_no_block(tmp_path):
    assert offload.providers(_cfg(tmp_path))["tty-only"].blocked_reason == ""


def test_a_blocked_provider_is_dropped_from_the_chain_walk(tmp_path, monkeypatch):
    spawned: list = []
    monkeypatch.setattr(offload.subprocess, "Popen", lambda *a, **k: spawned.append(a))
    cfg = _cfg(tmp_path, blocked="terms")
    result = offload.run_chain(cfg, "hello", cwd=str(tmp_path), log_dir=tmp_path / "logs")
    assert result["ok"] is False
    assert spawned == []
