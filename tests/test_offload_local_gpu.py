"""A provider that runs a model on this machine's GPU takes the GPU lease, whatever its quota family."""

from __future__ import annotations

import contextlib
import sys
from pathlib import Path

from faraday_ops import config as config_mod
from faraday_ops import offload
from test_offload import make_cfg

PY = sys.executable


def _cfg(tmp_path: Path, **provider_extra) -> dict:
    provider = {
        "name": "gemmaish",
        "mode": "batch",
        "command": [PY, "-c", "import sys; print(sys.argv[1])", "{prompt}"],
        "family": "google",
        "timeout_s": 10,
        **provider_extra,
    }
    return make_cfg(tmp_path, providers=[provider])


def test_local_gpu_defaults_to_false_and_is_read_from_config(tmp_path: Path) -> None:
    assert offload.providers(_cfg(tmp_path))["gemmaish"].local_gpu is False
    assert offload.providers(_cfg(tmp_path, local_gpu=True))["gemmaish"].local_gpu is True


def test_a_google_family_provider_flagged_local_gpu_takes_the_lease(tmp_path: Path, monkeypatch) -> None:
    from faraday_ops import gpu as gpu_mod

    taken: list[str] = []

    @contextlib.contextmanager
    def fake_lease(cfg, owner, ttl_s=0):
        taken.append(owner)
        yield

    monkeypatch.setattr(gpu_mod, "local_model_lease", fake_lease)
    result = offload.run(_cfg(tmp_path, local_gpu=True), "gemmaish", "hi", cwd=str(tmp_path), log_dir=tmp_path / "logs")
    assert result["ok"], result["reason"]
    assert taken == ["offload:gemmaish"]


def test_an_unflagged_google_provider_does_not_take_the_lease(tmp_path: Path, monkeypatch) -> None:
    from faraday_ops import gpu as gpu_mod

    taken: list[str] = []

    @contextlib.contextmanager
    def fake_lease(cfg, owner, ttl_s=0):
        taken.append(owner)
        yield

    monkeypatch.setattr(gpu_mod, "local_model_lease", fake_lease)
    offload.run(_cfg(tmp_path), "gemmaish", "hi", cwd=str(tmp_path), log_dir=tmp_path / "logs")
    assert taken == []


def test_the_shipped_local_model_providers_are_flagged() -> None:
    cfg = config_mod.load()
    for name in ("faraday-gemma", "hermes", "faraday-moe"):
        assert offload._local_provider(cfg, name) is not None, f"{name} runs on the local card"
    for name in ("gemini", "qwen", "copilot", "opencode"):
        assert offload._local_provider(cfg, name) is None, f"{name} does not"
