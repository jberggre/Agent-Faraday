"""A local model must not start when the card is too hot or the day's GPU minutes are spent.

An independent review found the lease only recorded minutes after the run: a local offload could
start on a hot card or after the allowance was gone (2026-11-28)."""
from __future__ import annotations

import pytest

from faraday_ops import budget, gpu


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()


def _cfg(tmp_path, minutes: float = 360.0) -> dict:
    return {"daemon": {"lease_file": str(tmp_path / "gpu.lease"), "gpu_minutes_per_day": minutes}}


def _sample(monkeypatch, *, temp: float | None, measured: bool = True) -> None:
    monkeypatch.setattr(
        budget,
        "sample_gpu",
        lambda *a, **k: budget.GpuSample(util_pct=10, temp_c=temp, measured=measured, detail="" if measured else "test"),
    )


def _enter(cfg) -> bool:
    ran = False
    with gpu.local_model_lease(cfg, "offload:x", ttl_s=60):
        ran = True
    return ran


def test_a_hot_card_refuses_a_local_model(tmp_path, monkeypatch) -> None:
    _sample(monkeypatch, temp=95.0)
    with pytest.raises(gpu.GpuRefused, match="ceiling"):
        _enter(_cfg(tmp_path))


def test_a_spent_day_refuses_a_local_model_and_says_how_to_extend(tmp_path, monkeypatch) -> None:
    _sample(monkeypatch, temp=50.0)
    cfg = _cfg(tmp_path, minutes=1.0)
    budget.save_state(cfg, {"day": budget.local_day(cfg), "minutes": 5.0})
    with pytest.raises(gpu.GpuRefused, match="GPU minutes"):
        _enter(cfg)


def test_a_cool_card_inside_the_budget_runs(tmp_path, monkeypatch) -> None:
    _sample(monkeypatch, temp=50.0)
    assert _enter(_cfg(tmp_path)) is True


def test_an_unmeasured_card_does_not_block_a_local_model(tmp_path, monkeypatch) -> None:
    """A CPU-only or Apple machine has no NVIDIA reading; it must still be able to run a local model."""
    _sample(monkeypatch, temp=None, measured=False)
    assert _enter(_cfg(tmp_path)) is True


def test_a_refusal_does_not_leave_the_lease_held(tmp_path, monkeypatch) -> None:
    _sample(monkeypatch, temp=95.0)
    cfg = _cfg(tmp_path)
    with pytest.raises(gpu.GpuRefused):
        _enter(cfg)
    _sample(monkeypatch, temp=50.0)
    assert _enter(cfg) is True


# --- a driver that is installed but stops answering is not "no GPU": fail closed (review, 2026-11-28)
def test_an_installed_driver_that_does_not_answer_refuses_a_local_model(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        budget,
        "sample_gpu",
        lambda *a, **k: budget.GpuSample(measured=False, detail="exit 9: NVML error", driver_present=True),
    )
    with pytest.raises(gpu.GpuRefused, match="did not answer"):
        _enter(_cfg(tmp_path))


def test_sample_gpu_marks_a_failing_driver_but_not_a_missing_one(monkeypatch) -> None:
    import subprocess

    monkeypatch.setattr(budget.shutil, "which", lambda _name: None)
    missing = budget.sample_gpu()
    assert missing.measured is False and missing.driver_present is False

    monkeypatch.setattr(budget.shutil, "which", lambda _name: "/usr/bin/nvidia-smi")

    def boom(*a, **k):
        raise OSError("no such device")

    monkeypatch.setattr(budget.subprocess, "run", boom)
    failing = budget.sample_gpu()
    assert failing.measured is False and failing.driver_present is True

    monkeypatch.setattr(
        budget.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 9, stdout="", stderr="NVML")
    )
    assert budget.sample_gpu().driver_present is True
